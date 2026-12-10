import os

import pytest
from tasks.branching import (
    mtv_version_parts,
    render_release_conf,
    retarget_bundle_namespace,
    transform_tekton_content,
)
from tasks.konflux_stream import (
    build_btrfs_pds_block,
    transform_prod_stream,
    transform_rpa,
)


class TestMtvVersionParts:
    def test_splits_xy_and_version_name(self):
        assert mtv_version_parts("2.11.0") == ("2.11", "2-11")

    def test_two_digit_minor(self):
        assert mtv_version_parts("2.12.6") == ("2.12", "2-12")

    def test_invalid_version_raises(self):
        with pytest.raises(ValueError):
            mtv_version_parts("2-11")


class TestRenderReleaseConf:
    def test_forklift_has_mtv_version_and_ocp(self):
        out = render_release_conf(
            "forklift",
            version="2.11.0",
            release="v2.11",
            channel="release-v2.11",
            default_channel="release-v2.11",
            registry="migration-toolkit-virtualization",
            ocp_versions="v4.17-v4.19",
        )
        assert "MTV_VERSION=2.11.0" in out
        assert "CPE=2.11" in out
        assert "OCP_VERSIONS=v4.17-v4.19" in out
        assert out.endswith("\n")

    def test_console_plugin_uses_rversion_and_no_ocp(self):
        out = render_release_conf(
            "forklift-console-plugin",
            version="2.11.0",
            release="v2.11",
            channel="c",
            default_channel="d",
            registry="r",
            ocp_versions="ignored",
        )
        assert "RVERSION=2.11.0" in out
        assert "MTV_VERSION" not in out
        assert "OCP_VERSIONS" not in out

    def test_must_gather_uses_plain_version(self):
        out = render_release_conf(
            "forklift-must-gather",
            version="2.11.0",
            release="v2.11",
            channel="c",
            default_channel="d",
            registry="r",
            ocp_versions="",
        )
        assert "\nVERSION=2.11.0" in out
        assert "OCP_VERSIONS" not in out

    def test_unknown_origin_raises(self):
        with pytest.raises(ValueError):
            render_release_conf(
                "forklift-int",
                version="2.11.0",
                release="v2.11",
                channel="c",
                default_channel="d",
                registry="r",
                ocp_versions="",
            )


class TestRetargetBundleNamespace:
    def test_flips_dev_preview_namespace_to_release(self):
        src = (
            'ARG OPERATOR_IMAGE="registry.redhat.io/mtv-candidate/'
            'mtv-rhel9-operator@sha256:c401"\n'
            'ARG API_IMAGE="registry.redhat.io/mtv-candidate/mtv-api-rhel9@sha256:aa"\n'
        )
        out = retarget_bundle_namespace(
            src, "mtv-candidate", "migration-toolkit-virtualization"
        )
        assert "mtv-candidate" not in out
        assert out.count("/migration-toolkit-virtualization/") == 2
        # SHAs are untouched (bundle_sync refreshes those)
        assert "@sha256:c401" in out

    def test_noop_when_already_release(self):
        src = 'ARG X="registry.redhat.io/migration-toolkit-virtualization/mtv-x@sha256:1"\n'
        assert (
            retarget_bundle_namespace(
                src, "mtv-candidate", "migration-toolkit-virtualization"
            )
            == src
        )


class TestTransformTektonContent:
    def test_retargets_branch_and_stream(self):
        src = 'on-cel: "main"\napp: forklift-operator-dev-preview\n'
        out = transform_tekton_content(src, "2-11", "2.11", "dev-preview")
        assert '"release-2.11"' in out
        assert "forklift-operator-2-11" in out
        assert "dev-preview" not in out


class TestTransformProdStream:
    def test_full_transform(self):
        src = (
            "metadata:\n"
            "  annotations:\n"
            "    build.appstudio.openshift.io/pipeline: p\n"
            "  name: forklift-operator-dev-preview\n"
            "spec:\n"
            '  revision: "main"\n'
        )
        out = transform_prod_stream(src, "2-11", "2.11", "dev-preview")
        assert "forklift-operator-2-11" in out
        assert 'revision: "release-2.11"' in out
        assert (
            "    build.appstudio.openshift.io/request: configure-pac-no-mr" in out
        )
        # annotation is inserted right after the pipeline line
        lines = out.split("\n")
        i = lines.index("    build.appstudio.openshift.io/pipeline: p")
        assert lines[i + 1].strip() == (
            "build.appstudio.openshift.io/request: configure-pac-no-mr"
        )


class TestBuildBtrfsPdsBlock:
    def test_contains_version_fields(self):
        out = build_btrfs_pds_block("2-11", "2.11")
        assert "forklift-operator-int-pds-2-11" in out
        assert 'value: "2-11"' in out
        assert 'value: "release-2.11"' in out
        assert out.startswith("---\n")
        assert out.endswith("\n")


class TestTransformRpa:
    def test_retargets_version_registry_and_product_version(self):
        src = (
            "name: forklift-operator-rpa-stage-dev-preview-x\n"
            "registry: mtv-candidate\n"
            '      product_version: "9.99"\n'
        )
        out = transform_rpa(
            src, "2-11", "migration-toolkit-virtualization", "2.11",
            "dev-preview", "mtv-candidate",
        )
        assert "dev-preview" not in out
        assert "mtv-candidate" not in out
        assert "migration-toolkit-virtualization" in out
        assert '      product_version: "2.11"' in out


IDMS = """\
spec:
  imageDigestMirrors:
    - mirrors:
        - registry.stage.redhat.io/migration-toolkit-virtualization/mtv-api-rhel9
        - quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-2-11/forklift-api-2-11
        - quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-dev-preview/forklift-api-dev-preview
      source: registry.redhat.io/migration-toolkit-virtualization/mtv-api-rhel9
"""


class TestUpdateFbcIdms:
    def _args(self, **kw):
        from argparse import Namespace

        values = dict(version="5.1.0", apply=False, skip_fbc_idms=False)
        values.update(kw)
        return Namespace(**values)

    def _run(self, args, files=None, open_pr=""):
        import asyncio
        import subprocess
        import tempfile
        from unittest.mock import MagicMock, patch

        from pipelines import branching
        from wrappers.git import Git

        src = tempfile.mkdtemp()
        for rel, text in (files or {"README": "x"}).items():
            os.makedirs(os.path.dirname(os.path.join(src, rel)), exist_ok=True)
            with open(os.path.join(src, rel), "w") as f:
                f.write(text)
        for cmd in (
            ["init", "-q", "-b", "main"],
            ["add", "-A"],
            ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i"],
        ):
            subprocess.run(["git", "-C", src, *cmd], check=True)

        class LocalGit(Git):
            async def clone(self, url, depth=None, single_branch=None, branch=None):
                await Git.clone(self, src, branch=branch)

        gh = MagicMock()
        gh.open_pr_url.return_value = open_pr

        async def _inner():
            async with asyncio.TaskGroup() as tg:
                return await branching.update_fbc_idms.run(None, args, tg)

        with (
            patch("pipelines.branching.GHCLI", return_value=gh),
            patch("pipelines.branching.Git", LocalGit),
        ):
            return asyncio.run(_inner()), gh

    def test_dry_run_adds_stream_without_pr(self):
        result, gh = self._run(
            self._args(), {".tekton/images-mirror-set.yaml": IDMS}
        )
        assert not result.skipped, result.skip_reason
        assert result.stream == "5-1"
        assert result.branch == "idms-5-1"
        assert result.mirrors_added == 1
        gh.create_pr_for_repo.assert_not_called()

    def test_already_mirrored_is_skipped(self):
        content = IDMS.replace(
            "        - quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-dev-preview",
            "        - quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-5-1/forklift-api-5-1\n"
            "        - quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-dev-preview",
        )
        result, _ = self._run(
            self._args(), {".tekton/images-mirror-set.yaml": content}
        )
        assert result.skipped and "already mirrors 5-1" in result.skip_reason

    def test_open_pr_is_skipped(self):
        result, _ = self._run(self._args(), open_pr="https://github.com/x/pull/1")
        assert result.skipped and result.pr_url == "https://github.com/x/pull/1"

    def test_skip_flag(self):
        result, gh = self._run(self._args(skip_fbc_idms=True))
        assert result.skipped and result.skip_reason == "--skip-fbc-idms"
        gh.open_pr_url.assert_not_called()

    def test_error_becomes_skip(self):
        # Missing IDMS file: must not raise into the shared TaskGroup.
        result, _ = self._run(self._args(), {"README": "x"})
        assert result.skipped and "FileNotFoundError" in result.skip_reason
