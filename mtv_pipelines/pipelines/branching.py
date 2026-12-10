import argparse
import logging
import os
from argparse import ArgumentParser, Namespace
from asyncio import TaskGroup

from config import config
from core.task import task
from models.dto import BranchingResultDTO, FbcIdmsResultDTO
from tasks import fbc_idms
from tasks.branching import branch_one, mtv_version_parts
from utils import create_temp_dir
from wrappers.gh_cli import GHCLI
from wrappers.git import Git

DESCRIPTION = (
    "Branch the MTV operator repos for a release (code freeze).\n\n"
    "For each selected origin: create the release-X.Y branch from main and push\n"
    "it, then open a 'CF-<version>' PR into it that regenerates build/release.conf,\n"
    "renames/retargets the .tekton pipelines from dev-preview to the release\n"
    "stream (and, for forklift, bumps images.conf and retargets the bundle\n"
    "Containerfile-downstream to the release registry). The Konflux releng side is\n"
    "handled by the separate 'konflux_stream' pipeline.\n\n"
    "In parallel, open an mtv-fbc PR that adds the new stream's quay mirrors to\n"
    ".tekton/images-mirror-set.yaml next to every dev-preview mirror (skip with\n"
    "--skip-fbc-idms). Dry-run by default; pass --apply to push and open PRs."
)

logger = logging.getLogger(__name__)


def arg_parse(arg_parser: ArgumentParser):
    arg_parser.formatter_class = argparse.RawTextHelpFormatter
    origins = list(config.get_mtv_repositories().keys())
    arg_parser.add_argument(
        "version",
        help="[required] Global version for every component and the bundle, format x.y.z (e.g. 2.11.0).",
    )
    arg_parser.add_argument(
        "-o",
        "--origin",
        action="append",
        dest="origins",
        metavar="ORIGIN",
        choices=origins,
        required=False,
        help="[optional] Origin repo to branch. Repeatable. Defaults to all.\nChoices:\n"
        + "\n".join(f"  {o}" for o in origins),
    )
    arg_parser.add_argument(
        "--release",
        metavar="RELEASE",
        required=False,
        help='[optional] RELEASE field, format vX.Y (default: derived, e.g. "v2.11").',
    )
    arg_parser.add_argument(
        "--channel",
        metavar="CHANNEL",
        required=False,
        help='[optional] CHANNEL field (default: "release-vX.Y").',
    )
    arg_parser.add_argument(
        "--default-channel",
        dest="default_channel",
        metavar="DEFAULT_CHANNEL",
        required=False,
        help='[optional] DEFAULT_CHANNEL field (default: "release-vX.Y").',
    )
    arg_parser.add_argument(
        "--registry",
        metavar="REGISTRY",
        required=False,
        help="[optional] REGISTRY field (default: the release namespace from config).",
    )
    arg_parser.add_argument(
        "--ocp-versions",
        dest="ocp_versions",
        metavar="OCP_VERSIONS",
        required=False,
        help='[required for forklift] OCP_VERSIONS field (e.g. "v4.17-v4.19").',
    )
    arg_parser.add_argument(
        "--apply",
        action="store_true",
        default=False,
        required=False,
        help="[optional] Create branches, push, and open PRs. Without it, dry-run only.",
    )
    arg_parser.add_argument(
        "--skip-fbc-idms",
        dest="skip_fbc_idms",
        action="store_true",
        default=False,
        required=False,
        help="[optional] Don't touch the mtv-fbc IDMS.",
    )


@task
async def branch_repos(
    data, args: Namespace, tg: TaskGroup
) -> list[BranchingResultDTO]:
    repositories = config.get_mtv_repositories()
    origins = args.origins or list(repositories.keys())

    logger.info(
        {
            "msg": "Starting branching",
            "version": args.version,
            "origins": origins,
            "dry_run": not args.apply,
        }
    )

    results: list[BranchingResultDTO] = []
    for origin in origins:
        repo_url = (repositories.get(origin) or "").rstrip("/")
        if not repo_url:
            results.append(
                BranchingResultDTO(
                    origin=origin,
                    version=args.version,
                    release_branch="",
                    cf_branch="",
                    dry_run=not args.apply,
                    skipped=True,
                    skip_reason=f"No URL configured for origin '{origin}'",
                )
            )
            continue
        results.append(await branch_one(origin, repo_url, args))

    return results


async def _update_fbc_idms(stream: str, dry_run: bool) -> FbcIdmsResultDTO:
    cfg = config.get_onboard_component()["fbc"]
    gh_repo, base, idms = cfg["gh_repo"], cfg["target_branch"], cfg["idms_file"]
    result = FbcIdmsResultDTO(
        stream=stream, branch=f"idms-{stream}", dry_run=dry_run
    )
    existing = GHCLI(".").open_pr_url(gh_repo, result.branch)
    if existing:
        result.pr_url = existing
        result.skipped = True
        result.skip_reason = f"open PR already exists: {existing}"
        return result

    tmp = create_temp_dir("fbc-idms")
    git = Git(tmp.name)
    await git.clone(f"https://github.com/{gh_repo}.git", depth=1, branch=base)
    path = os.path.join(tmp.name, idms)
    with open(path) as f:
        content = f.read()
    # No quay existence check: konflux_stream creates the stream's tenant from
    # dev-preview.yaml, so every dev-preview component gets a <stream> repo.
    content, result.mirrors_added = fbc_idms.add_stream_mirrors(content, stream)
    if not result.mirrors_added:
        result.skipped = True
        result.skip_reason = f"{idms} already mirrors {stream}"
        return result
    with open(path, "w") as f:
        f.write(content)
    logger.info(
        {"msg": f"mtv-fbc IDMS changes for {stream}", "diff": git.repo.git.diff()}
    )
    if dry_run:
        return result

    title = f"chore(idms): mirror {stream} images"
    git.config("user.email", config.get_git_email())
    git.config("user.name", config.get_git_name())
    GHCLI(tmp.name).auth()
    git.checkout(result.branch, create=True)
    git.add_paths([idms])
    git.commit(title)
    git.push(branch=result.branch, force=True)
    result.pr_url = GHCLI(tmp.name).create_pr_for_repo(
        repo=gh_repo,
        title=title,
        body=(
            f"Add the `{stream}` quay mirror next to every dev-preview mirror "
            f"in `{idms}` ({result.mirrors_added} lines), so FBC builds can "
            f"resolve the {stream} component images.\n\n"
            "Automated via the mtv-releng `branching` pipeline."
        ),
        base=base,
        head=result.branch,
    )
    return result


@task
async def update_fbc_idms(
    data, args: Namespace, tg: TaskGroup
) -> FbcIdmsResultDTO:
    _, stream = mtv_version_parts(args.version)
    if args.skip_fbc_idms:
        return FbcIdmsResultDTO(
            stream=stream,
            dry_run=not args.apply,
            skipped=True,
            skip_reason="--skip-fbc-idms",
        )
    # Runs beside branch_repos in one TaskGroup: an error here must not cancel it.
    try:
        return await _update_fbc_idms(stream, not args.apply)
    except Exception as e:
        logger.exception("mtv-fbc IDMS update failed")
        return FbcIdmsResultDTO(
            stream=stream,
            dry_run=not args.apply,
            skipped=True,
            skip_reason=f"{type(e).__name__}: {e}",
        )
