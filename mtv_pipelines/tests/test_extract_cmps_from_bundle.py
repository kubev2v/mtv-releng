"""extract_cmps_from_bundle: one missing or empty image must not abort it."""

import io
import json
import os
import tarfile
from unittest.mock import MagicMock, patch

import yaml

from tasks import extract_cmps_from_bundle as ecb
from wrappers.skopeo import ImageNotFoundError

GOOD = "registry.redhat.io/mtv/mtv-api-rhel9@sha256:" + "a" * 64
ZERO = "registry.redhat.io/mtv/mtv-nutanix-rhel9@sha256:" + "0" * 64


def _fake_copy(images):
    """Skopeo().copy stand-in that writes a manifest + CSV layer."""

    def copy(url, dest):
        csv = yaml.safe_dump({"spec": {"relatedImages": images}}).encode()
        layer = os.path.join(dest, "layer1")
        with tarfile.open(layer, "w") as tar:
            info = tarfile.TarInfo(ecb.CSV_PATH)
            info.size = len(csv)
            tar.addfile(info, io.BytesIO(csv))
        with open(os.path.join(dest, ecb.MANIFESTS_FILE), "w") as f:
            json.dump({"layers": [{"digest": "sha256:layer1"}]}, f)

    return copy


class FakeComponent:
    def __init__(self, url):
        self.url = url
        self.name = url.split("/")[-1].split("@")[0]
        self.version = "5.0.1"
        self.commit = "c"

    def inspect(self):
        if url_is_zero(self.url):
            raise ImageNotFoundError("manifest unknown")

    def parse_inspection(self):
        pass


def url_is_zero(url):
    return url.endswith("0" * 64)


def test_missing_and_empty_images_are_skipped_and_reported():
    images = [
        {"name": "api", "image": GOOD},
        {"name": "nutanix_nfs_populator", "image": ZERO},
        {"name": "empty_one", "image": ""},
    ]
    skopeo = MagicMock()
    skopeo.copy.side_effect = _fake_copy(images)
    bundle = MagicMock(url="b", version="5.0.1")
    missing = []
    with (
        patch.object(ecb, "Skopeo", return_value=skopeo),
        patch.object(ecb, "Component", FakeComponent),
        patch.object(ecb.utils, "replace_for_quay", side_effect=lambda u, v: u),
    ):
        cmps = ecb.extract_cmps_from_bundle(bundle, missing)
    assert [c.url for c in cmps] == [GOOD]
    assert missing == [
        f"nutanix_nfs_populator: {ZERO}",
        "empty_one: empty image reference",
    ]
