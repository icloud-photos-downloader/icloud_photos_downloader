"""Tests ensuring --delete-after-download never deletes incomplete downloads from iCloud."""

import datetime
import inspect
import logging
import os
import shutil
import tempfile
from typing import Any, List, Sequence, Tuple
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


def _make_photo(versions: dict[VersionSize, AssetVersion]) -> mock.MagicMock:
    photo = mock.MagicMock(spec=PhotoAsset)
    photo.id = "asset-1"
    photo.created = datetime.datetime(2024, 1, 15, 12, 0, 0, tzinfo=datetime.UTC)
    photo.item_type = AssetItemType.IMAGE
    photo.is_screenshot = False
    photo.versions_with_raw_policy.return_value = versions
    return photo


def _write_fake_file(*args: Any) -> bool:
    download_path: str = args[4]
    os.makedirs(os.path.dirname(download_path), exist_ok=True)
    with open(download_path, "wb") as f:
        f.write(b"x")
    return True


class DeleteAfterDownloadResultTestCase(TestCase):
    """Unit tests for DownloadResult.downloaded when only part of an asset is kept locally."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.logger = logging.getLogger("icloudpd-test-delete-after-download")

    def _run_builder(
        self,
        versions: dict[VersionSize, AssetVersion],
        primary_sizes: Sequence[AssetVersionSize],
        *,
        force_size: bool = False,
        skip_live_photos: bool = True,
        live_photo_size: LivePhotoVersionSize = LivePhotoVersionSize.ORIGINAL,
        download_side_effect: Any = _write_fake_file,
    ) -> Any:
        photo = _make_photo(versions)
        with mock.patch("icloudpd.download.download_media", side_effect=download_side_effect):
            return download_builder(
                logger=self.logger,
                folder_structure="{:%Y/%m/%d}",
                directory=self.directory,
                primary_sizes=primary_sizes,
                force_size=force_size,
                only_print_filenames=False,
                set_exif_datetime=False,
                skip_live_photos=skip_live_photos,
                live_photo_size=live_photo_size,
                dry_run=False,
                file_match_policy=FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX,
                xmp_sidecar=False,
                lp_filename_generator=lp_filename_original,
                filename_builder=lambda _p: "IMG_0001.JPG",
                raw_policy=RawTreatmentPolicy.AS_IS,
                icloud=mock.MagicMock(),
                counter=Counter(10),
                photo=photo,
            )

    def test_first_size_fails_second_size_succeeds_is_not_marked_downloaded(self) -> None:
        """If one requested size fails and a later size succeeds, the asset is incomplete."""
        versions: dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(
                1, "https://example.com/orig", "public.jpeg", "a"
            ),
            AssetVersionSize.ADJUSTED: AssetVersion(
                1, "https://example.com/adj", "public.jpeg", "b"
            ),
        }

        def fail_first_succeed_second(*args: Any) -> bool:
            size: VersionSize = args[6]
            if size == AssetVersionSize.ORIGINAL:
                return False
            return _write_fake_file(*args)

        result = self._run_builder(
            versions,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ADJUSTED],
            download_side_effect=fail_first_succeed_second,
        )
        self.assertFalse(result.present)
        self.assertFalse(result.downloaded)

    def test_first_size_succeeds_second_size_fails_is_not_marked_downloaded(self) -> None:
        versions: dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(
                1, "https://example.com/orig", "public.jpeg", "a"
            ),
            AssetVersionSize.ADJUSTED: AssetVersion(
                1, "https://example.com/adj", "public.jpeg", "b"
            ),
        }

        def succeed_first_fail_second(*args: Any) -> bool:
            size: VersionSize = args[6]
            if size == AssetVersionSize.ADJUSTED:
                return False
            return _write_fake_file(*args)

        result = self._run_builder(
            versions,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ADJUSTED],
            download_side_effect=succeed_first_fail_second,
        )
        self.assertFalse(result.present)
        self.assertFalse(result.downloaded)

    def test_missing_forced_size_after_earlier_download_is_not_marked_downloaded(self) -> None:
        """If --size original --size medium --force-size skips missing medium, do not delete."""
        versions: dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(
                1, "https://example.com/orig", "public.jpeg", "a"
            ),
        }
        result = self._run_builder(
            versions,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.MEDIUM],
            force_size=True,
        )
        self.assertFalse(result.present)
        self.assertFalse(result.downloaded)

    def test_live_photo_missing_requested_video_size_is_not_marked_downloaded(self) -> None:
        """If the still downloads but the requested Live Photo video size does not exist, keep it."""
        versions: dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(
                1, "https://example.com/orig", "public.jpeg", "a"
            ),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                2, "https://example.com/lp", "com.apple.quicktime-movie", "b"
            ),
        }
        result = self._run_builder(
            versions,
            [AssetVersionSize.ORIGINAL],
            skip_live_photos=False,
            live_photo_size=LivePhotoVersionSize.MEDIUM,
        )
        self.assertFalse(result.present)
        self.assertFalse(result.downloaded)

    def test_all_requested_sizes_succeed_is_marked_downloaded(self) -> None:
        versions: dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(
                1, "https://example.com/orig", "public.jpeg", "a"
            ),
            AssetVersionSize.ADJUSTED: AssetVersion(
                1, "https://example.com/adj", "public.jpeg", "b"
            ),
        }
        result = self._run_builder(
            versions,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ADJUSTED],
        )
        self.assertTrue(result.present)
        self.assertTrue(result.downloaded)

    def test_first_size_exists_second_size_downloads_is_marked_downloaded(self) -> None:
        existing_dir = os.path.join(self.directory, "2024", "01", "15")
        os.makedirs(existing_dir, exist_ok=True)
        with open(os.path.join(existing_dir, "IMG_0001.JPG"), "wb") as f:
            f.write(b"x")

        versions: dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(
                1, "https://example.com/orig", "public.jpeg", "a"
            ),
            AssetVersionSize.ADJUSTED: AssetVersion(
                1, "https://example.com/adj", "public.jpeg", "b"
            ),
        }
        result = self._run_builder(
            versions,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ADJUSTED],
        )
        self.assertTrue(result.present)
        self.assertTrue(result.downloaded)

    def test_still_exists_live_photo_video_downloads_is_marked_downloaded(self) -> None:
        """When the still was already on disk and only the Live Photo video downloads now, all files are present."""
        existing_dir = os.path.join(self.directory, "2024", "01", "15")
        os.makedirs(existing_dir, exist_ok=True)
        with open(os.path.join(existing_dir, "IMG_0001.JPG"), "wb") as f:
            f.write(b"x")

        versions: dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(
                1, "https://example.com/orig", "public.jpeg", "a"
            ),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                2, "https://example.com/lp", "com.apple.quicktime-movie", "b"
            ),
        }
        result = self._run_builder(
            versions,
            [AssetVersionSize.ORIGINAL],
            skip_live_photos=False,
        )
        self.assertTrue(result.present)
        self.assertTrue(result.downloaded)

    def test_live_photo_video_download_fails_is_not_marked_downloaded(self) -> None:
        versions: dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(
                1, "https://example.com/orig", "public.jpeg", "a"
            ),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                2, "https://example.com/lp", "com.apple.quicktime-movie", "b"
            ),
        }

        def fail_video(*args: Any) -> bool:
            size: VersionSize = args[6]
            if isinstance(size, LivePhotoVersionSize):
                return False
            return _write_fake_file(*args)

        result = self._run_builder(
            versions,
            [AssetVersionSize.ORIGINAL],
            skip_live_photos=False,
            download_side_effect=fail_video,
        )
        self.assertFalse(result.present)
        self.assertFalse(result.downloaded)


class DeleteAfterDownloadCliSafetyTestCase(TestCase):
    """End-to-end CLI tests for --delete-after-download safety."""

    @pytest.fixture(autouse=True)
    def inject_fixtures(self) -> None:
        self.root_path = path_from_project_root(__file__)
        self.fixtures_path = os.path.join(self.root_path, "fixtures")

    def _run_delete_after_download(
        self,
        base_dir: str,
        extra_args: List[str],
        files_to_download: List[Tuple[str, str]],
        files_to_create: List[Tuple[str, str, int]] | None = None,
    ) -> Any:
        return run_icloudpd_test(
            self.assertEqual,
            self.root_path,
            base_dir,
            "listing_photos.yml",
            files_to_create or [],
            files_to_download,
            [
                "--username",
                "jdoe@gmail.com",
                "--password",
                "password1",
                "--recent",
                "1",
                "--no-progress-bar",
                "--threads-num",
                "1",
                "--delete-after-download",
                *extra_args,
            ],
        )

    def test_cli_keeps_photo_when_first_size_fails_and_second_succeeds(self) -> None:
        base_dir = os.path.join(self.fixtures_path, inspect.stack()[0][3])

        def fail_original(*args: Any) -> bool:
            size: VersionSize = args[6]
            if size == AssetVersionSize.ORIGINAL:
                return False
            return _write_fake_file(*args)

        with (
            mock.patch.object(PhotoAsset, "versions", new_callable=mock.PropertyMock) as versions,
            mock.patch("icloudpd.download.download_media", side_effect=fail_original),
            mock.patch("icloudpd.base.delete_photo") as delete_photo,
        ):
            versions.return_value = {
                AssetVersionSize.ORIGINAL: AssetVersion(
                    1, "https://example.com/orig", "public.jpeg", "a"
                ),
                AssetVersionSize.ADJUSTED: AssetVersion(
                    1, "https://example.com/adj", "public.jpeg", "b"
                ),
            }
            _, result = self._run_delete_after_download(
                base_dir,
                ["--size", "original", "--size", "adjusted", "--skip-live-photos"],
                [("2018/07/31", "IMG_7409-adjusted.JPG")],
            )

        delete_photo.assert_not_called()
        self.assertIn(
            "Not deleting IMG_7409.JPG from iCloud: it is not present locally", result.output
        )
        self.assertEqual(result.exit_code, 0)

    def test_cli_keeps_photo_when_forced_size_is_missing(self) -> None:
        base_dir = os.path.join(self.fixtures_path, inspect.stack()[0][3])

        with (
            mock.patch.object(PhotoAsset, "versions", new_callable=mock.PropertyMock) as versions,
            mock.patch("icloudpd.download.download_media", side_effect=_write_fake_file),
            mock.patch("icloudpd.base.delete_photo") as delete_photo,
        ):
            versions.return_value = {
                AssetVersionSize.ORIGINAL: AssetVersion(
                    1, "https://example.com/orig", "public.jpeg", "a"
                ),
            }
            _, result = self._run_delete_after_download(
                base_dir,
                ["--size", "original", "--size", "medium", "--force-size", "--skip-live-photos"],
                [("2018/07/31", "IMG_7409.JPG")],
            )

        delete_photo.assert_not_called()
        self.assertIn("medium size does not exist for IMG_7409.JPG. Skipping...", result.output)
        self.assertIn(
            "Not deleting IMG_7409.JPG from iCloud: it is not present locally", result.output
        )
        self.assertEqual(result.exit_code, 0)

    def test_cli_keeps_live_photo_without_requested_video_size(self) -> None:
        base_dir = os.path.join(self.fixtures_path, inspect.stack()[0][3])

        with (
            mock.patch.object(PhotoAsset, "versions", new_callable=mock.PropertyMock) as versions,
            mock.patch("icloudpd.download.download_media", side_effect=_write_fake_file),
            mock.patch("icloudpd.base.delete_photo") as delete_photo,
        ):
            versions.return_value = {
                AssetVersionSize.ORIGINAL: AssetVersion(
                    1, "https://example.com/orig", "public.jpeg", "a"
                ),
                LivePhotoVersionSize.ORIGINAL: AssetVersion(
                    2, "https://example.com/lp", "com.apple.quicktime-movie", "b"
                ),
            }
            _, result = self._run_delete_after_download(
                base_dir,
                ["--live-photo-size", "medium"],
                [("2018/07/31", "IMG_7409.JPG")],
            )

        delete_photo.assert_not_called()
        self.assertIn(
            "Not deleting IMG_7409.JPG from iCloud: it is not present locally", result.output
        )
        self.assertEqual(result.exit_code, 0)

    def test_cli_deletes_live_photo_when_still_existed_and_video_downloads(self) -> None:
        base_dir = os.path.join(self.fixtures_path, inspect.stack()[0][3])

        with (
            mock.patch.object(PhotoAsset, "versions", new_callable=mock.PropertyMock) as versions,
            mock.patch("icloudpd.download.download_media", side_effect=_write_fake_file),
            mock.patch("icloudpd.base.delete_photo", return_value=True) as delete_photo,
        ):
            versions.return_value = {
                AssetVersionSize.ORIGINAL: AssetVersion(
                    1, "https://example.com/orig", "public.jpeg", "a"
                ),
                LivePhotoVersionSize.ORIGINAL: AssetVersion(
                    2, "https://example.com/lp", "com.apple.quicktime-movie", "b"
                ),
            }
            _, result = self._run_delete_after_download(
                base_dir,
                [],
                [("2018/07/31", "IMG_7409.MOV")],
                files_to_create=[("2018/07/31", "IMG_7409.JPG", 1)],
            )

        delete_photo.assert_called_once()
        self.assertEqual(result.exit_code, 0)
