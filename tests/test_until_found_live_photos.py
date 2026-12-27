"""Tests ensuring --until-found accounts for Live Photo videos and deduplicated print mode."""

import datetime
import inspect
import logging
import os
import tempfile
from typing import Any
from unittest import TestCase, mock

import pytest

from icloudpd.base import download_builder, lp_filename_original
from icloudpd.counter import Counter
from pyicloud_ipd.asset_version import AssetVersion
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.item_type import AssetItemType
from pyicloud_ipd.raw_policy import RawTreatmentPolicy
from pyicloud_ipd.services.photos import PhotoAsset
from pyicloud_ipd.version_size import AssetVersionSize, LivePhotoVersionSize, VersionSize
from tests.helpers import path_from_project_root, run_icloudpd_test


def _make_live_photo(photo_id: str = "lp-1") -> mock.MagicMock:
    photo = mock.MagicMock(spec=PhotoAsset)
    photo.id = photo_id
    photo.created = datetime.datetime(2024, 1, 15, 12, 0, 0, tzinfo=datetime.UTC)
    photo.item_type = AssetItemType.IMAGE
    photo.is_screenshot = False
    versions: dict[VersionSize, AssetVersion] = {
        AssetVersionSize.ORIGINAL: AssetVersion(1, "https://example.com/orig", "public.jpeg", "a"),
        LivePhotoVersionSize.ORIGINAL: AssetVersion(
            2, "https://example.com/lp", "com.apple.quicktime-movie", "b"
        ),
    }
    photo.versions_with_raw_policy.return_value = versions
    return photo


def _write_fake_file(*args: Any) -> bool:
    download_path: str = args[4]
    os.makedirs(os.path.dirname(download_path), exist_ok=True)
    with open(download_path, "wb") as f:
        f.write(b"xx" if download_path.endswith(".MOV") else b"x")
    return True


class UntilFoundLivePhotoUnitTestCase(TestCase):
    """Unit tests for --until-found counter behavior on Live Photos."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp()
        self.logger = logging.getLogger("icloudpd-test-until-found-live-photos")
        self.date_dir = os.path.join(self.directory, "2024", "01", "15")
        os.makedirs(self.date_dir, exist_ok=True)

    def _run_builder(
        self,
        counter: Counter,
        *,
        only_print_filenames: bool = False,
        skip_live_photos: bool = False,
    ) -> Any:
        photo = _make_live_photo()
        with mock.patch("icloudpd.download.download_media", side_effect=_write_fake_file):
            return download_builder(
                logger=self.logger,
                folder_structure="{:%Y/%m/%d}",
                directory=self.directory,
                primary_sizes=[AssetVersionSize.ORIGINAL],
                force_size=False,
                only_print_filenames=only_print_filenames,
                set_exif_datetime=False,
                skip_live_photos=skip_live_photos,
                live_photo_size=LivePhotoVersionSize.ORIGINAL,
                dry_run=False,
                file_match_policy=FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX,
                xmp_sidecar=False,
                lp_filename_generator=lp_filename_original,
                filename_builder=lambda _p: "IMG_0001.JPG",
                raw_policy=RawTreatmentPolicy.AS_IS,
                icloud=mock.MagicMock(),
                counter=counter,
                photo=photo,
            )

    def test_missing_live_photo_video_resets_counter_even_when_still_exists(self) -> None:
        """Downloading a missing Live Photo .MOV must reset --until-found, not increment it."""
        with open(os.path.join(self.date_dir, "IMG_0001.JPG"), "wb") as f:
            f.write(b"x")

        counter = Counter(0)
        counter.increment()  # simulate 1 earlier existing photo
        self._run_builder(counter)

        self.assertEqual(counter.value(), 0)
        self.assertTrue(os.path.isfile(os.path.join(self.date_dir, "IMG_0001.MOV")))

    def test_existing_still_and_existing_live_photo_video_increments_once(self) -> None:
        """A Live Photo with both still and video on disk counts once toward --until-found."""
        with open(os.path.join(self.date_dir, "IMG_0001.JPG"), "wb") as f:
            f.write(b"x")
        with open(os.path.join(self.date_dir, "IMG_0001.MOV"), "wb") as f:
            f.write(b"xx")

        counter = Counter(0)
        self._run_builder(counter)

        self.assertEqual(counter.value(), 1)

    def test_only_print_filenames_missing_live_photo_video_resets_counter(self) -> None:
        """In --only-print-filenames mode, a missing Live Photo .MOV also resets --until-found."""
        with open(os.path.join(self.date_dir, "IMG_0001.JPG"), "wb") as f:
            f.write(b"x")

        counter = Counter(0)
        counter.increment()
        with mock.patch("builtins.print") as print_mock:
            self._run_builder(counter, only_print_filenames=True)

        self.assertEqual(counter.value(), 0)
        print_mock.assert_called_once_with(os.path.join(self.date_dir, "IMG_0001.MOV"))

    def test_only_print_filenames_skips_existing_deduplicated_live_photo_video(self) -> None:
        """If the deduplicated Live Photo .MOV already exists on disk, do not print it."""
        with open(os.path.join(self.date_dir, "IMG_0001.JPG"), "wb") as f:
            f.write(b"x")
        # Different size triggers dedup to IMG_0001-2.MOV
        with open(os.path.join(self.date_dir, "IMG_0001.MOV"), "wb") as f:
            f.write(b"wrong-size")
        with open(os.path.join(self.date_dir, "IMG_0001-2.MOV"), "wb") as f:
            f.write(b"xx")

        counter = Counter(0)
        with mock.patch("builtins.print") as print_mock:
            self._run_builder(counter, only_print_filenames=True)

        print_mock.assert_not_called()
        self.assertEqual(counter.value(), 1)

    def test_skip_live_photos_still_counts_existing_still_once(self) -> None:
        """With --skip-live-photos, an existing still counts as existing."""
        with open(os.path.join(self.date_dir, "IMG_0001.JPG"), "wb") as f:
            f.write(b"x")

        counter = Counter(0)
        self._run_builder(counter, skip_live_photos=True)

        self.assertEqual(counter.value(), 1)


class UntilFoundLivePhotoCliTestCase(TestCase):
    """End-to-end CLI test showing --until-found does not exit early while Live Photo .MOVs are missing."""

    @pytest.fixture(autouse=True)
    def inject_fixtures(self) -> None:
        self.root_path = path_from_project_root(__file__)
        self.fixtures_path = os.path.join(self.root_path, "fixtures")

    def test_until_found_downloads_all_missing_live_photo_videos_when_stills_exist(self) -> None:
        """With 3 stills on disk and their Live Photo .MOVs missing, --until-found 2 must download all 3 .MOVs."""
        base_dir = os.path.join(self.fixtures_path, inspect.stack()[0][3])
        # First 3 assets in listing_photos.yml are Live Photos: IMG_7409, IMG_7408, IMG_7407.
        # Put only their stills on disk so every Live Photo .MOV is missing.
        files_to_create = [
            ("2018/07/31", "IMG_7409.JPG", 1884695),
            ("2018/07/30", "IMG_7408.JPG", 1151066),
            ("2018/07/30", "IMG_7407.JPG", 656257),
        ]

        with (
            mock.patch("icloudpd.download.download_media", side_effect=_write_fake_file),
            mock.patch("icloudpd.download.os.utime"),
        ):
            data_dir, result = run_icloudpd_test(
                self.assertEqual,
                self.root_path,
                base_dir,
                "listing_photos.yml",
                files_to_create,
                [
                    ("2018/07/31", "IMG_7409.MOV"),
                    ("2018/07/30", "IMG_7408.MOV"),
                    ("2018/07/30", "IMG_7407.MOV"),
                ],
                [
                    "--username",
                    "jdoe@gmail.com",
                    "--password",
                    "password1",
                    "--until-found",
                    "2",
                    "--recent",
                    "3",
                    "--no-progress-bar",
                    "--threads-num",
                    "1",
                ],
            )

        self.assertEqual(result.exit_code, 0)
        self.assertNotIn("Found 2 consecutive previously downloaded photos. Exiting", result.output)
        for rel in (
            "2018/07/31/IMG_7409.MOV",
            "2018/07/30/IMG_7408.MOV",
            "2018/07/30/IMG_7407.MOV",
        ):
            self.assertTrue(os.path.isfile(os.path.join(data_dir, os.path.normpath(rel))))
