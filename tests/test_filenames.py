import datetime
import logging
import os
from typing import Any, Callable, Dict
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from icloudpd.base import _asset_names, download_builder
from icloudpd.base import lp_filename_concatinator as mock_lp_filename_generator
from icloudpd.filename_policies import build_filename_with_policies
from icloudpd.paths import clean_windows_filename, remove_unicode_chars
from pyicloud_ipd.asset_version import (
    AssetVersion,
    add_suffix_to_filename,
    calculate_version_filename,
)
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.item_type import AssetItemType
from pyicloud_ipd.raw_policy import RawTreatmentPolicy
from pyicloud_ipd.services.photos import PhotoAsset, apply_raw_policy
from pyicloud_ipd.utils import disambiguate_filenames, size_to_suffix
from pyicloud_ipd.version_size import AssetVersionSize, LivePhotoVersionSize, VersionSize


def create_mock_photo_asset(base_filename: str = "IMG_1") -> Any:
    """Create a mock PhotoAsset for testing."""
    mock_photo = Mock()

    def mock_calculate_filename(
        version: AssetVersion,
        size: VersionSize,
        lp_filename_generator: Callable[[str], str],
        filename_override: str | None = None,
    ) -> str:
        """Mock implementation of calculate_version_filename."""
        if filename_override is not None:
            return filename_override

        # Simple mock logic - use type to determine extension
        if version.type == "com.apple.quicktime-movie":
            return f"{base_filename}.MOV"
        elif version.type == "public.heic":
            return f"{base_filename}.HEIC"
        elif version.type == "public.jpeg":
            return f"{base_filename}.JPG"
        elif version.type == "com.adobe.raw-image":
            return f"{base_filename}.DNG"
        elif version.type == "com.canon.cr2-raw-image":
            return f"{base_filename}.CR2"
        else:
            return f"{base_filename}.JPG"  # default

    mock_photo.calculate_version_filename = mock_calculate_filename
    return mock_photo


class PathsTestCase(TestCase):
    def test_disambiguate_filenames_all_diff(self) -> None:
        """want all and they are all different (probably unreal case)"""
        mock_photo = create_mock_photo_asset()

        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "com.adobe.raw-image", "blah"),
            AssetVersionSize.ALTERNATIVE: AssetVersion(1, "http", "public.heic", "blah"),
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.MEDIUM: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.THUMB: AssetVersion(1, "http", "public.jpeg", "blah"),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.MEDIUM: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.THUMB: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
        }
        _expect: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "com.adobe.raw-image", "blah"),
            AssetVersionSize.ALTERNATIVE: AssetVersion(1, "http", "public.heic", "blah"),
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.jpeg", "blah"),
        }
        _result, _overrides = disambiguate_filenames(
            _setup,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ALTERNATIVE, AssetVersionSize.ADJUSTED],
            mock_photo,
            mock_lp_filename_generator,
            "IMG_1.JPG",
        )
        self.assertEqual(_result, _expect)
        self.assertEqual(_overrides, {})

    def test_disambiguate_filenames_keep_orgraw_alt_adj(self) -> None:
        """keep originals as raw, keep alt as well, but edit alt; edits are the same file type - alternative will be renamed"""
        mock_photo = create_mock_photo_asset()

        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "com.adobe.raw-image", "blah"),
            AssetVersionSize.ALTERNATIVE: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.MEDIUM: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.THUMB: AssetVersion(1, "http", "public.jpeg", "blah"),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.MEDIUM: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.THUMB: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
        }
        _expect: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "com.adobe.raw-image", "blah"),
            AssetVersionSize.ALTERNATIVE: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.jpeg", "blah"),
        }
        _result, _overrides = disambiguate_filenames(
            _setup,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ALTERNATIVE, AssetVersionSize.ADJUSTED],
            mock_photo,
            mock_lp_filename_generator,
            "IMG_1.JPG",
        )

        # Check that alternative version gets renamed due to filename conflict
        self.assertEqual(len(_result), 3)
        self.assertIn(AssetVersionSize.ORIGINAL, _result)
        self.assertIn(AssetVersionSize.ALTERNATIVE, _result)
        self.assertIn(AssetVersionSize.ADJUSTED, _result)

        # Alternative should have filename override to disambiguate
        self.assertIsNotNone(_overrides.get(AssetVersionSize.ALTERNATIVE))

    def test_disambiguate_filenames_keep_latest(self) -> None:
        """just get the latest version"""
        mock_photo = create_mock_photo_asset()

        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "public.heic", "blah"),
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.heic", "blah"),
            AssetVersionSize.MEDIUM: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.THUMB: AssetVersion(1, "http", "public.jpeg", "blah"),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.MEDIUM: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.THUMB: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
        }
        _expect: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.heic", "blah"),
        }
        _result, _overrides = disambiguate_filenames(
            _setup, [AssetVersionSize.ADJUSTED], mock_photo, mock_lp_filename_generator, "IMG_1.JPG"
        )
        self.assertEqual(_result, _expect)
        self.assertEqual(_overrides, {})

    def test_disambiguate_filenames_keep_org_adj_diff(self) -> None:
        """keep then as is"""
        mock_photo = create_mock_photo_asset()

        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "public.heic", "blah"),
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.MEDIUM: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.THUMB: AssetVersion(1, "http", "public.jpeg", "blah"),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.MEDIUM: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.THUMB: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
        }
        _expect: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "public.heic", "blah"),
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.jpeg", "blah"),
        }
        _result, _overrides = disambiguate_filenames(
            _setup,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ADJUSTED],
            mock_photo,
            mock_lp_filename_generator,
            "IMG_1.JPG",
        )
        self.assertEqual(_result, _expect)
        self.assertEqual(_overrides, {})

    def test_disambiguate_filenames_keep_org_alt_diff(self) -> None:
        """keep then as is"""
        mock_photo = create_mock_photo_asset()

        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "com.adobe.raw-image", "blah"),
            AssetVersionSize.ALTERNATIVE: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.MEDIUM: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.THUMB: AssetVersion(1, "http", "public.jpeg", "blah"),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.MEDIUM: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.THUMB: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
        }
        _expect: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "com.adobe.raw-image", "blah"),
            AssetVersionSize.ALTERNATIVE: AssetVersion(1, "http", "public.jpeg", "blah"),
        }
        _result, _overrides = disambiguate_filenames(
            _setup,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ALTERNATIVE],
            mock_photo,
            mock_lp_filename_generator,
            "IMG_1.JPG",
        )
        self.assertEqual(_result, _expect)
        self.assertEqual(_overrides, {})

    def test_disambiguate_filenames_keep_all_when_org_adj_same(self) -> None:
        """tweak adj"""
        mock_photo = create_mock_photo_asset()

        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.ALTERNATIVE: AssetVersion(
                1, "http", "com.canon.cr2-raw-image", "blah"
            ),
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.MEDIUM: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.THUMB: AssetVersion(1, "http", "public.jpeg", "blah"),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.MEDIUM: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.THUMB: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
        }
        _expect: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.ALTERNATIVE: AssetVersion(
                1, "http", "com.canon.cr2-raw-image", "blah"
            ),
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.jpeg", "blah"),
        }
        _result, _overrides = disambiguate_filenames(
            _setup,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ADJUSTED, AssetVersionSize.ALTERNATIVE],
            mock_photo,
            mock_lp_filename_generator,
            "IMG_1.JPG",
        )

        # Check that adjusted version gets renamed due to filename conflict with original
        self.assertEqual(len(_result), 3)
        self.assertIn(AssetVersionSize.ORIGINAL, _result)
        self.assertIn(AssetVersionSize.ALTERNATIVE, _result)
        self.assertIn(AssetVersionSize.ADJUSTED, _result)

        # Adjusted should have filename override to disambiguate from original
        self.assertIsNotNone(_overrides.get(AssetVersionSize.ADJUSTED))

    def test_disambiguate_filenames_keep_org_alt_missing(self) -> None:
        """keep alt when it is missing"""
        mock_photo = create_mock_photo_asset()

        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "public.heic", "blah"),
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.MEDIUM: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.THUMB: AssetVersion(1, "http", "public.jpeg", "blah"),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.MEDIUM: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.THUMB: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
        }
        _expect: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "public.heic", "blah"),
        }
        _result, _overrides = disambiguate_filenames(
            _setup,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ALTERNATIVE],
            mock_photo,
            mock_lp_filename_generator,
            "IMG_1.JPG",
        )
        self.assertEqual(_result, _expect)
        self.assertEqual(_overrides, {})

    def test_disambiguate_filenames_keep_alt_missing(self) -> None:
        """keep alt when it is missing"""
        mock_photo = create_mock_photo_asset()

        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "public.heic", "blah"),
            AssetVersionSize.MEDIUM: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.THUMB: AssetVersion(1, "http", "public.jpeg", "blah"),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.MEDIUM: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.THUMB: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
        }
        _result, _overrides = disambiguate_filenames(
            _setup,
            [AssetVersionSize.ALTERNATIVE],
            mock_photo,
            mock_lp_filename_generator,
            "IMG_1.JPG",
        )

        # Should get original as alternative since alternative is missing
        self.assertEqual(len(_result), 1)
        self.assertIn(AssetVersionSize.ALTERNATIVE, _result)
        self.assertEqual(_overrides, {})

    def test_disambiguate_filenames_keep_adj_alt_missing(self) -> None:
        """keep alt when it is missing"""
        mock_photo = create_mock_photo_asset()

        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "public.heic", "blah"),
            AssetVersionSize.MEDIUM: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.THUMB: AssetVersion(1, "http", "public.jpeg", "blah"),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.MEDIUM: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
            LivePhotoVersionSize.THUMB: AssetVersion(
                1, "http", "com.apple.quicktime-movie", "blah"
            ),
        }
        _result, _overrides = disambiguate_filenames(
            _setup,
            [AssetVersionSize.ADJUSTED, AssetVersionSize.ALTERNATIVE],
            mock_photo,
            mock_lp_filename_generator,
            "IMG_1.JPG",
        )

        # Should get original as both adjusted and alternative since both are missing
        self.assertEqual(len(_result), 2)
        self.assertIn(AssetVersionSize.ADJUSTED, _result)
        self.assertIn(AssetVersionSize.ALTERNATIVE, _result)
        self.assertEqual(_overrides, {})

    def test_disambiguate_filenames_no_original_to_fall_back_to(self) -> None:
        """an asset iCloud lists without an original (damaged or never fully
        uploaded) has nothing to clone for a missing adjusted, alternative
        or thumb size; the caller logs and skips it, as for --size original"""
        mock_photo = create_mock_photo_asset()
        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.MEDIUM: AssetVersion(1, "http", "public.jpeg", "blah"),
        }
        for _sizes in (
            [AssetVersionSize.ADJUSTED],
            [AssetVersionSize.ALTERNATIVE],
            [AssetVersionSize.THUMB],
        ):
            with self.subTest(sizes=_sizes):
                _result, _overrides = disambiguate_filenames(
                    _setup, _sizes, mock_photo, mock_lp_filename_generator, "IMG_1.JPG"
                )
                self.assertEqual(_result, {})
                self.assertEqual(_overrides, {})

    def test_disambiguate_filenames_adjusted_without_original(self) -> None:
        """--size original --size adjusted on an asset without an original:
        the adjusted version exists and is kept, but not under the name the
        original would get, or the original would count as downloaded once
        iCloud does list it"""
        mock_photo = create_mock_photo_asset()
        mock_photo.item_type = AssetItemType.IMAGE
        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.jpeg", "blah"),
        }
        _result, _overrides = disambiguate_filenames(
            _setup,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ADJUSTED],
            mock_photo,
            mock_lp_filename_generator,
            "IMG_1.JPG",
        )
        self.assertEqual(set(_result), {AssetVersionSize.ADJUSTED})
        self.assertEqual(_overrides, {AssetVersionSize.ADJUSTED: "IMG_1-adjusted.JPG"})

    def test_apply_raw_policy_alternative_without_original(self) -> None:
        """an asset with a raw alternative but no original has nothing to
        swap with, for either raw policy"""
        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ALTERNATIVE: AssetVersion(1, "http", "com.adobe.raw-image", "blah"),
        }
        for _policy in (RawTreatmentPolicy.AS_ORIGINAL, RawTreatmentPolicy.AS_ALTERNATIVE):
            with self.subTest(policy=_policy):
                _result = apply_raw_policy(_setup, _policy)
                self.assertEqual(set(_result), {AssetVersionSize.ALTERNATIVE})
                self.assertEqual(_result[AssetVersionSize.ALTERNATIVE].type, "com.adobe.raw-image")

    def test_disambiguate_filenames_overrides_keep_base_filename(self) -> None:
        """overrides are built from the given base filename, e.g. with the name-id7 suffix (#1249)"""
        mock_photo = create_mock_photo_asset()
        mock_photo.item_type = AssetItemType.IMAGE
        _setup: Dict[VersionSize, AssetVersion] = {
            AssetVersionSize.ORIGINAL: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.ADJUSTED: AssetVersion(1, "http", "public.jpeg", "blah"),
            AssetVersionSize.ALTERNATIVE: AssetVersion(1, "http", "public.jpeg", "blah"),
        }
        _result, _overrides = disambiguate_filenames(
            _setup,
            [AssetVersionSize.ORIGINAL, AssetVersionSize.ADJUSTED, AssetVersionSize.ALTERNATIVE],
            mock_photo,
            mock_lp_filename_generator,
            "IMG_1234_QVpTNGN.JPG",
        )
        self.assertEqual(
            _overrides,
            {
                AssetVersionSize.ADJUSTED: "IMG_1234_QVpTNGN-adjusted.JPG",
                AssetVersionSize.ALTERNATIVE: "IMG_1234_QVpTNGN-alternative.JPG",
            },
        )


class CleanWindowsFilenameTestCase(TestCase):
    def test_windows_reserved_names(self) -> None:
        self.assertEqual(clean_windows_filename("CON.jpg", is_windows=True), "CON_.jpg")
        self.assertEqual(clean_windows_filename("nul", is_windows=True), "nul_")
        self.assertEqual(clean_windows_filename("aux.png", is_windows=True), "aux_.png")
        self.assertEqual(clean_windows_filename("COM1.mov", is_windows=True), "COM1_.mov")
        self.assertEqual(clean_windows_filename("lpt9", is_windows=True), "lpt9_")
        # Only the exact reserved stem is changed
        self.assertEqual(clean_windows_filename("CONSOLE.jpg", is_windows=True), "CONSOLE.jpg")
        self.assertEqual(clean_windows_filename("IMG_0001.jpg", is_windows=True), "IMG_0001.jpg")

    def test_other_platforms_keep_working_names(self) -> None:
        # Existing files on Linux, macOS or a NAS must keep matching, so
        # nothing is renamed (and re-downloaded, or pruned as an orphan)
        self.assertEqual(clean_windows_filename("CON.jpg", is_windows=False), "CON.jpg")
        self.assertEqual(clean_windows_filename("aux.png", is_windows=False), "aux.png")
        self.assertEqual(clean_windows_filename("photo.", is_windows=False), "photo.")


class WindowsFinalFilenameTestCase(TestCase):
    """Reserved-name cleaning runs on the saved version/live-photo name,
    as in base.py: after calculate_version_filename and, for live photos,
    after the size suffix."""

    def _base(self, raw_filename: str, policy: FileMatchPolicy, cleaner: Any) -> str:
        photo = Mock()
        photo.id = "AZS4c@"  # base64 starts with QVpTNGN
        photo.item_type_extension = "jpg"
        photo.calculate_filename.return_value = raw_filename
        return build_filename_with_policies(policy, cleaner, photo)

    def _version_filename(
        self,
        raw_filename: str,
        size: AssetVersionSize,
        version_type: str,
        policy: FileMatchPolicy = FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX,
        cleaner: Any = lambda name: name,
        filename_override: str | None = None,
    ) -> str:
        base = self._base(raw_filename, policy, cleaner)
        version = AssetVersion(1, "http", version_type, "blah")
        with patch("icloudpd.paths.sys.platform", "win32"):
            return clean_windows_filename(
                calculate_version_filename(
                    base,
                    version,
                    size,
                    mock_lp_filename_generator,
                    AssetItemType.IMAGE,
                    filename_override,
                )
            )

    def _live_photo_filename(self, raw_filename: str, size: LivePhotoVersionSize) -> str:
        base = self._base(
            raw_filename, FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX, lambda name: name
        )
        version = AssetVersion(1, "http", "com.apple.quicktime-movie", "blah")
        filename = calculate_version_filename(
            base, version, size, mock_lp_filename_generator, AssetItemType.IMAGE
        )
        if size != LivePhotoVersionSize.ORIGINAL:
            filename = add_suffix_to_filename(size_to_suffix(size), filename)
        with patch("icloudpd.paths.sys.platform", "win32"):
            return clean_windows_filename(filename)

    def test_reserved_stem_original_gets_underscore(self) -> None:
        self.assertEqual(
            self._version_filename("CON.HEIC", AssetVersionSize.ORIGINAL, "public.heic"),
            "CON_.HEIC",
        )

    def test_version_suffix_names_stay_valid(self) -> None:
        # CON-medium.JPG / CON-adjusted.JPG are valid on Windows and are
        # what existing users already have on disk
        self.assertEqual(
            self._version_filename("CON.HEIC", AssetVersionSize.MEDIUM, "public.jpeg"),
            "CON-medium.JPG",
        )
        self.assertEqual(
            self._version_filename(
                "CON.HEIC",
                AssetVersionSize.ADJUSTED,
                "public.jpeg",
                filename_override="CON-adjusted.JPG",
            ),
            "CON-adjusted.JPG",
        )

    def test_live_photo_names_stay_valid(self) -> None:
        self.assertEqual(
            self._live_photo_filename("CON.HEIC", LivePhotoVersionSize.ORIGINAL),
            "CON_HEVC.MOV",
        )
        self.assertEqual(
            self._live_photo_filename("CON.HEIC", LivePhotoVersionSize.MEDIUM),
            "CON_HEVC-medium.MOV",
        )
        # No trailing-dot stripping: photo. still gains its .MOV
        self.assertEqual(
            self._live_photo_filename("photo.", LivePhotoVersionSize.ORIGINAL),
            "photo.MOV",
        )

    def test_unicode_cleaner_can_leave_reserved_name(self) -> None:
        self.assertEqual(
            self._version_filename(
                "CON\u00e9.jpg",
                AssetVersionSize.ORIGINAL,
                "public.jpeg",
                cleaner=remove_unicode_chars,
            ),
            "CON_.JPG",
        )

    def test_name_id7_suffix_already_usable(self) -> None:
        self.assertEqual(
            self._version_filename(
                "CON.jpg", AssetVersionSize.ORIGINAL, "public.jpeg", FileMatchPolicy.NAME_ID7
            ),
            "CON_QVpTNGN.JPG",
        )


class WindowsDownloadBuilderTestCase(TestCase):
    """Through the real download_builder/_asset_names code on Windows, so
    removing the cleaning calls in base.py would fail these."""

    def test_download_builder_saves_cleaned_final_names(self) -> None:
        media = MagicMock(spec=PhotoAsset)
        media.created = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
        media.filename = "CON.HEIC"
        media.item_type = AssetItemType.IMAGE
        media.is_screenshot = False
        media._asset_record = {"fields": {}}
        media.versions_with_raw_policy.return_value = {
            AssetVersionSize.ORIGINAL: AssetVersion(
                5, "https://example.invalid/photo", "public.heic", ""
            ),
            AssetVersionSize.MEDIUM: AssetVersion(
                5, "https://example.invalid/medium", "public.jpeg", ""
            ),
            LivePhotoVersionSize.ORIGINAL: AssetVersion(
                5, "https://example.invalid/video", "com.apple.quicktime-movie", ""
            ),
        }
        with patch("icloudpd.paths.sys.platform", "win32"):
            result = download_builder(
                logging.getLogger("test"),
                "none",
                "/base",
                [AssetVersionSize.ORIGINAL, AssetVersionSize.MEDIUM],
                False,
                False,
                False,
                False,
                LivePhotoVersionSize.ORIGINAL,
                True,
                FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX,
                False,
                mock_lp_filename_generator,
                lambda item: item.filename,
                RawTreatmentPolicy.AS_IS,
                MagicMock(),
                MagicMock(),
                media,
                inspect_only=True,
            )
        names = {os.path.basename(path) for path in result.expected_paths}
        # The reserved original is cleaned, valid suffixed names are not
        self.assertIn("CON_.HEIC", names)
        self.assertIn("CON-medium.JPG", names)
        self.assertIn("CON_HEVC.MOV", names)
        self.assertNotIn("CON.HEIC", names)
        self.assertNotIn("CON_-medium.JPG", names)

    def test_asset_names_matches_raw_and_cleaned_on_windows(self) -> None:
        asset = Mock()
        asset.filename = "CON.HEIC"
        asset.id = "AZS4c@"  # base64 starts with QVpTNGN
        asset.size = 1234
        with patch("icloudpd.paths.sys.platform", "win32"):
            self.assertEqual(
                _asset_names(asset),
                # the download cleans the name before adding the size: CON_-1234.HEIC
                {"CON.HEIC", "CON_.HEIC", "CON_QVPTNGN.HEIC", "CON-1234.HEIC", "CON_-1234.HEIC"},
            )
        # Off Windows the set is unchanged: raw names only
        with patch("icloudpd.paths.sys.platform", "linux"):
            self.assertEqual(
                _asset_names(asset),
                {"CON.HEIC", "CON_QVPTNGN.HEIC", "CON-1234.HEIC"},
            )
