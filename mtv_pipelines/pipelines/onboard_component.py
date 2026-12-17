import argparse
import logging
import os
import re
import shutil
import subprocess
from argparse import ArgumentParser, Namespace
from asyncio import TaskGroup
from typing import Callable

import requests
from auth.auth import GitlabAuth
from config import config
from core.task import depends_on, task
from models.dto import (
    CollectorDTO,
    EmptyDTO,
    OnboardSpecDTO,
    OnboardTargetResultDTO,
)
from tasks import fbc_idms
from tasks import onboard_component as oc
from tasks.dep_bump import rpm_refresh_section
from utils import create_temp_dir
from wrappers import gitlab
from wrappers.gh_cli import GHCLI
from wrappers.git import Git

DESCRIPTION = (
    "Onboard a new MTV container image across every repo in one run.\n\n"
    "From the component's build/<component>/Containerfile-downstream it derives\n"
    "the downstream repo name, RHEL major, description and runtime RPMs, then\n"
    "prepares one PR/MR per target, each cloned from a reference component:\n"
    "  pyxis     releng/pyxis-repo-configs: GA + candidate delivery repos, and\n"
    "            the product listing once the GA repo exists in Pyxis\n"
    "  konflux   releng/konflux-release-data: Component + ImageRepository per\n"
    "            stream, RPA mappings, auto-generated manifests\n"
    "  forklift  kubev2v/forklift (one PR per stream branch): .konflux\n"
    "            rpms.in.yaml, bundle ARG (placeholder digest), images.conf\n"
    "  releng    kubev2v/mtv-releng: cmp_mappings and the bash component lists\n"
    "  fbc       kubev2v/mtv-fbc: IDMS mirrors for the new image, plus missing\n"
    "            mirrors of existing images for the requested streams\n"
    "Re-runs are safe: present entries are left alone and a target with an\n"
    "open PR/MR is skipped. Dry-run by default (logs each diff); pass --apply\n"
    "to push the branches and open the PRs/MRs."
)

TARGETS = ["pyxis", "konflux", "forklift", "releng", "fbc"]
# Forklift-only: the forklift target, the reference Component's git URL and
# the bundle wiring all assume the image is built from kubev2v/forklift.
ORIGIN = "forklift"

logger = logging.getLogger(__name__)


def arg_parse(arg_parser: ArgumentParser):
    arg_parser.formatter_class = argparse.RawTextHelpFormatter
    arg_parser.add_argument(
        "--component",
        required=True,
        help="[required] Upstream/Konflux name, e.g. nutanix-nfs-populator.",
    )
    arg_parser.add_argument(
        "--streams",
        nargs="+",
        required=True,
        help='[required] Konflux streams, e.g. "dev-preview 5-0" (dev-preview = main).',
    )
    arg_parser.add_argument(
        "--targets",
        nargs="+",
        choices=TARGETS,
        default=TARGETS,
        help="[optional] Subset of targets (default: all).",
    )
    arg_parser.add_argument(
        "--containerfile",
        help="[optional] Path in the origin repo (default: build/<component>/Containerfile-downstream).",
    )
    arg_parser.add_argument(
        "--downstream-name",
        dest="downstream_name",
        help='[optional] Registry repo name (default: from the Containerfile "name" label).',
    )
    arg_parser.add_argument(
        "--description",
        help='[optional] Long description (default: from the Containerfile "description" label).',
    )
    arg_parser.add_argument(
        "--rpms",
        nargs="*",
        help="[optional] Runtime RPMs for rpms.in.yaml (default: from the dnf install line).",
    )
    arg_parser.add_argument(
        "--arg",
        help="[optional] Bundle ARG name (default: <COMPONENT>_IMAGE).",
    )
    arg_parser.add_argument(
        "--content-stream-tags",
        dest="content_stream_tags",
        nargs="+",
        help="[optional] Pyxis content_stream_tags (default: the X.Y of each stream).",
    )
    arg_parser.add_argument(
        "--apply",
        action="store_true",
        default=False,
        required=False,
        help="[optional] Push branches and open PRs/MRs. Without it, dry-run only.",
    )


# ---------------------------------------------------------------------------
# helpers


def _read(root: str, rel: str) -> str | None:
    path = os.path.join(root, rel)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return f.read()


def _write(root: str, rel: str, content: str) -> None:
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def _edit(root: str, rel: str, fn: Callable[[str], tuple[str, bool]]) -> bool:
    """Apply a (content) -> (content, changed) transform to a file in place."""
    content = _read(root, rel)
    if content is None:
        logger.warning(f"{rel} not found; skipping that edit")
        return False
    new, changed = fn(content)
    if changed:
        _write(root, rel, new)
    return bool(changed)


def _log_diff(git: Git, target: str, base: str) -> list[str]:
    """Log the working-tree diff (new files included); return changed paths."""
    git.repo.git.add("-N", ".")
    logger.info(
        {
            "msg": f"{target} changes against {base}",
            "diff": git.repo.git.diff(),
        }
    )
    return git.changed_paths()


def _branch(component: str, suffix: str = "") -> str:
    prefix = config.get_onboard_component()["branch_prefix"]
    return f"{prefix}-{component}" + (f"-{suffix}" if suffix else "")


def _skipped(target: str, repo: str, reason: str) -> OnboardTargetResultDTO:
    return OnboardTargetResultDTO(
        target=target, repo=repo, skipped=True, skip_reason=reason
    )


def _gate(target: str, repo: str, spec: OnboardSpecDTO, args: Namespace):
    """Skip result when the target wasn't selected or the spec failed, else None."""
    if target not in args.targets:
        return [_skipped(target, repo, "not selected")]
    if spec.skipped:
        return [_skipped(target, repo, spec.skip_reason)]
    return None


def _display(spec: OnboardSpecDTO) -> str:
    return oc.display_name(spec.downstream).removeprefix("mtv-")


async def _github_change(
    target: str,
    gh_repo: str,
    base: str,
    branch: str,
    title: str,
    edit: Callable[[str], tuple[list[str], str]],
    dry_run: bool,
) -> OnboardTargetResultDTO:
    """Clone *gh_repo*@*base* and run *edit*; with --apply, push and open a PR.

    *edit* gets the checkout root and returns (notes, pr_body).
    """
    result = OnboardTargetResultDTO(
        target=target, repo=gh_repo, branch=branch, base=base, dry_run=dry_run
    )
    # A failed lookup raises (-> skipped by _guarded): pushing without knowing
    # whether a PR is open could force-push over it.
    existing = GHCLI(".").open_pr_url(gh_repo, branch)
    if existing:
        result.url = existing
        result.skipped = True
        result.skip_reason = f"open PR already exists: {existing}"
        return result

    tmp = create_temp_dir(f"onboard-{target}")
    git = Git(tmp.name)
    await git.clone(f"https://github.com/{gh_repo}.git", depth=1, branch=base)
    result.notes, body = edit(tmp.name)
    result.files = _log_diff(git, target, base)
    if not result.files:
        result.skipped = True
        result.skip_reason = "already onboarded (no changes)"
        return result
    if dry_run:
        return result

    git.config("user.email", config.get_git_email())
    git.config("user.name", config.get_git_name())
    GHCLI(tmp.name).auth()
    git.checkout(branch, create=True)
    git.add_paths(["-A"])
    git.commit(title)
    # No open PR uses this branch (checked above), so a branch left over from a
    # closed PR can be replaced.
    git.push(branch=branch, force=True)
    result.url = GHCLI(tmp.name).create_pr_for_repo(
        repo=gh_repo, title=title, body=body, base=base, head=branch
    )
    return result


async def _gitlab_change(
    target: str,
    project_path: str,
    base: str,
    branch: str,
    title: str,
    edit: Callable[[str], tuple[list[str], str]],
    dry_run: bool,
    before_commit: Callable[[str], str] | None = None,
) -> OnboardTargetResultDTO:
    """GitLab twin of _github_change; *before_commit* may return a skip reason."""
    host = config.get_konflux_stream()["host"]
    result = OnboardTargetResultDTO(
        target=target,
        repo=project_path,
        branch=branch,
        base=base,
        dry_run=dry_run,
    )
    try:
        auth = GitlabAuth()
    except ValueError as e:
        result.skipped = True
        result.skip_reason = f"GitLab auth failed (is GITLAB_TOKEN set?): {e}"
        return result
    existing = gitlab.open_mr_url(auth.token, host, project_path, branch)
    if existing:
        result.url = existing
        result.skipped = True
        result.skip_reason = f"open MR already exists: {existing}"
        return result

    # Internal GitLab's chain is signed by the configured root CA (the bundle
    # the GitLab API calls verify against); scoped to this checkout only.
    ca = config.get_root_cert_path()
    tmp = create_temp_dir(f"onboard-{target}")
    git = Git(tmp.name)
    await git.clone(
        auth.authenticated_url(f"{host}/{project_path}.git"),
        depth=1,
        branch=base,
        env={"GIT_SSL_CAINFO": ca},
    )
    git.config("http.sslCAInfo", ca)
    result.notes, body = edit(tmp.name)
    result.files = _log_diff(git, target, base)
    if not result.files:
        result.skipped = True
        result.skip_reason = "already onboarded (no changes)"
        return result
    if dry_run:
        return result

    if before_commit:
        reason = before_commit(tmp.name)
        if reason:
            result.skipped = True
            result.skip_reason = reason
            return result

    git.config("user.email", config.get_git_email())
    git.config("user.name", config.get_git_name())
    git.checkout(branch, create=True)
    git.add_paths(["-A"])
    git.commit(title)
    git.push(branch=branch, force=True)
    try:
        result.url = gitlab.create_mr(
            auth.token, host, project_path, branch, base, title, body
        )
    except (RuntimeError, requests.exceptions.RequestException) as e:
        result.notes.append(
            f"Branch {branch} pushed but MR creation failed ({e}); open it at "
            f"{host}/{project_path}/-/merge_requests/new"
        )
    return result


async def _guarded(
    target: str, repo: str, coro
) -> list[OnboardTargetResultDTO]:
    """Turn any error into a skipped result so one target can't sink the others."""
    try:
        return [await coro]
    except Exception as e:
        logger.exception(f"{target} failed")
        return [_skipped(target, repo, f"{type(e).__name__}: {e}")]


def _quay_exists_fn() -> Callable[[str], bool]:
    api = config.get_onboard_component()["quay_repo_api"]
    timeout = config.get_timeouts()["http_seconds"]
    cache: dict[str, bool] = {}

    def exists(path: str) -> bool:
        if path not in cache:
            # Missing (or private) repos answer 401, not 404: only 200 counts.
            resp = requests.get(api.format(path=path), timeout=timeout)
            cache[path] = resp.status_code == 200
        return cache[path]

    return exists


def _raw_url(repo_url: str, branch: str, path: str) -> str:
    base = repo_url.rstrip("/").replace(
        "https://github.com/", "https://raw.githubusercontent.com/"
    )
    return f"{base}/{branch}/{path}"


# ---------------------------------------------------------------------------
# tasks


@task
async def resolve_component(
    data, args: Namespace, tg: TaskGroup
) -> OnboardSpecDTO:
    spec = OnboardSpecDTO(
        component=args.component,
        streams=args.streams,
        origin=ORIGIN,
        dry_run=not args.apply,
    )
    malformed = [
        s for s in args.streams if not re.fullmatch(r"dev-preview|\d+-\d+", s)
    ]
    if malformed:
        spec.skipped = True
        spec.skip_reason = (
            f"streams {malformed} aren't Konflux stream names "
            '(use "dev-preview" or X-Y, e.g. 5-0)'
        )
        return spec
    branches = config.get_mtv_branches()
    unknown = [s for s in args.streams if oc.stream_branch(s) not in branches]
    if unknown:
        spec.skipped = True
        spec.skip_reason = f"streams {unknown} map to branches not in config 'branches' {branches}"
        return spec
    repo_url = config.get_mtv_repositories().get(ORIGIN)
    if not repo_url:
        spec.skipped = True
        spec.skip_reason = f"no URL configured for origin '{ORIGIN}'"
        return spec

    path = (
        args.containerfile
        or f"build/{args.component}/Containerfile-downstream"
    )
    spec.containerfile = path
    url = _raw_url(repo_url, "main", path)
    resp = requests.get(url, timeout=config.get_timeouts()["http_seconds"])
    if resp.status_code != 200:
        spec.skipped = True
        spec.skip_reason = f"{url} returned {resp.status_code}"
        return spec
    parsed = oc.parse_containerfile(resp.text)

    spec.downstream = args.downstream_name or parsed["downstream"]
    spec.description = args.description or parsed["description"]
    spec.rhel = oc.rhel_of(spec.downstream) or parsed["rhel"]
    spec.rpms = parsed["rpms"] if args.rpms is None else args.rpms
    spec.arg = args.arg or oc.default_arg(args.component)
    versions = config.get_mtv_versions()
    spec.content_stream_tags = args.content_stream_tags or sorted(
        {oc.stream_xy(s, versions) for s in args.streams} - {""},
        key=lambda v: [int(p) for p in v.split(".")],
    )
    missing = [
        k
        for k in ("downstream", "rhel", "description")
        if not getattr(spec, k)
    ]
    if missing:
        spec.skipped = True
        spec.skip_reason = (
            f"could not derive {missing} from {url}; pass them explicitly"
        )
        return spec
    logger.info({"msg": "Onboarding spec", **spec.model_dump()})
    return spec


@task
@depends_on(resolve_component)
async def onboard_pyxis(
    spec: OnboardSpecDTO, args: Namespace, tg: TaskGroup
) -> list[OnboardTargetResultDTO]:
    cfg = config.get_onboard_component()["pyxis"]
    gated = _gate("pyxis", cfg["project_path"], spec, args)
    if gated:
        return gated

    def edit(root: str) -> tuple[list[str], str]:
        notes: list[str] = []
        _edit(
            root,
            cfg["repos_file"],
            lambda c: oc.add_pyxis_entries(
                c,
                spec.downstream,
                spec.rhel,
                spec.description,
                spec.content_stream_tags,
                cfg["namespaces"],
            ),
        )
        ga_repo = f"{next(iter(cfg['namespaces']))}/{spec.downstream}"
        resp = requests.get(
            cfg["lookup_api"].format(repository=ga_repo),
            timeout=config.get_timeouts()["http_seconds"],
        )
        repo_id = resp.json().get("_id", "") if resp.status_code == 200 else ""
        if repo_id:
            _edit(
                root,
                cfg["listing_file"],
                lambda c: oc.add_listing_repo(c, repo_id),
            )
        else:
            notes.append(
                f"{ga_repo} isn't in Pyxis yet; re-run with --targets pyxis "
                "--apply after this MR merges to attach it to the product listing"
            )
        body = (
            f"Add the `{spec.downstream}` delivery repositories (GA and candidate) "
            f"for the new `{spec.component}` image"
            + (
                " and attach the GA repository to the product listing"
                if repo_id
                else ""
            )
            + ".\n\nAutomated via the mtv-releng `onboard_component` pipeline."
        )
        return notes, body

    return await _guarded(
        "pyxis",
        cfg["project_path"],
        _gitlab_change(
            "pyxis",
            cfg["project_path"],
            cfg["target_branch"],
            _branch(spec.component),
            f"MTV: add {_display(spec)} delivery repos",
            edit,
            spec.dry_run,
        ),
    )


@task
@depends_on(resolve_component)
async def onboard_konflux(
    spec: OnboardSpecDTO, args: Namespace, tg: TaskGroup
) -> list[OnboardTargetResultDTO]:
    ks = config.get_konflux_stream()
    ob = config.get_onboard_component()
    project = ks["project_path"]
    gated = _gate("konflux", project, spec, args)
    if gated:
        return gated
    tenant = next(
        t for t in ks["tenants"] if t["build_name"] == ob["konflux_tenant"]
    )
    ref = ob["reference_component"]
    ref_downstream = ob["reference_downstream"]
    marker = config.get_dev_preview_marker()

    def edit(root: str) -> tuple[list[str], str]:
        notes: list[str] = []
        for stream in spec.streams:
            tenant_file = (
                f"{ks['prod_operator_dir']}/{marker}.yaml"
                if stream == marker
                else f"{ks['prod_operator_dir']}/streams/{stream}.yaml"
            )
            if not _edit(
                root,
                tenant_file,
                lambda c, s=stream: oc.add_tenant_component(
                    c, ref, spec.component, s, spec.containerfile
                ),
            ):
                notes.append(
                    f"{tenant_file}: nothing added (present, or no {ref}-{stream})"
                )
            for env in ("stage", "prod"):
                rpa = (
                    f"{tenant['rpa_dir']}/{tenant['rpa_prefix']}-{env}-{stream}-"
                    f"{spec.rhel}.yaml"
                )
                _edit(
                    root,
                    rpa,
                    lambda c, s=stream: oc.add_rpa_mapping(
                        c,
                        ref,
                        ref_downstream,
                        spec.component,
                        spec.downstream,
                        s,
                    ),
                )
                if oc.uses_incrementer(_read(root, rpa) or ""):
                    notes.append(
                        f"{rpa}: tags use {{{{ incrementer }}}}; drop it before "
                        "the new repo's first release (apply-mapping fails on a "
                        "never-pushed repo, failing every component in the RPA)"
                    )
        body = (
            f"Onboard the `{spec.component}` component for streams "
            f"{', '.join(spec.streams)}: Component + ImageRepository (nudging the "
            f"bundle) and {spec.rhel} ReleasePlanAdmission mappings to "
            f"`{spec.downstream}`.\n\nAfter merge, Konflux opens the PaC `.tekton` "
            "onboarding PR in the source repo.\n\n"
            "Automated via the mtv-releng `onboard_component` pipeline."
        )
        return notes, body

    def build_manifests(root: str) -> str:
        try:
            res = subprocess.run(
                ["bash", ks["build_single_script"], tenant["build_name"]],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=config.get_timeouts()["build_single_seconds"],
            )
        except subprocess.TimeoutExpired:
            return "build-single.sh timed out"
        if res.returncode != 0:
            return (
                f"build-single.sh failed (exit {res.returncode}); needs the konflux "
                f"toolchain (e.g. kustomize). stderr: {(res.stderr or '').strip()[-300:]}"
            )
        return ""

    return await _guarded(
        "konflux",
        project,
        _gitlab_change(
            "konflux",
            project,
            ks["mr_target_branch"],
            _branch(spec.component),
            f"MTV | Onboard {spec.component} cmp",
            edit,
            spec.dry_run,
            before_commit=build_manifests,
        ),
    )


@task
@depends_on(resolve_component)
async def onboard_forklift(
    spec: OnboardSpecDTO, args: Namespace, tg: TaskGroup
) -> list[OnboardTargetResultDTO]:
    ob = config.get_onboard_component()
    cfg = ob["forklift"]
    gated = _gate("forklift", cfg["gh_repo"], spec, args)
    if gated:
        return gated
    ref = ob["reference_component"]
    ref_arg = ob["reference_arg"]
    ref_downstream = ob["reference_downstream"]
    rpm_script = config.get_dep_bump()["rpm_script"]
    konflux_dir = f".konflux/{spec.component}"

    def edit(root: str) -> tuple[list[str], str]:
        notes: list[str] = []
        new_rpms_in = False
        if spec.rpms and _read(root, f"{konflux_dir}/rpms.in.yaml") is None:
            ref_in = _read(root, f".konflux/{ref}/rpms.in.yaml")
            if ref_in is None:
                notes.append(
                    f".konflux/{ref}/rpms.in.yaml missing; add {konflux_dir} by hand"
                )
            else:
                _write(
                    root,
                    f"{konflux_dir}/rpms.in.yaml",
                    oc.render_rpms_in(
                        ref_in,
                        ref,
                        spec.component,
                        spec.rpms,
                        spec.containerfile,
                    ),
                )
                ref_repo = os.path.join(root, f".konflux/{ref}/redhat.repo")
                if os.path.exists(ref_repo):
                    shutil.copy(
                        ref_repo,
                        os.path.join(root, konflux_dir, "redhat.repo"),
                    )
                new_rpms_in = True
        _edit(
            root,
            cfg["bundle_containerfile"],
            lambda c: oc.add_bundle_arg(
                c, ref_arg, spec.arg, ref_downstream, spec.downstream
            ),
        )
        _edit(
            root,
            cfg["images_conf"],
            lambda c: oc.add_images_conf(
                c, ref_arg, spec.arg, ref, spec.component
            ),
        )
        lines = [
            f"Downstream build and bundle wiring for the new `{spec.component}` "
            "image, generated by the mtv-releng `onboard_component` pipeline.",
            "",
            f"- `{cfg['bundle_containerfile']}`: `{spec.arg}` with a placeholder "
            "all-zero digest. The Konflux nudge from the component's first build "
            "replaces it.",
            f"- `{cfg['images_conf']}`: `[BUNDLE-QUAY]` rewrite for the image.",
        ]
        if new_rpms_in:
            lines.append(
                f"- `{konflux_dir}/rpms.in.yaml`: hermetic prefetch input "
                f"({', '.join(spec.rpms)})."
            )
        lines += [
            "",
            "The `.tekton` pipelines come from the Konflux PaC onboarding PR once "
            "the konflux-release-data MR merges.",
        ]
        if new_rpms_in:
            lines += rpm_refresh_section(
                rpm_script,
                [konflux_dir],
                f"`{konflux_dir}` is new and has no `rpms.lock.yaml` yet.",
            )
        return notes, "\n".join(lines)

    results = []
    for stream in spec.streams:
        results += await _guarded(
            "forklift",
            cfg["gh_repo"],
            _github_change(
                "forklift",
                cfg["gh_repo"],
                oc.stream_branch(stream),
                _branch(spec.component, stream),
                f"chore(konflux): onboard {spec.component} ({stream})",
                edit,
                spec.dry_run,
            ),
        )
    return results


@task
@depends_on(resolve_component)
async def onboard_releng(
    spec: OnboardSpecDTO, args: Namespace, tg: TaskGroup
) -> list[OnboardTargetResultDTO]:
    ob = config.get_onboard_component()
    cfg = ob["releng"]
    gated = _gate("releng", cfg["gh_repo"], spec, args)
    if gated:
        return gated
    ref = ob["reference_component"]
    ref_downstream = ob["reference_downstream"]
    annotate = (
        "oc annotate components/{}-$version "
        "build.appstudio.openshift.io/request=trigger-pac-build"
    )

    def edit(root: str) -> tuple[list[str], str]:
        _edit(
            root,
            "mtv_pipelines/config/config.yaml",
            lambda c: oc.add_cmp_mapping(
                c,
                ref_downstream,
                spec.downstream,
                spec.component,
                spec.origin,
                spec.arg,
            ),
        )
        _edit(
            root,
            "scripts/component_mappings.conf",
            lambda c: oc.add_line_after(
                c, f"{ref}=", f"{spec.component}={spec.arg}"
            ),
        )
        _edit(
            root,
            "scripts/extract_info.sh",
            lambda c: oc.add_json_pair(
                c, "origins", ref_downstream, spec.downstream, spec.origin
            ),
        )
        _edit(
            root,
            "scripts/replace_for_quay.sh",
            lambda c: oc.add_json_pair(
                c, "cmps", ref_downstream, spec.downstream, spec.component
            ),
        )
        _edit(
            root,
            "scripts/rebuild_all.sh",
            lambda c: oc.add_line_after(
                c,
                f"oc annotate components/{ref}-",
                annotate.format(spec.component),
            ),
        )
        _edit(
            root,
            "scripts/create_devel_idms.sh",
            lambda c: oc.clone_mirror_blocks(
                c, ref_downstream, spec.downstream, ref, spec.component
            ),
        )
        body = (
            f"Register `{spec.component}` (`{spec.downstream}`, `{spec.arg}`) in "
            "`cmp_mappings` and the bash component lists (bundle sync, quay "
            "rewrite, commit extraction, rebuild, devel IDMS).\n\n"
            "Automated via the `onboard_component` pipeline."
        )
        return [], body

    return await _guarded(
        "releng",
        cfg["gh_repo"],
        _github_change(
            "releng",
            cfg["gh_repo"],
            cfg["target_branch"],
            _branch(spec.component),
            f"chore(config): onboard {spec.component}",
            edit,
            spec.dry_run,
        ),
    )


@task
@depends_on(resolve_component)
async def onboard_fbc(
    spec: OnboardSpecDTO, args: Namespace, tg: TaskGroup
) -> list[OnboardTargetResultDTO]:
    ob = config.get_onboard_component()
    cfg = ob["fbc"]
    gated = _gate("fbc", cfg["gh_repo"], spec, args)
    if gated:
        return gated
    exists = _quay_exists_fn()
    numbered = sorted(
        (s for s in spec.streams if s != fbc_idms.DEV_PREVIEW),
        key=fbc_idms.stream_sort_key,
    )

    def edit(root: str) -> tuple[list[str], str]:
        notes: list[str] = []
        _edit(
            root,
            cfg["idms_file"],
            lambda c: fbc_idms.add_component_blocks(
                c,
                ob["reference_downstream"],
                spec.downstream,
                spec.component,
                spec.streams,
                ob["quay_tenant"],
            ),
        )
        backfilled: dict[str, int] = {}
        for stream in numbered:
            content = _read(root, cfg["idms_file"])
            if content is None:
                break
            new, added = fbc_idms.add_stream_mirrors(content, stream, exists)
            if added:
                _write(root, cfg["idms_file"], new)
                backfilled[stream] = added
        if backfilled:
            notes.append(f"backfilled stream mirrors: {backfilled}")
        body = (
            f"Add IDMS mirrors for the new `{spec.downstream}` image "
            f"({', '.join(spec.streams)})."
            + (
                "\n\nAlso add the missing mirrors of existing images for "
                + ", ".join(f"{s} ({n} lines)" for s, n in backfilled.items())
                + "; only repos that exist on quay are mirrored."
                if backfilled
                else ""
            )
            + "\n\nAutomated via the mtv-releng `onboard_component` pipeline."
        )
        return notes, body

    return await _guarded(
        "fbc",
        cfg["gh_repo"],
        _github_change(
            "fbc",
            cfg["gh_repo"],
            cfg["target_branch"],
            _branch(spec.component),
            f"chore(idms): onboard {spec.component}",
            edit,
            spec.dry_run,
        ),
    )


@task
@depends_on(
    onboard_pyxis,
    onboard_konflux,
    onboard_forklift,
    onboard_releng,
    onboard_fbc,
)
async def onboard_summary(
    data: CollectorDTO, args: Namespace, tg: TaskGroup
) -> EmptyDTO:
    for out in data.task_outputs.values():
        for r in out or []:
            logger.info({"msg": "Onboarding result", **r.model_dump()})
    logger.info(
        {
            "msg": "Manual follow-ups",
            "steps": [
                "Get releng to merge the pyxis-repo-configs and "
                "konflux-release-data MRs (the pyxis MR is the Comet "
                "delivery-repo step).",
                "After the pyxis MR merges, re-run with --targets pyxis --apply "
                "to attach the GA repo to the product listing (if it wasn't).",
                "After ArgoCD syncs, Konflux opens a PaC .tekton PR per stream: "
                "add the settings listed in the README's onboard_component "
                "section (step 3), retitle it, merge, then trigger the first "
                "build.",
                "Before the new repo's first stage/prod release, drop the "
                "'{{ labels.version }}-{{ incrementer }}' tag from every RPA "
                "the konflux notes flag: registry(.stage).redhat.io answers "
                "'unauthorized' for a never-pushed repo, which apply-mapping "
                "treats as fatal, failing the release for every component in "
                "that RPA.",
                "Make sure scripts/rpm_refresh_prs.sh pushed rpms.lock.yaml to "
                "the forklift PRs before they merge; the bundle nudge then "
                "replaces the zero digest.",
                "QE evidence, then regenerate the FBC (MTV-5300).",
            ],
        }
    )
    return EmptyDTO()
