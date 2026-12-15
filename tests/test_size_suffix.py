"""The size suffix that keeps two photos with the same name apart

`--file-match-policy name-size-dedup-with-suffix` saves the second photo as NAME-<size>.EXT. The
video of a Live Photo whose name has no extension in iCloud has no extension either, and without a
dot to put the suffix at, the second video was skipped as already downloaded, or saved in another
folder when a folder name had a dot.
"""

import datetime
import logging
import os
from pathlib import Path
from typing import Any, Dict
from unittest import mock

import pytest

from icloudpd.base import (
    DownloadResult,
    add_size_suffix,
    download_builder,
    lp_filename_concatinator,
)
from pyicloud_ipd.asset_version import AssetVersion
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.item_type import AssetItemType
from pyicloud_ipd.raw_policy import RawTreatmentPolicy
from pyicloud_ipd.services.photos import PhotoAsset
from pyicloud_ipd.version_size import AssetVersionSize, LivePhotoVersionSize


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("IMG_1.HEIC", "IMG_1-123.HEIC"),
        ("IMG_1.v2.HEIC", "IMG_1.v2-123.HEIC"),
        ("IMG_1.", "IMG_1-123."),
        # a name of only non-ASCII characters loses them by default (照片.HEIC)
        (".HEIC", "-123.HEIC"),
        ("IMG_1", "IMG_1-123"),
    ],
)
@pytest.mark.parametrize("folder", ["photos", "my.photos", os.path.join("2026.01", "photos")])
def test_suffix_goes_into_the_file_name(folder: str, name: str, expected: str) -> None:
    path = os.path.join(os.sep, "data", folder, name)
    assert add_size_suffix(path, 123) == os.path.join(os.sep, "data", folder, expected)
    if "." in name:
        # names that already got a suffix keep exactly the same one, so nothing is downloaded again
        assert add_size_suffix(path, 123) == "-123.".join(path.rsplit(".", 1))


def test_suffix_without_a_folder() -> None:
    assert add_size_suffix("IMG_1", 123) == "IMG_1-123"


def live_photo(name: str, still_size: int, video_size: int) -> mock.MagicMock:
    photo = mock.MagicMock(spec=PhotoAsset)
    photo.created = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    photo.filename = name
    photo.item_type = AssetItemType.IMAGE
    photo.is_screenshot = False
    photo._asset_record = {"fields": {}}
    photo.versions_with_raw_policy.return_value = {
        AssetVersionSize.ORIGINAL: AssetVersion(still_size, "", "public.heic", ""),
        LivePhotoVersionSize.ORIGINAL: AssetVersion(
            video_size, "", "com.apple.quicktime-movie", ""
        ),
    }
    return photo


def write_media(*args: Any) -> bool:
    """Stands in for download_media: writes a file of the version's size"""
    target, version = args[4], args[5]
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    Path(target).write_bytes(b"x" * version.size)
    return True


def run(directory: Path, photo: mock.MagicMock, **options: Any) -> DownloadResult:
    with mock.patch("icloudpd.base.download.download_media", side_effect=write_media):
        return download_builder(
            logging.getLogger("test"),
            "none",
            str(directory),
            [AssetVersionSize.ORIGINAL],
            False,
            options.pop("only_print_filenames", False),
            False,
            False,
            LivePhotoVersionSize.ORIGINAL,
            False,
            FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX,
            False,
            lp_filename_concatinator,
            lambda item: item.filename,
            RawTreatmentPolicy.AS_IS,
            mock.MagicMock(),
            mock.MagicMock(),
            photo,
            **options,
        )


def files(root: Path) -> Dict[str, int]:
    return {
        path.relative_to(root).as_posix(): path.stat().st_size
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize("folder", ["photos", "my.photos"])
def test_second_live_photo_without_extension_is_saved(tmp_path: Path, folder: str) -> None:
    directory = tmp_path / folder
    first, second = live_photo("IMG_1", 100, 1000), live_photo("IMG_1", 200, 2000)
    run(directory, first)
    result = run(directory, second)

    expected = {
        f"{folder}/IMG_1.HEIC": 100,
        f"{folder}/IMG_1": 1000,
        f"{folder}/IMG_1-200.HEIC": 200,
        f"{folder}/IMG_1-2000": 2000,
    }
    assert files(tmp_path) == expected
    assert result.present and result.downloaded
    assert str(directory / "IMG_1-2000") in result.expected_paths

    # the next run finds both and downloads nothing
    for photo in (first, second):
        again = run(directory, photo)
        assert again.present and not again.downloaded
    assert files(tmp_path) == expected


def test_names_with_an_extension_stay_the_same(tmp_path: Path) -> None:
    for photo in (live_photo("IMG_1.HEIC", 100, 1000), live_photo("IMG_1.HEIC", 200, 2000)):
        run(tmp_path, photo)
    assert files(tmp_path) == {
        "IMG_1.HEIC": 100,
        "IMG_1_HEVC.MOV": 1000,
        "IMG_1-200.HEIC": 200,
        "IMG_1_HEVC-2000.MOV": 2000,
    }


def test_inspect_and_print_use_the_same_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    second = live_photo("IMG_1", 200, 2000)
    # --prune-orphans-adopt-existing needs the suffixed name also when the first photo isn't there
    assert str(tmp_path / "IMG_1-2000") in run(tmp_path, second, inspect_only=True).expected_paths

    run(tmp_path, live_photo("IMG_1", 100, 1000))
    inspected = run(tmp_path, second, inspect_only=True)
    assert str(tmp_path / "IMG_1-2000") in inspected.expected_paths

    capsys.readouterr()
    run(tmp_path, second, only_print_filenames=True)
    assert str(tmp_path / "IMG_1-2000") in capsys.readouterr().out.splitlines()


def photo_with_sizes(name: str, original_size: int, adjusted_size: int) -> mock.MagicMock:
    """A photo whose original and adjusted versions have the given sizes"""
    photo = live_photo(name, original_size, 0)
    photo.versions_with_raw_policy.return_value = {
        AssetVersionSize.ORIGINAL: AssetVersion(original_size, "", "public.heic", ""),
        AssetVersionSize.ADJUSTED: AssetVersion(adjusted_size, "", "public.jpeg", ""),
    }
    return photo


def run_two_sizes(directory: Path, photo: mock.MagicMock) -> DownloadResult:
    with mock.patch("icloudpd.base.download.download_media", side_effect=write_media):
        return download_builder(
            logging.getLogger("test"),
            "none",
            str(directory),
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ADJUSTED],
            False,
            False,
            False,
            False,
            LivePhotoVersionSize.ORIGINAL,
            False,
            FileMatchPolicy.NAME_ID7,
            False,
            lp_filename_concatinator,
            lambda item: item.filename,
            RawTreatmentPolicy.AS_IS,
            mock.MagicMock(),
            mock.MagicMock(),
            photo,
        )


def test_name_id7_second_edit_with_two_sizes_keeps_both_files(tmp_path: Path) -> None:
    """#1552: with --size original --size adjusted, a second edit adds its files beside the first

    The listing fixture has no separate adjusted version, so this covers the two-size case
    directly: both versions of the newer edit are saved with their size, and the two local
    files of the first download stay.
    """
    directory = tmp_path / "photos"
    first = photo_with_sizes("IMG_1", 100, 300)
    run_two_sizes(directory, first)
    assert files(tmp_path) == {"photos/IMG_1.HEIC": 100, "photos/IMG_1.JPG": 300}

    # a second edit: the same name, both sizes changed
    second = photo_with_sizes("IMG_1", 200, 500)
    result = run_two_sizes(directory, second)
    assert files(tmp_path) == {
        "photos/IMG_1.HEIC": 100,
        "photos/IMG_1-200.HEIC": 200,
        "photos/IMG_1.JPG": 300,
        "photos/IMG_1-500.JPG": 500,
    }
    assert result.present and result.downloaded
    # --auto-delete tracks both copies, so the earlier files are removed too when unchanged
    for name in ("IMG_1.HEIC", "IMG_1.JPG", "IMG_1-200.HEIC", "IMG_1-500.JPG"):
        assert str(directory / name) in result.expected_paths

    # and the third run downloads nothing
    again = run_two_sizes(directory, second)
    assert again.present and not again.downloaded
