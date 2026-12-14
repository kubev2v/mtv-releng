"""Tests for wrappers/slack.py build messages — the Slack client is mocked."""

from unittest.mock import MagicMock, patch

import pytest

from models.dto import CommitDTO, RepoDiffDTO, SlackBuildMessageDTO
from wrappers.slack import SLACK_TABLE_MAX_ROWS, Slack


def _msg(commit_count: int) -> SlackBuildMessageDTO:
    return SlackBuildMessageDTO(
        iib_version="5.0.1-1",
        ocp_urls={"v5.0": "registry/iib:1"},
        bundle_url="quay.io/bundle@sha256:1",
        snapshot="snap",
        commits={"forklift-controller": "abc"},
        changes=[
            RepoDiffDTO(
                repo="forklift",
                version="5.0.1",
                # newest -> oldest, like get_commit_diff returns
                diff=[
                    CommitDTO(
                        sha=f"{i:040x}",
                        msg=f"commit {i}",
                        date="2026-12-10",
                        author="a",
                    )
                    for i in range(commit_count, 0, -1)
                ],
            )
        ],
        prev_build=("5.0.1-0", "registry/iib:0"),
    )


def _send(msg: SlackBuildMessageDTO) -> list[dict]:
    """Send a build and return the diff table block that was posted."""
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "1"}
    with (
        patch("wrappers.slack.SlackAuth"),
        patch("wrappers.slack.WebClient", return_value=client),
    ):
        Slack(channel="C1").send_build(msg)
    tables = [
        block
        for call in client.chat_postMessage.call_args_list
        for block in call.kwargs["blocks"]
        if block["type"] == "table"
    ]
    assert len(tables) == 1
    return tables[0]["rows"]


def _cell_text(cell: dict) -> str:
    elements = cell["elements"][0]["elements"]
    return "".join(e.get("text", "") for e in elements)


class TestDiffTableRowCap:
    @pytest.mark.parametrize("count", [1, SLACK_TABLE_MAX_ROWS - 1])
    def test_fits_without_summary_row(self, count):
        rows = _send(_msg(count))
        assert len(rows) == count + 1  # header + one row per commit
        assert "more commits" not in _cell_text(rows[-1][1])

    @pytest.mark.parametrize("count", [SLACK_TABLE_MAX_ROWS, 102, 199])
    def test_overflow_is_capped_with_summary_row(self, count):
        """The 5.0.1 run had 102 forklift commits -> 103 rows, rejected by Slack."""
        rows = _send(_msg(count))
        assert len(rows) == SLACK_TABLE_MAX_ROWS
        shown = SLACK_TABLE_MAX_ROWS - 2
        hidden = count - shown
        assert _cell_text(rows[-1][1]) == f"…and {hidden} more commits"

        # The compare link spans exactly the hidden commits: oldest~1...newest.
        link = rows[-1][2]["elements"][0]["elements"][0]
        oldest_hidden, newest_hidden = f"{1:040x}", f"{hidden:040x}"
        assert link["url"].endswith(
            f"/compare/{oldest_hidden}~1...{newest_hidden}"
        )


def _header_blocks(msg: SlackBuildMessageDTO) -> list:
    """Blocks of the top-level (non-threaded) build message."""
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "1"}
    with (
        patch("wrappers.slack.SlackAuth"),
        patch("wrappers.slack.WebClient", return_value=client),
    ):
        Slack(channel="C1").send_build(msg)
    top = [
        c.kwargs["blocks"]
        for c in client.chat_postMessage.call_args_list
        if "thread_ts" not in c.kwargs
    ]
    assert len(top) == 1
    return top[0]


def _header_text(msg: SlackBuildMessageDTO) -> str:
    return str(_header_blocks(msg))


class TestMissingImagesWarning:
    def test_long_missing_list_is_capped_under_slack_section_limit(self):
        msg = _msg(1)
        ref = (
            "quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-5-0/"
            "nutanix-nfs-populator-5-0@sha256:" + "0" * 64
        )
        msg.missing_images = [f"component_{i:02d}: {ref}" for i in range(30)]
        warning = next(
            b["text"]["text"]
            for b in _header_blocks(msg)
            if b.get("type") == "section" and ":warning:" in b["text"]["text"]
        )
        assert "component_09" in warning
        assert "component_10" not in warning
        assert "…and 20 more" in warning
        assert len(warning) < 3000

    def test_missing_images_are_flagged_in_the_build_message(self):
        msg = _msg(1)
        msg.missing_images = [
            "nutanix_nfs_populator: registry.redhat.io/x@sha256:000"
        ]
        text = _header_text(msg)
        assert ":warning:" in text
        assert "nutanix_nfs_populator: registry.redhat.io/x@sha256:000" in text

    def test_no_warning_when_every_image_was_inspected(self):
        assert ":warning:" not in _header_text(_msg(1))
