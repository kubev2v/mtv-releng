"""Tests for the pyxis_listing_sync pipeline."""

import asyncio
from argparse import Namespace
from unittest.mock import MagicMock, patch

from models.dto import OnboardTargetResultDTO
from pipelines import pyxis_listing_sync as pl
from tasks import onboard_component as oc

LISTING = """\
name: Migration Toolkit for Virtualization

repositories:
  - 608c6ac1cb52424543b09acd

short_description: Migration Toolkit for Virtualization
"""

REPOS = """\
repositories:
  - base_rhel_version: rhel9
    repository:
      repository: migration-toolkit-virtualization/mtv-api-rhel9
  - base_rhel_version: rhel9
    repository:
      repository: migration-toolkit-virtualization/mtv-new-rhel9
  - base_rhel_version: rhel9
    repository:
      repository: mtv-candidate/mtv-api-rhel9
"""

PUBLISHED = [
    {"_id": "608c6ac1cb52424543b09acd", "repository": "migration-toolkit-virtualization/mtv-api-rhel9"},
    {"_id": "6bbbbbbbbbbbbbbbbbbbbbbb", "repository": "migration-toolkit-virtualization/mtv-zz-rhel9"},
    {"_id": "6aaaaaaaaaaaaaaaaaaaaaaa", "repository": "migration-toolkit-virtualization/mtv-aa-rhel9"},
]


def test_defined_repos_filters_namespace():
    assert oc.defined_repos(REPOS, "migration-toolkit-virtualization") == [
        "migration-toolkit-virtualization/mtv-api-rhel9",
        "migration-toolkit-virtualization/mtv-new-rhel9",
    ]


def test_published_repos_pages_until_short_page():
    full = MagicMock(**{"json.return_value": {"data": [{"_id": str(i), "repository": f"r{i}"} for i in range(100)]}})
    short = MagicMock(**{"json.return_value": {"data": [{"_id": "x", "repository": "rx"}]}})
    with patch("pipelines.pyxis_listing_sync.requests.get", side_effect=[full, short]) as get:
        repos = pl._published_repos("https://api", "ns")
    assert len(repos) == 101
    assert [c.kwargs["params"]["page"] for c in get.call_args_list] == [0, 1]


def test_sync_listing_adds_missing_ids_and_notes_unpublished(tmp_path):
    (tmp_path / "product-listings/mtv").mkdir(parents=True)
    (tmp_path / "products/mtv").mkdir(parents=True)
    listing = tmp_path / "product-listings/mtv/mtv-listing.yaml"
    listing.write_text(LISTING)
    (tmp_path / "products/mtv/mtv-all-repos.yaml").write_text(REPOS)
    captured = {}

    async def fake_change(target, project, base, branch, title, edit, dry_run):
        captured["dry_run"] = dry_run
        captured["branch"] = branch
        notes, captured["body"] = edit(str(tmp_path))
        return OnboardTargetResultDTO(target=target, repo=project, notes=notes)

    resp = MagicMock(**{"json.return_value": {"data": PUBLISHED}})
    with (
        patch("pipelines.pyxis_listing_sync.requests.get", return_value=resp),
        patch("pipelines.pyxis_listing_sync._gitlab_change", fake_change),
    ):

        async def run():
            async with asyncio.TaskGroup() as tg:
                return await pl.sync_listing.run(None, Namespace(apply=False), tg)

        [result] = asyncio.run(run())

    assert captured["dry_run"] and captured["branch"] == "mtv-listing-sync"
    # missing IDs appended in repo-name order; the existing one untouched
    assert "  - 608c6ac1cb52424543b09acd\n  - 6aaaaaaaaaaaaaaaaaaaaaaa\n  - 6bbbbbbbbbbbbbbbbbbbbbbb\n\nshort_description" in listing.read_text()
    assert result.notes == [
        "added migration-toolkit-virtualization/mtv-aa-rhel9 (6aaaaaaaaaaaaaaaaaaaaaaa)",
        "added migration-toolkit-virtualization/mtv-zz-rhel9 (6bbbbbbbbbbbbbbbbbbbbbbb)",
        "not in Pyxis yet (release once, then re-run): ['migration-toolkit-virtualization/mtv-new-rhel9']",
    ]
    assert "`migration-toolkit-virtualization/mtv-aa-rhel9`" in captured["body"]
