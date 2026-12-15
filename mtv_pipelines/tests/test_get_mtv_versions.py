"""Tests for tasks/get_mtv_versions.py — release.conf version collection."""

from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest

from tasks.get_mtv_versions import get_mtv_versions


def _resp(status, text=""):
    resp = MagicMock()
    resp.status_code = status
    resp.text = text
    resp.url = "https://example.invalid/release.conf"
    return resp


def _run(repos, branches, raw_mappings, responses):
    """Run get_mtv_versions with the config accessors patched."""
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "tasks.get_mtv_versions.config.get_mtv_repositories",
                return_value=repos,
            )
        )
        stack.enter_context(
            patch(
                "tasks.get_mtv_versions.config.get_mtv_branches",
                return_value=branches,
            )
        )
        stack.enter_context(
            patch(
                "tasks.get_mtv_versions.config.get_raw_mappings",
                return_value=raw_mappings,
            )
        )
        if isinstance(responses, list):
            stack.enter_context(
                patch(
                    "tasks.get_mtv_versions.requests.get",
                    side_effect=responses,
                )
            )
        else:
            stack.enter_context(
                patch(
                    "tasks.get_mtv_versions.requests.get",
                    return_value=responses,
                )
            )
        return get_mtv_versions()


_GO_NFC = {
    "repos": {"go-nfc": "https://github.com/kubev2v/go-nfc"},
    "raw": {
        "go-nfc": "https://raw.invalid/go-nfc/{branch}/build/release.conf"
    },
}


class TestGetMtvVersions:
    def test_collects_version_per_branch(self):
        _GO_NFC_REPOS = _GO_NFC["repos"]
        _GO_NFC_RAW = _GO_NFC["raw"]
        result = _run(
            _GO_NFC_REPOS,
            ["main", "release-5.0"],
            _GO_NFC_RAW,
            [
                _resp(200, "VERSION=5.0.0\nCHANNEL=dev-preview"),
                _resp(200, "VERSION=5.0.1\nCHANNEL=release-v5.0"),
            ],
        )
        assert result == {"go-nfc": {"main": "5.0.0", "release-5.0": "5.0.1"}}

    def test_skips_branches_without_release_conf(self):
        # go-nfc tracks fewer streams than the global branch list: the
        # release-2.x fetches 404 and must be skipped, not fatal.
        result = _run(
            _GO_NFC["repos"],
            ["main", "release-2.12", "release-2.9"],
            _GO_NFC["raw"],
            [
                _resp(200, "VERSION=5.0.0"),
                _resp(404),
                _resp(404),
            ],
        )
        assert result == {"go-nfc": {"main": "5.0.0"}}

    def test_raises_on_server_error(self):
        # Anything that is not 200/404 can never legitimately mean "absent".
        with pytest.raises(RuntimeError):
            _run(
                _GO_NFC["repos"],
                ["main"],
                _GO_NFC["raw"],
                _resp(500),
            )

    def test_missing_version_in_release_conf_raises(self):
        with pytest.raises(RuntimeError):
            _run(_GO_NFC["repos"], ["main"], _GO_NFC["raw"], _resp(200))

    def test_real_config_maps_every_origin(self):
        # Every repository origin must have a raw mapping now that missing
        # mappings are no longer skipped (an unmapped origin would fetch ""
        # and crash the pipeline).
        from config import config

        repos = config.get_mtv_repositories()
        raw = config.get_raw_mappings()
        assert set(repos) <= set(raw), sorted(set(repos) - set(raw))
