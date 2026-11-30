"""Tests ensuring --delete-after-download keeps Live Photos in iCloud when --skip-live-photos is used."""

import inspect
import os
from types import SimpleNamespace
from typing import Any, List
from unittest import TestCase, mock

import pytest

from icloudpd.base import delete_after_download_warnings
from pyicloud_ipd.services.photos import PhotoAsset
from pyicloud_ipd.session import PyiCloudSession
from pyicloud_ipd.version_size import LivePhotoVersionSize
from tests.helpers import path_from_project_root, run_icloudpd_test


def _write_fake_file(*args: Any) -> bool:
    download_path: str = args[4]
    os.makedirs(os.path.dirname(download_path), exist_ok=True)
    with open(download_path, "wb") as f:
        f.write(b"x")
    return True


class DeleteAfterDownloadSkipLivePhotosTestCase(TestCase):
    """--skip-live-photos does not download the video, so --delete-after-download must keep Live Photos."""

    @pytest.fixture(autouse=True)
    def inject_fixtures(self) -> None:
        self.root_path = path_from_project_root(__file__)
        self.fixtures_path = os.path.join(self.root_path, "fixtures")

    def test_delete_after_download_keeps_live_photos_with_skip_live_photos(self) -> None:
        """Live Photos stay in iCloud while non-Live Photos are still deleted."""
        base_dir = os.path.join(self.fixtures_path, inspect.stack()[0][3])
        versions_property: property = PhotoAsset.__dict__["versions"]
        original_versions = versions_property.fget
        assert original_versions is not None

        def versions(self_: PhotoAsset) -> Any:
            """IMG_7408 without its video, so the run also has a photo that is not a Live Photo."""
            result = original_versions(self_)
            if self_.filename == "IMG_7408.JPG":
                return {
                    size: version
                    for size, version in result.items()
                    if not isinstance(size, LivePhotoVersionSize)
                }
            return result

        modify_calls: List[str] = []
        original_request = PyiCloudSession.request

        def request(self_: PyiCloudSession, method: str, url: str, **kwargs: Any) -> Any:
            if "/records/modify" in url:
                modify_calls.append(url)
            return original_request(self_, method, url, **kwargs)

        with (
            mock.patch.object(PhotoAsset, "versions", property(versions)),
            mock.patch("icloudpd.download.download_media", side_effect=_write_fake_file),
            mock.patch.object(PyiCloudSession, "request", request),
        ):
            _, result = run_icloudpd_test(
                self.assertEqual,
                self.root_path,
                base_dir,
                "listing_photos_keep_icloud_recent_days.yml",
                [],
                [
                    ("2018/07/31", "IMG_7409.JPG"),
                    ("2018/07/30", "IMG_7408.JPG"),
                    ("2018/07/30", "IMG_7407.JPG"),
                ],
                [
                    "--username",
                    "jdoe@gmail.com",
                    "--password",
                    "password1",
                    "--recent",
                    "3",
                    "--skip-videos",
                    "--skip-live-photos",
                    "--no-progress-bar",
                    "--threads-num",
                    "1",
                    "--delete-after-download",
                ],
            )

        self.assertIn(
            "--delete-after-download is used with --skip-live-photos: Live Photos are not "
            "deleted from iCloud, since their video is not downloaded",
            result.output,
        )
        for name in ["IMG_7409.JPG", "IMG_7407.JPG"]:
            self.assertNotIn(f"Deleted {name} in iCloud", result.output)
            self.assertIn(
                f"Not deleting {name} from iCloud: it is a Live Photo and --skip-live-photos "
                "did not download its video",
                result.output,
            )
        self.assertIn("Deleted IMG_7408.JPG in iCloud", result.output)
        self.assertEqual(len(modify_calls), 1)
        self.assertIn("All photos have been downloaded", result.output)
        self.assertEqual(result.exit_code, 0)

    def test_delete_after_download_dry_run_keeps_live_photos_with_skip_live_photos(self) -> None:
        base_dir = os.path.join(self.fixtures_path, inspect.stack()[0][3])

        with mock.patch("icloudpd.download.download_media", return_value=True):
            _, result = run_icloudpd_test(
                self.assertEqual,
                self.root_path,
                base_dir,
                "listing_photos.yml",
                [],
                [],
                [
                    "--username",
                    "jdoe@gmail.com",
                    "--password",
                    "password1",
                    "--recent",
                    "1",
                    "--skip-videos",
                    "--skip-live-photos",
                    "--no-progress-bar",
                    "--threads-num",
                    "1",
                    "--delete-after-download",
                    "--dry-run",
                ],
            )

        self.assertIn(
            "--delete-after-download is used with --skip-live-photos: Live Photos are not "
            "deleted from iCloud, since their video is not downloaded",
            result.output,
        )
        self.assertNotIn("[DRY RUN] Would delete IMG_7409.JPG in iCloud", result.output)
        self.assertIn(
            "Not deleting IMG_7409.JPG from iCloud: it is a Live Photo and --skip-live-photos "
            "did not download its video",
            result.output,
        )
        self.assertEqual(result.exit_code, 0)


class DeleteAfterDownloadWarningsTestCase(TestCase):
    def warnings(self, delete_after_download: bool, skip_live_photos: bool) -> List[str]:
        config = SimpleNamespace(
            delete_after_download=delete_after_download,
            skip_live_photos=skip_live_photos,
        )
        return delete_after_download_warnings(config)  # type: ignore[arg-type]

    def test_no_warning_without_delete_after_download(self) -> None:
        self.assertEqual([], self.warnings(False, True))

    def test_no_warning_without_skip_live_photos(self) -> None:
        self.assertEqual([], self.warnings(True, False))

    def test_warns_for_skip_live_photos(self) -> None:
        self.assertEqual(
            [
                "--delete-after-download is used with --skip-live-photos: Live Photos are not "
                "deleted from iCloud, since their video is not downloaded",
            ],
            self.warnings(True, True),
        )
