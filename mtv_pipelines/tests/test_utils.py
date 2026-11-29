from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from models.dto import CommitDTO, JenkinsJobDTO, RepoDiffDTO
from semver import Version

import utils


class TestReplaceForQuay:
    def test_non_redhat_image_is_unchanged(self):
        image = "docker.io/library/nginx:latest"
        assert utils.replace_for_quay(image, Version(2, 11, 0)) == image

    def test_release_namespace_with_tag(self):
        image = (
            "registry.redhat.io/migration-toolkit-virtualization/mtv-api-rhel9:2.11.0"
        )
        result = utils.replace_for_quay(image, Version(2, 11, 0))
        assert result == (
            "quay.io/redhat-user-workloads/rh-mtv-1-tenant/"
            "forklift-operator-2-11/forklift-api-2-11:2.11.0"
        )

    def test_release_namespace_with_digest(self):
        image = (
            "registry.redhat.io/migration-toolkit-virtualization/"
            "mtv-api-rhel9@sha256:abc123"
        )
        result = utils.replace_for_quay(image, Version(2, 11, 0))
        assert result == (
            "quay.io/redhat-user-workloads/rh-mtv-1-tenant/"
            "forklift-operator-2-11/forklift-api-2-11@sha256:abc123"
        )

    def test_dev_preview_namespace(self):
        image = "registry.redhat.io/mtv-candidate/mtv-api-rhel9:2.12.0"
        result = utils.replace_for_quay(image, Version(2, 12, 0))
        assert result == (
            "quay.io/redhat-user-workloads/rh-mtv-1-tenant/"
            "forklift-operator-dev-preview/forklift-api-dev-preview:2.12.0"
        )

    def test_rhel10_component_uses_btrfs_tenant(self):
        image = (
            "registry.redhat.io/migration-toolkit-virtualization/"
            "mtv-virt-v2v-rhel10:2.11.0"
        )
        result = utils.replace_for_quay(image, Version(2, 11, 0))
        assert result.startswith(
            "quay.io/redhat-user-workloads/rh-mtv-btrfs-tenant/"
            "forklift-operator-int-2-11/virt-v2v-int-2-11:"
        )


class TestParseVersion:
    def test_patch_gt_zero_sets_previous_iib(self):
        fbc = MagicMock()
        fbc.for_bundle.ocps = ["v4.21"]

        utils.parse_version(fbc, Version(2, 11, 2))

        assert fbc.previous_iib_version == Version(2, 11, 1)
        assert fbc.previous_iib.version == Version(2, 11, 1)
        assert fbc.previous_iib.url == (
            "registry.redhat.io/redhat/redhat-operator-index:v4.21"
        )

    def test_patch_zero_does_not_set_previous_iib(self):
        class FBC:
            def __init__(self):
                self.for_bundle = MagicMock(ocps=["v4.21"])
                self.previous_iib_version = None
                self.previous_iib = None

        fbc = FBC()
        utils.parse_version(fbc, Version(2, 12, 0))

        assert fbc.previous_iib_version is None
        assert fbc.previous_iib is None


class TestExtractJiraKeys:
    def test_resolves_none_returns_empty(self):
        assert utils.extract_jira_keys("Resolves: none") == []

    def test_chore_without_resolves_returns_empty(self):
        assert utils.extract_jira_keys("chore(deps): bump something") == []

    def test_extracts_allowed_project_key(self):
        assert utils.extract_jira_keys("MTV-1234 fix migration bug") == ["MTV-1234"]

    def test_resolves_section_takes_priority_over_chore_prefix(self):
        text = "chore(release): update version\nResolves: MTV-9999"
        assert utils.extract_jira_keys(text) == ["MTV-9999"]

    def test_only_searches_before_pipe_without_resolves(self):
        text = "MTV-1111 initial change | MTV-2222 trailer"
        assert utils.extract_jira_keys(text) == ["MTV-1111"]

    def test_filters_disallowed_project_keys(self):
        assert utils.extract_jira_keys("FOO-1234 unrelated change") == []

    def test_deduplicates_keys(self):
        text = "MTV-1234 first mention and MTV-1234 again"
        assert utils.extract_jira_keys(text) == ["MTV-1234"]


class TestCollectJiraKeys:
    def _diff(self, repo: str, *issue_lists: list[str]) -> RepoDiffDTO:
        commits = [
            CommitDTO(
                sha=f"sha{i}",
                msg="msg",
                date="",
                author="",
                issues=issues,
            )
            for i, issues in enumerate(issue_lists)
        ]
        return RepoDiffDTO(repo=repo, version="2.12.0", diff=commits)

    def test_empty_diffs_returns_empty(self):
        assert utils.collect_jira_keys([]) == []

    def test_flattens_across_commits_and_repos(self):
        diffs = [
            self._diff("forklift", ["MTV-1"], ["MTV-2"]),
            self._diff("console", ["MTV-3"]),
        ]
        assert utils.collect_jira_keys(diffs) == ["MTV-1", "MTV-2", "MTV-3"]

    def test_deduplicates_case_insensitively_and_sorts(self):
        diffs = [
            self._diff("forklift", ["MTV-2"], ["mtv-2", "MTV-1"]),
            self._diff("console", ["MTV-1"]),
        ]
        # Case-insensitive dedup, returned in deterministic sorted order.
        assert utils.collect_jira_keys(diffs) == ["MTV-1", "MTV-2"]


class TestForkliftBranchFromJenkinsJob:
    def test_release_branch(self):
        job = JenkinsJobDTO(
            iib_version="2.11.0-38",
            job_name="test",
            build_number=1,
            ocp_version="v4.21",
            job_url="http://jenkins/job/test/1",
        )
        assert utils.forklift_branch_from_jenkins_job(job) == "release-2.11"

    def test_main_branch(self):
        job = JenkinsJobDTO(
            iib_version="5.1.0-1",
            job_name="test",
            build_number=1,
            ocp_version="v5.1",
            job_url="http://jenkins/job/test/1",
        )
        assert utils.forklift_branch_from_jenkins_job(job) == "main"

    def test_release_5_0_branch(self):
        job = JenkinsJobDTO(
            iib_version="5.0.0-1",
            job_name="test",
            build_number=1,
            ocp_version="v5.0",
            job_url="http://jenkins/job/test/1",
        )
        assert utils.forklift_branch_from_jenkins_job(job) == "release-5.0"

    def test_unknown_version_raises(self):
        job = JenkinsJobDTO(
            iib_version="1.0.0-1",
            job_name="test",
            build_number=1,
            ocp_version="v4.18",
            job_url="http://jenkins/job/test/1",
        )
        with pytest.raises(ValueError, match="No forklift branch found"):
            utils.forklift_branch_from_jenkins_job(job)


class TestIibShortForTargetOcp:
    def test_rewrites_v50_to_v422(self):
        assert utils.iib_short_for_target_ocp(
            "forklift-fbc-prod-v50:on-pr-abc", "4.22"
        ) == "forklift-fbc-prod-v422:on-pr-abc"

    def test_rewrites_v50_to_v50_for_ocp_5(self):
        assert utils.iib_short_for_target_ocp(
            "forklift-fbc-prod-v50:on-pr-abc", "5.0"
        ) == "forklift-fbc-prod-v50:on-pr-abc"


class TestCaBundle:
    def teardown_method(self):
        if utils._CA_BUNDLE_CACHE:
            Path(utils._CA_BUNDLE_CACHE).unlink(missing_ok=True)
        utils._CA_BUNDLE_CACHE = None

    def test_merges_public_and_internal(self, tmp_path):
        public = tmp_path / "public.pem"
        internal = tmp_path / "root.pem"
        public.write_text("PUBLIC ROOTS")
        internal.write_text("INTERNAL ROOTS")
        with (
            patch("utils.certifi.where", return_value=str(public)),
            patch("utils.get_root_cert_path", return_value=str(internal)),
        ):
            bundle = Path(utils.ca_bundle()).read_text()
        assert "PUBLIC ROOTS" in bundle
        assert "INTERNAL ROOTS" in bundle

    def test_missing_internal_degrades_to_public(self, tmp_path):
        public = tmp_path / "public.pem"
        public.write_text("PUBLIC ROOTS")
        with (
            patch("utils.certifi.where", return_value=str(public)),
            patch(
                "utils.get_root_cert_path",
                return_value=str(tmp_path / "absent.pem"),
            ),
        ):
            bundle = Path(utils.ca_bundle()).read_text()
        assert "PUBLIC ROOTS" in bundle
        assert "INTERNAL" not in bundle

    def test_cached_after_first_call(self, tmp_path):
        public = tmp_path / "public.pem"
        internal = tmp_path / "root.pem"
        public.write_text("PUBLIC ROOTS")
        internal.write_text("INTERNAL ROOTS")
        with (
            patch("utils.certifi.where", return_value=str(public)),
            patch("utils.get_root_cert_path", return_value=str(internal)),
        ):
            assert utils.ca_bundle() == utils.ca_bundle()

    def test_unreadable_internal_raises(self):
        with (
            patch("utils.certifi.where", return_value="/certs/public.pem"),
            patch("utils.get_root_cert_path", return_value="/certs/root.pem"),
            patch.object(
                Path, "read_bytes", side_effect=[b"PUBLIC", PermissionError()]
            ),
        ):
            with pytest.raises(PermissionError):
                utils.ca_bundle()
