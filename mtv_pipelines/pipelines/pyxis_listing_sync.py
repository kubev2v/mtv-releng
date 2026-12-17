import argparse
import logging
from argparse import ArgumentParser, Namespace
from asyncio import TaskGroup

import requests
from config import config
from core.task import task
from models.dto import EmptyDTO, OnboardTargetResultDTO
from pipelines.onboard_component import _edit, _gitlab_change, _guarded, _read
from tasks import onboard_component as oc

DESCRIPTION = (
    "Attach every published MTV repo to the MTV Pyxis product listing.\n\n"
    "Lists the published repos in the GA namespace (migration-toolkit-virtualization)\n"
    "from the public Pyxis API and adds any missing _id to\n"
    "pyxis-repo-configs' product-listings/mtv/mtv-listing.yaml as one MR.\n"
    "Also logs repos defined in the repos file that Pyxis doesn't have yet: they\n"
    "need a first release before they can be listed, so re-run after it.\n"
    "Re-runs are safe: present IDs are left alone and an open MR is skipped.\n"
    "Dry-run by default (logs the diff); pass --apply to push and open the MR."
)

logger = logging.getLogger(__name__)


def arg_parse(arg_parser: ArgumentParser):
    arg_parser.formatter_class = argparse.RawTextHelpFormatter
    arg_parser.add_argument(
        "--apply",
        action="store_true",
        default=False,
        required=False,
        help="[optional] Push the branch and open the MR. Without it, dry-run only.",
    )


def _published_repos(api: str, namespace: str) -> dict[str, str]:
    """{_id: repository} for every published repo in *namespace*."""
    repos: dict[str, str] = {}
    page, size = 0, 100
    while True:
        resp = requests.get(
            api,
            params={
                "filter": f"namespace=={namespace};"
                "registry==registry.access.redhat.com;published==true",
                "page_size": size,
                "page": page,
                "include": "data._id,data.repository",
            },
            timeout=config.get_timeouts()["http_seconds"],
        )
        resp.raise_for_status()
        data = resp.json()["data"]
        repos.update({r["_id"]: r["repository"] for r in data})
        if len(data) < size:
            return repos
        page += 1


@task
async def sync_listing(
    data: EmptyDTO, args: Namespace, tg: TaskGroup
) -> list[OnboardTargetResultDTO]:
    cfg = config.get_onboard_component()["pyxis"]
    namespace = next(iter(cfg["namespaces"]))

    def edit(root: str) -> tuple[list[str], str]:
        published = _published_repos(cfg["repos_api"], namespace)
        added = [
            (name, rid)
            for rid, name in sorted(published.items(), key=lambda p: p[1])
            if _edit(
                root,
                cfg["listing_file"],
                lambda c, rid=rid: oc.add_listing_repo(c, rid),
            )
        ]
        notes = [f"added {name} ({rid})" for name, rid in added]
        unpublished = sorted(
            set(oc.defined_repos(_read(root, cfg["repos_file"]) or "", namespace))
            - set(published.values())
        )
        if unpublished:
            notes.append(
                f"not in Pyxis yet (release once, then re-run): {unpublished}"
            )
        body = (
            "Attach published MTV repositories that are missing from the MTV "
            "product listing:\n\n"
            + "\n".join(f"- `{name}` ({rid})" for name, rid in added)
            + "\n\nAutomated via the mtv-releng `pyxis_listing_sync` pipeline."
        )
        return notes, body

    results = await _guarded(
        "pyxis-listing",
        cfg["project_path"],
        _gitlab_change(
            "pyxis-listing",
            cfg["project_path"],
            cfg["target_branch"],
            cfg["listing_sync_branch"],
            "MTV: attach missing repos to the product listing",
            edit,
            not args.apply,
        ),
    )
    for r in results:
        logger.info({"msg": "Listing sync result", **r.model_dump()})
    return results
