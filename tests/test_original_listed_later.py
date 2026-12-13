"""An original that iCloud lists only in a later run must still be downloaded

With `--size original` and `adjusted` or `alternative`, iCloud may list an asset without its
original at first. The other version must not be saved under the name the original will get: with
`--file-match-policy name-id7` sizes aren't compared, so the original would count as downloaded and
`--delete-after-download` or `--keep-icloud-recent-days` could delete the asset from iCloud.
"""

import datetime
import logging
from pathlib import Path
from typing import Any, Dict
from unittest import mock

import pytest

from icloudpd.base import DownloadResult, download_builder, lp_filename_concatinator
from pyicloud_ipd.asset_version import AssetVersion
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.item_type import AssetItemType
from pyicloud_ipd.raw_policy import RawTreatmentPolicy
from pyicloud_ipd.services.photos import PhotoAsset, apply_file_match_policy
from pyicloud_ipd.version_size import AssetVersionSize, LivePhotoVersionSize

JPEG, HEIC, RAW = "public.jpeg", "public.heic", "com.adobe.raw-image"
EXTENSIONS = {JPEG: "JPG", HEIC: "HEIC", RAW: "DNG"}
ORIGINAL, ADJUSTED, ALTERNATIVE = (
    AssetVersionSize.ORIGINAL,
    AssetVersionSize.ADJUSTED,
    AssetVersionSize.ALTERNATIVE,
)


def write_media(*args: Any) -> bool:
    """Stands in for download_media: writes a file of the version's size"""
    Path(args[4]).write_bytes(b"x" * args[5].size)
    return True


def run(
    directory: Path,
    name: str,
    policy: FileMatchPolicy,
    sizes: list[AssetVersionSize],
    versions: Dict[AssetVersionSize, tuple[int, str]],
) -> DownloadResult:
    photo = mock.MagicMock(spec=PhotoAsset)
    photo.id = "AZS4c@"
    photo.created = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    photo.item_type = AssetItemType.IMAGE
    photo.is_screenshot = False
    photo._asset_record = {"fields": {}}
    photo.versions_with_raw_policy.return_value = {
        size: AssetVersion(length, "", file_type, "")
        for size, (length, file_type) in versions.items()
    }
    with mock.patch("icloudpd.base.download.download_media", side_effect=write_media):
        return download_builder(
            logging.getLogger("test"),
            "none",
            str(directory),
            sizes,
            False,
            False,
            False,
            False,
            LivePhotoVersionSize.ORIGINAL,
            False,
            policy,
            False,
            lp_filename_concatinator,
            lambda item: apply_file_match_policy(policy, item.id)(name),
            RawTreatmentPolicy.AS_IS,
            mock.MagicMock(),
            mock.MagicMock(),
            photo,
        )


def saved(directory: Path) -> Dict[str, int]:
    return {path.name: path.stat().st_size for path in directory.iterdir()}


@pytest.mark.parametrize("policy", list(FileMatchPolicy))
@pytest.mark.parametrize("other", [ADJUSTED, ALTERNATIVE])
@pytest.mark.parametrize("original_type", [JPEG, HEIC, RAW])
@pytest.mark.parametrize("name", ["IMG_1.JPG", "IMG_1.jpeg", "IMG_1.HEIC", "IMG_1.DNG", "IMG_1"])
def test_original_listed_later_is_saved(
    tmp_path: Path,
    name: str,
    original_type: str,
    other: AssetVersionSize,
    policy: FileMatchPolicy,
) -> None:
    """The name in iCloud doesn't have to match the type of the original"""
    sizes = [ORIGINAL, other]
    first = run(tmp_path, name, policy, sizes, {other: (200, JPEG)})
    assert not first.present  # the requested original is missing, so nothing may be deleted
    assert len(saved(tmp_path)) == 1

    both = {ORIGINAL: (100, original_type), other: (200, JPEG)}
    assert run(tmp_path, name, policy, sizes, both).present
    files = saved(tmp_path)
    assert 100 in files.values() and 200 in files.values()
    original = next(name for name, size in files.items() if size == 100)
    assert original.endswith(EXTENSIONS[original_type]) and f"-{other.value}" not in original

    # and the next run finds both
    assert not run(tmp_path, name, policy, sizes, both).downloaded


@pytest.mark.parametrize("other", [ADJUSTED, ALTERNATIVE])
def test_only_the_other_version_requested_keeps_its_plain_name(
    tmp_path: Path, other: AssetVersionSize
) -> None:
    policy = FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX
    run(tmp_path, "IMG_1.JPG", policy, [other], {other: (200, JPEG)})
    assert list(saved(tmp_path)) == ["IMG_1.JPG"]


def test_three_sizes_without_the_original(tmp_path: Path) -> None:
    policy = FileMatchPolicy.NAME_ID7
    sizes = [ORIGINAL, ADJUSTED, ALTERNATIVE]
    others = {ADJUSTED: (200, JPEG), ALTERNATIVE: (300, JPEG)}
    run(tmp_path, "IMG_1.JPG", policy, sizes, others)
    run(tmp_path, "IMG_1.JPG", policy, sizes, {ORIGINAL: (100, JPEG), **others})
    assert sorted(saved(tmp_path).values()) == [100, 200, 300]
