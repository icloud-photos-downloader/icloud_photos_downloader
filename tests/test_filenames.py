from typing import Any, Callable, Dict
from unittest import TestCase
from unittest.mock import Mock, patch

from icloudpd.base import lp_filename_concatinator as mock_lp_filename_generator
from icloudpd.filename_policies import build_filename_with_policies
from icloudpd.paths import clean_windows_filename, remove_unicode_chars
from pyicloud_ipd.asset_version import AssetVersion
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.item_type import AssetItemType
from pyicloud_ipd.utils import disambiguate_filenames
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

    def test_trailing_dots_and_spaces(self) -> None:
        self.assertEqual(clean_windows_filename("photo. ", is_windows=True), "photo")
        self.assertEqual(clean_windows_filename("photo...", is_windows=True), "photo")
        self.assertEqual(clean_windows_filename("photo.jpg ", is_windows=True), "photo.jpg")

    def test_other_platforms_keep_working_names(self) -> None:
        # Existing files on Linux, macOS or a NAS must keep matching, so
        # nothing is renamed (and re-downloaded, or pruned as an orphan)
        self.assertEqual(clean_windows_filename("CON.jpg", is_windows=False), "CON.jpg")
        self.assertEqual(clean_windows_filename("aux.png", is_windows=False), "aux.png")
        self.assertEqual(clean_windows_filename("photo.", is_windows=False), "photo.")

    def test_trailing_dot_collision_on_windows(self) -> None:
        # Stripping the trailing dot makes these the same final name on
        # Windows; they stay distinct where the dot already works
        self.assertEqual(
            clean_windows_filename("photo.", is_windows=True),
            clean_windows_filename("photo", is_windows=True),
        )
        self.assertNotEqual(
            clean_windows_filename("photo.", is_windows=False),
            clean_windows_filename("photo", is_windows=False),
        )


class BuildFilenameWithPoliciesWindowsTestCase(TestCase):
    def _build(self, raw_filename: str, policy: FileMatchPolicy, cleaner: Any) -> str:
        photo = Mock()
        photo.id = "AZS4c@"  # base64 starts with QVpTNGN
        photo.item_type_extension = "jpg"
        photo.calculate_filename.return_value = raw_filename
        with patch("icloudpd.paths.sys.platform", "win32"):
            return build_filename_with_policies(policy, cleaner, photo)

    def test_unicode_cleaner_can_leave_reserved_name(self) -> None:
        # The unicode cleaner runs first, so CON\u00e9.jpg reaches the
        # Windows cleaning as CON.jpg and still gets its underscore
        self.assertEqual(
            self._build(
                "CON\u00e9.jpg",
                FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX,
                remove_unicode_chars,
            ),
            "CON_.jpg",
        )

    def test_name_id7_suffix_already_usable(self) -> None:
        # The id suffix makes the stem non-reserved, so no extra underscore
        self.assertEqual(
            self._build("CON.jpg", FileMatchPolicy.NAME_ID7, lambda name: name),
            "CON_QVpTNGN.jpg",
        )
