"""Tests for the onboard_component text transforms (tasks/onboard_component.py,
tasks/fbc_idms.py) and the shared helpers they rely on. Snippets are trimmed
copies of the real files."""

import json
from unittest.mock import MagicMock, patch

import yaml

from tasks import fbc_idms
from tasks import onboard_component as oc
from tasks.dep_bump import rpm_refresh_section

CONTAINERFILE = """\
FROM registry.redhat.io/ubi9/go-toolset:9.8 AS builder
RUN go build -o nutanix-nfs-populator ./cmd/nutanix-nfs-populator

FROM registry.redhat.io/ubi9-minimal:9.8
RUN microdnf -y install qemu-img tar && microdnf clean all
LABEL \\
    com.redhat.component="mtv-nutanix-nfs-populator-container" \\
    name="${REGISTRY}/mtv-nutanix-nfs-populator-rhel9" \\
    io.k8s.description="Migration Toolkit for Virtualization - Nutanix NFS Volume Populator" \\
    description="Migration Toolkit for Virtualization - Nutanix NFS Volume Populator" \\
    cpe="cpe:/a:redhat:migration_toolkit_virtualization:${CPE}::el9"
"""

PYXIS = """\
repositories:
  - base_rhel_version: rhel9
    image_type: 'layered'
    repository:
      repository: migration-toolkit-virtualization/mtv-old-rhel9
      release_categories:
      - Generally Available
      content_stream_tags:
      - "2.12"
      display_data:
        name: mtv-old
        long_description: 'Old'
      contacts:
      - email_address: old@redhat.com
        type: Doc Owner
  - base_rhel_version: rhel10
    image_type: 'layered'
    repository:
      repository: migration-toolkit-virtualization/mtv-go-nfc-rhel10
      release_categories:
      - Generally Available
      includes_multiple_content_streams: true
      content_stream_tags:
      - "5.0"
      - "5.1"
      team_id: 63d2492cfd1c4f5552a0757d
      display_data:
        name: mtv-go-nfc
        long_description: 'Migration Toolkit for Virtualization - Go NFC'
        openshift_tags: None
      contacts:
      - email_address: new@redhat.com
        type: Doc Owner
      fbc_opt_in: false
  - base_rhel_version: rhel10
    image_type: 'layered'
    repository:
      repository: mtv-candidate/mtv-go-nfc-rhel10
      release_categories:
      - Tech Preview
      content_stream_tags:
      - "5.0"
      display_data:
        name: mtv-go-nfc-candidate
        long_description: 'Migration Toolkit for Virtualization - Go NFC'
      contacts:
      - email_address: new@redhat.com
        type: Doc Owner
"""
NAMESPACES = {
    "migration-toolkit-virtualization": "",
    "mtv-candidate": "-candidate",
}

LISTING = """\
name: Migration Toolkit for Virtualization

repositories:
  - 608c6ac1cb52424543b09acd
  - 65a4f3eb0a8c9237cbc666e1

short_description: Migration Toolkit for Virtualization
"""

TENANT = """\
---
apiVersion: appstudio.redhat.com/v1alpha1
kind: Component
metadata:
  name: openstack-populator-5-0
  namespace: rh-mtv-1-tenant
  annotations:
    build.appstudio.openshift.io/pipeline: '{"name":"docker-build-oci-ta","bundle":"latest"}'
    build.appstudio.openshift.io/request: configure-pac-no-mr
spec:
  application: forklift-operator-5-0
  componentName: openstack-populator-5-0
  build-nudges-ref: ["forklift-operator-bundle-5-0"]
  source:
    git:
      revision: "release-5.0"
      url: https://github.com/kubev2v/forklift
      dockerfileUrl: build/openstack-populator/Containerfile-downstream
      context: ./
---
apiVersion: appstudio.redhat.com/v1alpha1
kind: ImageRepository
metadata:
  name: imagerepository-for-openstack-populator-5-0
  labels:
    appstudio.redhat.com/component: openstack-populator-5-0
spec:
  image:
    name: rh-mtv-1-tenant/forklift-operator-5-0/openstack-populator-5-0
    visibility: public
---
apiVersion: appstudio.redhat.com/v1alpha1
kind: Component
metadata:
  name: ova-provider-server-5-0
spec:
  componentName: ova-provider-server-5-0
"""

RPA = """\
spec:
  data:
    mapping:
      components:
        - name: hyperv-provider-server-5-0
          repositories:
            - url: "registry.stage.redhat.io/migration-toolkit-virtualization/mtv-hyperv-provider-server-rhel9"
        - name: openstack-populator-5-0
          repositories:
            - url: "registry.stage.redhat.io/migration-toolkit-virtualization/mtv-openstack-populator-rhel9"
        - name: ova-provider-server-5-0
          repositories:
            - url: "registry.stage.redhat.io/migration-toolkit-virtualization/mtv-ova-provider-server-rhel9"
    defaults:
      tags: []
"""

DIGEST = "sha256:" + "a" * 64
BUNDLE = f"""\
FROM registry.redhat.io/ubi9/python-312 AS builder

ARG MUST_GATHER_IMAGE="registry.redhat.io/mtv-candidate/mtv-must-gather-rhel9@{DIGEST}"

ARG OPENSTACK_POPULATOR_IMAGE="registry.redhat.io/mtv-candidate/mtv-openstack-populator-rhel9@{DIGEST}"

ARG VSPHERE_COPY_OFFLOAD_POPULATOR_IMAGE="registry.redhat.io/mtv-candidate/mtv-vsphere-rhel9@{DIGEST}"

RUN source ./images.conf
"""

IMAGES_CONF = """\
read -a split_image <<< $OVIRT_POPULATOR_IMAGE
export OVIRT_POPULATOR_IMAGE="quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-5-0/ovirt-populator-5-0@${split_image[-1]}"

read -a split_image <<< $OPENSTACK_POPULATOR_IMAGE
export OPENSTACK_POPULATOR_IMAGE="quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-5-0/openstack-populator-5-0@${split_image[-1]}"

read -a split_image <<< $MUST_GATHER_IMAGE
"""

RPMS_IN = """\
packages:
  - tar
contentOrigin:
  repofiles:
    - ./redhat.repo
context:
  containerfile:
    file: ../../build/openstack-populator/Containerfile-downstream
arches: [x86_64]
"""

IDMS = """\
spec:
  imageDigestMirrors:
    - mirrors:
        - registry.stage.redhat.io/migration-toolkit-virtualization/mtv-openstack-populator-rhel9
        - quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-2-11/openstack-populator-2-11
        - quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-dev-preview/openstack-populator-dev-preview
      source: registry.redhat.io/migration-toolkit-virtualization/mtv-openstack-populator-rhel9
    - mirrors:
        - quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-dev-preview/hyperv-provider-server-dev-preview
      source: registry.redhat.io/migration-toolkit-virtualization/mtv-hyperv-provider-server-rhel9
    - mirrors:
        - quay.io/redhat-user-workloads/rh-mtv-btrfs-tenant/forklift-operator-int-dev-preview/virt-v2v-int-dev-preview
      source: registry.redhat.io/migration-toolkit-virtualization/mtv-virt-v2v-int-rhel10
    - mirrors:
        - registry.stage.redhat.io/migration-toolkit-virtualization/mtv-legacy-rhel8
      source: registry.redhat.io/migration-toolkit-virtualization/mtv-legacy-rhel8
"""

DEVEL_IDMS = """\
    - mirrors:
        - registry.stage.redhat.io/${repo}/mtv-openstack-populator-rhel9
        - quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-${version}/openstack-populator-${version}
      source: registry.redhat.io/${repo}/mtv-openstack-populator-rhel9
    - mirrors:
        - registry.stage.redhat.io/${repo}/mtv-ova-provider-server-rhel9
      source: registry.redhat.io/${repo}/mtv-ova-provider-server-rhel9
"""


def _idempotent(fn, content, *args):
    new, changed = fn(content, *args)
    assert changed
    again, changed_again = fn(new, *args)
    assert not changed_again and again == new
    return new


class TestInputs:
    def test_parse_containerfile(self):
        spec = oc.parse_containerfile(CONTAINERFILE)
        assert spec == {
            "downstream": "mtv-nutanix-nfs-populator-rhel9",
            "rhel": "rhel9",
            "description": "Migration Toolkit for Virtualization - Nutanix NFS Volume Populator",
            "rpms": ["qemu-img", "tar"],
        }

    def test_stream_helpers(self):
        versions = {"main": "5.1.0", "release-5.0": "5.0.0"}
        assert oc.stream_branch("dev-preview") == "main"
        assert oc.stream_branch("5-0") == "release-5.0"
        assert oc.stream_xy("dev-preview", versions) == "5.1"
        assert oc.stream_xy("5-0", versions) == "5.0"
        assert (
            oc.default_arg("nutanix-nfs-populator")
            == "NUTANIX_NFS_POPULATOR_IMAGE"
        )
        assert (
            oc.display_name("mtv-nutanix-nfs-populator-rhel9")
            == "mtv-nutanix-nfs-populator"
        )


class TestPyxis:
    def _add(self, content=PYXIS):
        return oc.add_pyxis_entries(
            content,
            "mtv-nutanix-nfs-populator-rhel9",
            "rhel9",
            "Migration Toolkit for Virtualization - Nutanix NFS Volume Populator",
            ["5.0", "5.1"],
            NAMESPACES,
        )

    def test_clones_newest_entry_per_namespace(self):
        new, changed = self._add()
        assert changed
        repos = yaml.safe_load(new)["repositories"]
        ga, cand = repos[-2]["repository"], repos[-1]["repository"]
        assert repos[-2]["base_rhel_version"] == "rhel9"
        assert (
            ga["repository"]
            == "migration-toolkit-virtualization/mtv-nutanix-nfs-populator-rhel9"
        )
        assert (
            cand["repository"]
            == "mtv-candidate/mtv-nutanix-nfs-populator-rhel9"
        )
        assert ga["display_data"]["name"] == "mtv-nutanix-nfs-populator"
        assert (
            cand["display_data"]["name"]
            == "mtv-nutanix-nfs-populator-candidate"
        )
        assert ga["release_categories"] == ["Generally Available"]
        assert cand["release_categories"] == ["Tech Preview"]
        assert ga["content_stream_tags"] == ["5.0", "5.1"]
        assert cand["content_stream_tags"] == ["5.0", "5.1"]
        assert ga["display_data"]["long_description"].endswith(
            "Nutanix NFS Volume Populator"
        )
        # contacts/team come from the newest entry (go-nfc), not the old one
        assert ga["contacts"] == [
            {"email_address": "new@redhat.com", "type": "Doc Owner"}
        ]
        assert ga["team_id"] == "63d2492cfd1c4f5552a0757d"

    def test_idempotent(self):
        new, _ = self._add()
        assert self._add(new) == (new, False)

    def test_listing(self):
        new = _idempotent(
            oc.add_listing_repo, LISTING, "6aaaaaaaaaaaaaaaaaaaaaaa"
        )
        assert (
            yaml.safe_load(new)["repositories"][-1]
            == "6aaaaaaaaaaaaaaaaaaaaaaa"
        )
        assert "\n  - 6aaaaaaaaaaaaaaaaaaaaaaa\n\nshort_description" in new


class TestKonflux:
    def test_tenant_component_cloned_without_pac_no_mr(self):
        new = _idempotent(
            oc.add_tenant_component,
            TENANT,
            "openstack-populator",
            "nutanix-nfs-populator",
            "5-0",
        )
        docs = [d for d in yaml.safe_load_all(new) if d]
        names = [d["metadata"]["name"] for d in docs]
        assert names == [
            "openstack-populator-5-0",
            "imagerepository-for-openstack-populator-5-0",
            "nutanix-nfs-populator-5-0",
            "imagerepository-for-nutanix-nfs-populator-5-0",
            "ova-provider-server-5-0",
        ]
        comp = docs[2]
        assert comp["spec"]["build-nudges-ref"] == [
            "forklift-operator-bundle-5-0"
        ]
        assert comp["spec"]["source"]["git"]["dockerfileUrl"] == (
            "build/nutanix-nfs-populator/Containerfile-downstream"
        )
        assert (
            "build.appstudio.openshift.io/request"
            not in comp["metadata"]["annotations"]
        )
        assert docs[3]["spec"]["image"]["name"] == (
            "rh-mtv-1-tenant/forklift-operator-5-0/nutanix-nfs-populator-5-0"
        )

    def test_tenant_missing_reference_is_noop(self):
        assert oc.add_tenant_component(
            TENANT, "nope", "nutanix-nfs-populator", "5-0"
        ) == (
            TENANT,
            False,
        )

    def test_rpa_mapping_alphabetical(self):
        new = _idempotent(
            oc.add_rpa_mapping,
            RPA,
            "openstack-populator",
            "mtv-openstack-populator-rhel9",
            "nutanix-nfs-populator",
            "mtv-nutanix-nfs-populator-rhel9",
            "5-0",
        )
        comps = yaml.safe_load(new)["spec"]["data"]["mapping"]["components"]
        assert [c["name"] for c in comps] == [
            "hyperv-provider-server-5-0",
            "nutanix-nfs-populator-5-0",
            "openstack-populator-5-0",
            "ova-provider-server-5-0",
        ]
        assert comps[1]["repositories"][0]["url"] == (
            "registry.stage.redhat.io/migration-toolkit-virtualization/"
            "mtv-nutanix-nfs-populator-rhel9"
        )

    def test_rpa_mapping_appends_after_last(self):
        new, changed = oc.add_rpa_mapping(
            RPA,
            "openstack-populator",
            "mtv-openstack-populator-rhel9",
            "zz-populator",
            "mtv-zz-rhel9",
            "5-0",
        )
        assert changed
        comps = yaml.safe_load(new)["spec"]["data"]["mapping"]["components"]
        assert comps[-1]["name"] == "zz-populator-5-0"
        assert yaml.safe_load(new)["spec"]["data"]["defaults"] == {"tags": []}

    def test_uses_incrementer(self):
        assert oc.uses_incrementer(
            '          - "{{ labels.version }}-{{ incrementer }}"\n'
        )
        assert oc.uses_incrementer("- x-{{incrementer}}")
        assert not oc.uses_incrementer(RPA)
        assert not oc.uses_incrementer(
            '          - "{{ labels.version }}-{{ timestamp }}"\n'
        )


class TestForklift:
    def test_bundle_arg_alphabetical_with_zero_digest(self):
        new = _idempotent(
            oc.add_bundle_arg,
            BUNDLE,
            "OPENSTACK_POPULATOR_IMAGE",
            "NUTANIX_NFS_POPULATOR_IMAGE",
            "mtv-openstack-populator-rhel9",
            "mtv-nutanix-nfs-populator-rhel9",
        )
        expected = (
            'ARG NUTANIX_NFS_POPULATOR_IMAGE="registry.redhat.io/mtv-candidate/'
            f'mtv-nutanix-nfs-populator-rhel9@{oc.ZERO_DIGEST}"\n\n'
            "ARG OPENSTACK_POPULATOR_IMAGE="
        )
        assert expected in new

    def test_bundle_arg_after_last(self):
        new, changed = oc.add_bundle_arg(
            BUNDLE,
            "OPENSTACK_POPULATOR_IMAGE",
            "ZZ_IMAGE",
            "mtv-openstack-populator-rhel9",
            "mtv-zz-rhel9",
        )
        assert changed
        assert f'mtv-vsphere-rhel9@{DIGEST}"\n\nARG ZZ_IMAGE=' in new

    def test_images_conf_next_to_reference(self):
        new = _idempotent(
            oc.add_images_conf,
            IMAGES_CONF,
            "OPENSTACK_POPULATOR_IMAGE",
            "NUTANIX_NFS_POPULATOR_IMAGE",
            "openstack-populator",
            "nutanix-nfs-populator",
        )
        assert (
            'openstack-populator-5-0@${split_image[-1]}"\n\n'
            "read -a split_image <<< $NUTANIX_NFS_POPULATOR_IMAGE\n"
            'export NUTANIX_NFS_POPULATOR_IMAGE="quay.io/redhat-user-workloads/'
            "rh-mtv-1-tenant/forklift-operator-5-0/nutanix-nfs-populator-5-0"
            '@${split_image[-1]}"\n\nread -a split_image <<< $MUST_GATHER_IMAGE'
        ) in new

    def test_render_rpms_in(self):
        out = yaml.safe_load(
            oc.render_rpms_in(
                RPMS_IN,
                "openstack-populator",
                "nutanix-nfs-populator",
                ["qemu-img", "tar"],
            )
        )
        assert out["packages"] == ["qemu-img", "tar"]
        assert out["context"]["containerfile"]["file"] == (
            "../../build/nutanix-nfs-populator/Containerfile-downstream"
        )
        assert out["contentOrigin"] == {"repofiles": ["./redhat.repo"]}


class TestReleng:
    def test_cmp_mapping(self):
        cfg = (
            "cmp_mappings:\n"
            "  mtv-openstack-populator-rhel9:\n"
            '    upstream: "openstack-populator"\n'
            '    origin: "forklift"\n'
            '    arg: "OPENSTACK_POPULATOR_IMAGE"\n'
            "  mtv-ova-provider-server-rhel9:\n"
            '    upstream: "ova-provider-server"\n'
        )
        new = _idempotent(
            oc.add_cmp_mapping,
            cfg,
            "mtv-openstack-populator-rhel9",
            "mtv-nutanix-nfs-populator-rhel9",
            "nutanix-nfs-populator",
            "forklift",
            "NUTANIX_NFS_POPULATOR_IMAGE",
        )
        maps = yaml.safe_load(new)["cmp_mappings"]
        assert list(maps)[1] == "mtv-nutanix-nfs-populator-rhel9"
        assert maps["mtv-nutanix-nfs-populator-rhel9"] == {
            "upstream": "nutanix-nfs-populator",
            "origin": "forklift",
            "arg": "NUTANIX_NFS_POPULATOR_IMAGE",
        }

    def test_line_after(self):
        conf = (
            "ovirt-populator=OVIRT\nopenstack-populator=OPENSTACK\nova=OVA\n"
        )
        new = _idempotent(
            oc.add_line_after,
            conf,
            "openstack-populator=",
            "nutanix-nfs-populator=NUTANIX",
        )
        assert new == (
            "ovirt-populator=OVIRT\nopenstack-populator=OPENSTACK\n"
            "nutanix-nfs-populator=NUTANIX\nova=OVA\n"
        )

    def test_json_pair(self):
        script = (
            "# x\n"
            'cmps=\'{"mtv-openstack-populator-rhel9":"openstack-populator", "b": "c"}\'\n'
            "echo done\n"
        )
        new = _idempotent(
            oc.add_json_pair,
            script,
            "cmps",
            "mtv-openstack-populator-rhel9",
            "mtv-nutanix-nfs-populator-rhel9",
            "nutanix-nfs-populator",
        )
        line = new.splitlines()[1]
        assert json.loads(line[len("cmps='") : -1])[
            "mtv-nutanix-nfs-populator-rhel9"
        ] == ("nutanix-nfs-populator")

    def test_devel_idms_clone(self):
        new = _idempotent(
            oc.clone_mirror_blocks,
            DEVEL_IDMS,
            "mtv-openstack-populator-rhel9",
            "mtv-nutanix-nfs-populator-rhel9",
            "openstack-populator",
            "nutanix-nfs-populator",
        )
        assert (
            "      source: registry.redhat.io/${repo}/mtv-openstack-populator-rhel9\n"
            "    - mirrors:\n"
            "        - registry.stage.redhat.io/${repo}/mtv-nutanix-nfs-populator-rhel9\n"
            "        - quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-"
            "${version}/nutanix-nfs-populator-${version}\n"
            "      source: registry.redhat.io/${repo}/mtv-nutanix-nfs-populator-rhel9\n"
            "    - mirrors:\n"
            "        - registry.stage.redhat.io/${repo}/mtv-ova-provider-server-rhel9\n"
        ) in new


class TestFbcIdms:
    def test_component_block_has_exactly_requested_streams(self):
        new, added = fbc_idms.add_component_blocks(
            IDMS,
            "mtv-openstack-populator-rhel9",
            "mtv-nutanix-nfs-populator-rhel9",
            "nutanix-nfs-populator",
            ["dev-preview", "5-0"],
        )
        assert added == 1
        mirrors = yaml.safe_load(new)["spec"]["imageDigestMirrors"]
        block = mirrors[1]
        assert block["source"] == (
            "registry.redhat.io/migration-toolkit-virtualization/mtv-nutanix-nfs-populator-rhel9"
        )
        assert block["mirrors"] == [
            "registry.stage.redhat.io/migration-toolkit-virtualization/mtv-nutanix-nfs-populator-rhel9",
            "quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-5-0/nutanix-nfs-populator-5-0",
            "quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-dev-preview/nutanix-nfs-populator-dev-preview",
        ]
        assert fbc_idms.add_component_blocks(
            new,
            "mtv-openstack-populator-rhel9",
            "mtv-nutanix-nfs-populator-rhel9",
            "nutanix-nfs-populator",
            ["dev-preview", "5-0"],
        ) == (new, 0)

    def test_stream_backfill_before_dev_preview_including_int(self):
        new, added = fbc_idms.add_stream_mirrors(IDMS, "5-0")
        assert added == 3
        mirrors = yaml.safe_load(new)["spec"]["imageDigestMirrors"]
        assert mirrors[0]["mirrors"][-2:] == [
            "quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-5-0/openstack-populator-5-0",
            "quay.io/redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-dev-preview/openstack-populator-dev-preview",
        ]
        assert mirrors[2]["mirrors"][0] == (
            "quay.io/redhat-user-workloads/rh-mtv-btrfs-tenant/forklift-operator-int-5-0/virt-v2v-int-5-0"
        )
        # a block without a dev-preview mirror is left alone
        assert mirrors[3]["mirrors"] == [
            "registry.stage.redhat.io/migration-toolkit-virtualization/mtv-legacy-rhel8"
        ]
        assert fbc_idms.add_stream_mirrors(new, "5-0") == (new, 0)

    def test_stream_backfill_only_existing_repos(self):
        seen = []

        def exists(path):
            seen.append(path)
            return "hyperv" not in path

        new, added = fbc_idms.add_stream_mirrors(IDMS, "5-0", exists)
        assert added == 2
        assert "hyperv-provider-server-5-0" not in new
        assert (
            "redhat-user-workloads/rh-mtv-1-tenant/forklift-operator-5-0/openstack-populator-5-0"
            in seen
        )

    def test_stream_sort_key(self):
        assert sorted(
            ["dev-preview", "5-0", "2-12", "2-9"], key=fbc_idms.stream_sort_key
        ) == [
            "2-9",
            "2-12",
            "5-0",
            "dev-preview",
        ]


class TestSharedHelpers:
    def test_rpm_refresh_section_matches_refresh_script_grep(self):
        """scripts/rpm_refresh_prs.sh greps these two lines; keep them stable."""
        body = "\n".join(
            rpm_refresh_section(
                "scripts/rpm_lockfile_refresh.sh", [".konflux/x"], "Why."
            )
        )
        assert "## RPM lockfiles need a refresh" in body
        assert (
            "  scripts/rpm_lockfile_refresh.sh /path/to/checkout .konflux/x"
            in body
        )
        assert (
            "Why. On an x86_64 VM, from a checkout of this PR branch:" in body
        )

    def test_gitlab_create_and_find_mr(self):
        from wrappers import gitlab

        created = MagicMock(status_code=201)
        created.json.return_value = {"web_url": "https://gl/mr/1"}
        listed = MagicMock(status_code=200)
        listed.json.return_value = [{"web_url": "https://gl/mr/2"}]
        with (
            patch(
                "wrappers.gitlab.requests.post", return_value=created
            ) as post,
            patch("wrappers.gitlab.requests.get", return_value=listed) as get,
        ):
            assert (
                gitlab.create_mr(
                    "t", "https://gl", "releng/x", "b", "main", "T", "D"
                )
                == "https://gl/mr/1"
            )
            assert (
                gitlab.open_mr_url("t", "https://gl", "releng/x", "b")
                == "https://gl/mr/2"
            )
        assert (
            post.call_args.args[0]
            == "https://gl/api/v4/projects/releng%2Fx/merge_requests"
        )
        assert post.call_args.kwargs["data"]["source_branch"] == "b"
        assert get.call_args.kwargs["params"] == {
            "source_branch": "b",
            "state": "opened",
        }

    def test_gh_create_pr_for_repo_returns_url(self):
        from wrappers.gh_cli import GHCLI

        out = MagicMock(
            returncode=0,
            stdout=b"https://github.com/kubev2v/mtv-fbc/pull/42\n",
        )
        with patch("wrappers.gh_cli.subprocess.run", return_value=out):
            assert GHCLI(".").create_pr_for_repo(
                "kubev2v/mtv-fbc", "t", "b", "main", "h"
            ) == ("https://github.com/kubev2v/mtv-fbc/pull/42")


def _run_task(task, data, args):
    import asyncio

    async def _inner():
        async with asyncio.TaskGroup() as tg:
            return await task.run(data, args, tg)

    return asyncio.run(_inner())


class TestPipelineTasks:
    def _args(self, **kw):
        from argparse import Namespace

        from pipelines import onboard_component as pl

        values = dict(
            component="nutanix-nfs-populator",
            streams=["dev-preview", "5-0"],
            targets=pl.TARGETS,
            containerfile=None,
            downstream_name=None,
            description=None,
            rpms=None,
            arg=None,
            content_stream_tags=None,
            apply=False,
        )
        values.update(kw)
        return Namespace(**values)

    def test_resolve_component_derives_spec(self):
        from pipelines import onboard_component as pl

        resp = MagicMock(status_code=200, text=CONTAINERFILE)
        with patch(
            "pipelines.onboard_component.requests.get", return_value=resp
        ) as get:
            spec = _run_task(pl.resolve_component, None, self._args())
        assert get.call_args.args[0].endswith(
            "/main/build/nutanix-nfs-populator/Containerfile-downstream"
        )
        assert not spec.skipped, spec.skip_reason
        assert spec.downstream == "mtv-nutanix-nfs-populator-rhel9"
        assert spec.rhel == "rhel9"
        assert spec.rpms == ["qemu-img", "tar"]
        assert spec.arg == "NUTANIX_NFS_POPULATOR_IMAGE"
        assert spec.dry_run

    def test_resolve_component_rejects_unknown_stream(self):
        from pipelines import onboard_component as pl

        with patch("pipelines.onboard_component.requests.get") as get:
            spec = _run_task(
                pl.resolve_component, None, self._args(streams=["9-9"])
            )
        assert spec.skipped and "9-9" in spec.skip_reason
        get.assert_not_called()

    def test_resolve_component_rejects_noncanonical_stream(self):
        from pipelines import onboard_component as pl

        # "5.0" would map to release-5.0 but break tenant/FBC lookups.
        with patch("pipelines.onboard_component.requests.get") as get:
            spec = _run_task(
                pl.resolve_component, None, self._args(streams=["5.0"])
            )
        assert (
            spec.skipped and "aren't Konflux stream names" in spec.skip_reason
        )
        get.assert_not_called()

    def _local_git(self, tmp_path, files):
        """Git stand-in whose clone copies a local repo seeded with *files*."""
        import subprocess

        from wrappers.git import Git

        src = tmp_path / "src"
        src.mkdir()
        for rel, text in files.items():
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_text(text)
        for cmd in (
            ["init", "-q", "-b", "main"],
            ["add", "-A"],
            [
                "-c",
                "user.email=t@t",
                "-c",
                "user.name=t",
                "commit",
                "-qm",
                "init",
            ],
        ):
            subprocess.run(["git", "-C", str(src), *cmd], check=True)

        class LocalGit(Git):
            async def clone(
                self, url, depth=None, single_branch=None, branch=None
            ):
                await Git.clone(self, str(src), branch=branch)

        return LocalGit

    def test_github_change_dry_run_logs_without_pushing(self, tmp_path):
        import asyncio

        from pipelines import onboard_component as pl

        gh = MagicMock()
        gh.open_pr_url.return_value = ""
        local = self._local_git(
            tmp_path, {"a.conf": "openstack-populator=X\n"}
        )

        def edit(root):
            pl._edit(
                root,
                "a.conf",
                lambda c: oc.add_line_after(c, "openstack-populator=", "n=Y"),
            )
            return ["note"], "body"

        with (
            patch("pipelines.onboard_component.GHCLI", return_value=gh),
            patch("pipelines.onboard_component.Git", local),
        ):
            result = asyncio.run(
                pl._github_change(
                    "releng", "o/r", "main", "onboard-n", "t", edit, True
                )
            )
        assert not result.skipped
        assert result.files == ["a.conf"]
        assert result.notes == ["note"]
        gh.create_pr_for_repo.assert_not_called()
        gh.auth.assert_not_called()

    def test_github_change_no_changes_is_already_onboarded(self, tmp_path):
        import asyncio

        from pipelines import onboard_component as pl

        gh = MagicMock()
        gh.open_pr_url.return_value = ""
        local = self._local_git(
            tmp_path, {"a.conf": "openstack-populator=X\nn=Y\n"}
        )

        def edit(root):
            pl._edit(
                root,
                "a.conf",
                lambda c: oc.add_line_after(c, "openstack-populator=", "n=Y"),
            )
            return [], "body"

        with (
            patch("pipelines.onboard_component.GHCLI", return_value=gh),
            patch("pipelines.onboard_component.Git", local),
        ):
            result = asyncio.run(
                pl._github_change(
                    "releng", "o/r", "main", "onboard-n", "t", edit, False
                )
            )
        assert result.skipped and "already onboarded" in result.skip_reason
        gh.create_pr_for_repo.assert_not_called()

    def test_github_change_skips_when_pr_open(self):
        import asyncio

        from pipelines import onboard_component as pl

        gh = MagicMock()
        gh.open_pr_url.return_value = "https://github.com/o/r/pull/1"
        with (
            patch("pipelines.onboard_component.GHCLI", return_value=gh),
            patch("pipelines.onboard_component.Git") as m_git,
        ):
            result = asyncio.run(
                pl._github_change(
                    "fbc", "o/r", "main", "onboard-n", "t", MagicMock(), False
                )
            )
        assert result.skipped and result.url == "https://github.com/o/r/pull/1"
        m_git.assert_not_called()

    def test_gate_and_guard(self):
        import asyncio

        from models.dto import OnboardSpecDTO
        from pipelines import onboard_component as pl

        spec = OnboardSpecDTO(component="c")
        out = pl._gate("fbc", "o/r", spec, self._args(targets=["releng"]))
        assert out[0].skipped and out[0].skip_reason == "not selected"

        async def boom():
            raise RuntimeError("clone failed")

        out = asyncio.run(pl._guarded("fbc", "o/r", boom()))
        assert out[0].skipped and "clone failed" in out[0].skip_reason


class TestReviewFixes:
    def test_rpms_from_every_runtime_install_with_continuations(self):
        text = (
            "FROM registry.redhat.io/ubi9/go-toolset:9.8 AS builder\n"
            "RUN dnf -y install gcc\n"
            "FROM registry.redhat.io/ubi9-minimal:9.8\n"
            "RUN microdnf -y install qemu-img \\\n"
            "    nbdkit && microdnf clean all\n"
            "RUN microdnf install -y tar qemu-img\n"
        )
        assert oc.parse_containerfile(text)["rpms"] == [
            "qemu-img",
            "nbdkit",
            "tar",
        ]

    def test_containerfile_override_in_tenant_and_rpms_in(self):
        tenant = (
            "---\n"
            "apiVersion: appstudio.redhat.com/v1alpha1\n"
            "kind: Component\n"
            "metadata:\n"
            "  name: openstack-populator-5-0\n"
            "spec:\n"
            "  source:\n"
            "    git:\n"
            "      dockerfileUrl: build/openstack-populator/Containerfile-downstream\n"
            "---\n"
            "kind: ImageRepository\n"
            "metadata:\n"
            "  name: imagerepository-for-openstack-populator-5-0\n"
        )
        new, changed = oc.add_tenant_component(
            tenant,
            "openstack-populator",
            "c",
            "5-0",
            "build/custom/Containerfile",
        )
        assert changed
        assert "dockerfileUrl: build/custom/Containerfile\n" in new
        rpms_in = oc.render_rpms_in(
            "packages:\n  - x\ncontext:\n  containerfile:\n"
            "    file: ../../build/openstack-populator/Containerfile-downstream\n",
            "openstack-populator",
            "c",
            ["tar"],
            "build/custom/Containerfile",
        )
        assert "file: ../../build/custom/Containerfile\n" in rpms_in
        # Default path unchanged without an override.
        assert "build/c/Containerfile-downstream" in oc.render_rpms_in(
            "    file: ../../build/openstack-populator/Containerfile-downstream\n",
            "openstack-populator",
            "c",
            [],
        )

    def test_rpa_without_reference_models_on_first_entry(self):
        rpa = (
            "mapping:\n"
            "  components:\n"
            "    - name: deep-inspection-5-0\n"
            "      repositories:\n"
            '        - url: "registry.redhat.io/mtv/mtv-deep-inspection-rhel10"\n'
            "    - name: go-nfc-5-0\n"
            "      repositories:\n"
            '        - url: "registry.redhat.io/mtv/mtv-go-nfc-rhel10"\n'
            "  defaults:\n"
            "    tags: []\n"
        )
        new = _idempotent(
            oc.add_rpa_mapping,
            rpa,
            "openstack-populator",
            "mtv-openstack-populator-rhel9",
            "foo",
            "mtv-foo-rhel10",
            "5-0",
        )
        comps = yaml.safe_load(new)["mapping"]["components"]
        assert [c["name"] for c in comps] == [
            "deep-inspection-5-0",
            "foo-5-0",
            "go-nfc-5-0",
        ]
        assert comps[1]["repositories"][0]["url"] == (
            "registry.redhat.io/mtv/mtv-foo-rhel10"
        )

    def test_fbc_rerun_adds_missing_requested_stream(self):
        q = "quay.io/redhat-user-workloads/rh-mtv-1-tenant"
        idms = (
            "    - mirrors:\n"
            "        - registry.stage.redhat.io/mtv/mtv-foo-rhel9\n"
            f"        - {q}/forklift-operator-5-0/foo-5-0\n"
            "      source: registry.redhat.io/mtv/mtv-foo-rhel9\n"
        )
        new, added = fbc_idms.add_component_blocks(
            idms,
            "mtv-ref-rhel9",
            "mtv-foo-rhel9",
            "foo",
            ["dev-preview", "2-12", "5-0"],
        )
        assert added == 2
        assert new == (
            "    - mirrors:\n"
            "        - registry.stage.redhat.io/mtv/mtv-foo-rhel9\n"
            f"        - {q}/forklift-operator-2-12/foo-2-12\n"
            f"        - {q}/forklift-operator-5-0/foo-5-0\n"
            f"        - {q}/forklift-operator-dev-preview/foo-dev-preview\n"
            "      source: registry.redhat.io/mtv/mtv-foo-rhel9\n"
        )
        assert fbc_idms.add_component_blocks(
            new, "mtv-ref-rhel9", "mtv-foo-rhel9", "foo", ["dev-preview"]
        ) == (new, 0)

    def test_pr_lookup_failure_skips_target(self):
        import asyncio

        from pipelines import onboard_component as pl

        gh = MagicMock()
        gh.open_pr_url.side_effect = RuntimeError("gh: 502")
        with (
            patch("pipelines.onboard_component.GHCLI", return_value=gh),
            patch("pipelines.onboard_component.Git") as m_git,
        ):
            out = asyncio.run(
                pl._guarded(
                    "fbc",
                    "o/r",
                    pl._github_change(
                        "fbc", "o/r", "main", "b", "t", MagicMock(), False
                    ),
                )
            )
        assert out[0].skipped and "502" in out[0].skip_reason
        m_git.assert_not_called()

    def test_git_clone_env_is_scoped_to_the_clone(self):
        import asyncio
        import os

        from wrappers.git import Git

        var = "ONBOARD_TEST_VAR"
        with patch("wrappers.git.git.Repo.clone_from") as clone:
            asyncio.run(Git("/tmp/x").clone("u", env={var: "1"}))
        assert clone.call_args.kwargs["env"] == {var: "1"}
        assert var not in os.environ
