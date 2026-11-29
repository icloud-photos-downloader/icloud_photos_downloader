"""--live-photo-size adjusted: the medium video of an edited Live Photo, the original of an unedited one (#1100)"""

import base64
import logging
import os
import tempfile
from typing import Any, Dict, List, Tuple
from unittest import TestCase, mock

from icloudpd.autodelete import autodelete_photos
from icloudpd.base import download_builder, lp_filename_concatinator
from icloudpd.filename_policies import build_filename_with_policies
from pyicloud_ipd.asset_version import AssetVersion
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.raw_policy import RawTreatmentPolicy
from pyicloud_ipd.services.photos import PhotoAsset
from pyicloud_ipd.version_size import AssetVersionSize, LivePhotoVersionSize


def resource(prefix: str, size: int, file_type: str) -> Dict[str, Any]:
    return {
        f"{prefix}Res": {
            "value": {
                "size": size,
                "downloadURL": f"https://example.com/{prefix}/{size}",
                "fileChecksum": f"checksum-{prefix}-{size}",
            }
        },
        f"{prefix}FileType": {"value": file_type},
    }


def make_live_photo(
    *,
    edited: bool,
    with_video: bool = True,
    item_type: str = "public.heic",
    filename: str = "IMG_1234.HEIC",
    asset_extra: Dict[str, Any] | None = None,
) -> PhotoAsset:
    """an edited Live Photo has its medium video on the asset record as well as on the master"""
    master_fields: Dict[str, Any] = {
        "itemType": {"value": item_type},
        "filenameEnc": {
            "type": "ENCRYPTED_BYTES",
            "value": base64.b64encode(filename.encode()).decode(),
        },
        "dataClass": {"value": "com.apple.Dataclass.Photos"},
        **resource("resOriginal", 1000, item_type),
    }
    if with_video:
        master_fields.update(resource("resOriginalVidCompl", 5000, "com.apple.quicktime-movie"))
        master_fields.update(resource("resVidMed", 800, "com.apple.quicktime-movie"))
    asset_fields: Dict[str, Any] = {"assetDate": {"value": 1683720000000}}
    if edited:
        asset_fields.update(resource("resVidMed", 700, "com.apple.quicktime-movie"))
    asset_fields.update(asset_extra or {})
    return PhotoAsset(
        {"recordName": "M1", "fields": master_fields},
        {"recordName": "A1", "fields": asset_fields},
    )


def inspect_paths(
    photo: PhotoAsset,
    live_photo_size: LivePhotoVersionSize,
    file_match_policy: FileMatchPolicy = FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX,
    live_photo_directory: str | None = None,
) -> Tuple[str, ...]:
    return download_builder(
        logging.getLogger("test"),
        "none",
        "/base",
        [AssetVersionSize.ORIGINAL],
        False,
        False,
        False,
        False,
        live_photo_size,
        True,
        file_match_policy,
        False,
        lp_filename_concatinator,
        lambda a: build_filename_with_policies(file_match_policy, lambda f: f, a),
        RawTreatmentPolicy.AS_IS,
        mock.MagicMock(),
        mock.MagicMock(),
        photo,
        inspect_only=True,
        live_photo_directory=live_photo_directory,
    ).expected_paths


class LivePhotoSizeAdjustedTestCase(TestCase):
    def test_edited_live_photo_gets_the_medium_video_of_the_asset_record(self) -> None:
        versions = make_live_photo(edited=True).versions
        self.assertEqual(
            versions[LivePhotoVersionSize.ADJUSTED], versions[LivePhotoVersionSize.MEDIUM]
        )
        self.assertEqual(versions[LivePhotoVersionSize.ADJUSTED].size, 700)
        self.assertNotEqual(
            versions[LivePhotoVersionSize.ADJUSTED], versions[LivePhotoVersionSize.ORIGINAL]
        )

    def test_unedited_live_photo_gets_the_original_video(self) -> None:
        versions = make_live_photo(edited=False).versions
        self.assertEqual(
            versions[LivePhotoVersionSize.ADJUSTED], versions[LivePhotoVersionSize.ORIGINAL]
        )
        self.assertEqual(versions[LivePhotoVersionSize.ADJUSTED].size, 5000)
        # the master's medium video is not the one to pick for an unedited Live Photo
        self.assertEqual(versions[LivePhotoVersionSize.MEDIUM].size, 800)

    def test_photo_without_video_has_no_adjusted_video(self) -> None:
        versions = make_live_photo(edited=False, with_video=False).versions
        self.assertNotIn(LivePhotoVersionSize.ADJUSTED, versions)
        self.assertIn(AssetVersionSize.ORIGINAL, versions)

    def test_video_has_no_live_photo_versions(self) -> None:
        movie = make_live_photo(
            edited=True,
            with_video=False,
            item_type="com.apple.quicktime-movie",
            filename="IMG_1234.MOV",
        )
        self.assertFalse(
            any(isinstance(size, LivePhotoVersionSize) for size in movie.versions),
        )

    def test_edited_video_without_file_type_fails_like_the_other_sizes(self) -> None:
        broken = make_live_photo(edited=True)
        del broken._asset_record["fields"]["resVidMedFileType"]
        with self.assertRaisesRegex(ValueError, "Expected resVidMedFileType, but missing it"):
            broken.versions  # noqa: B018

    def test_edited_video_without_size_fails_like_the_other_sizes(self) -> None:
        broken = make_live_photo(edited=True)
        broken._asset_record["fields"]["resVidMedRes"] = None
        with self.assertRaisesRegex(ValueError, "Expected resVidMedRes, but missing it"):
            broken.versions  # noqa: B018

    def test_edited_video_has_the_adjusted_suffix(self) -> None:
        paths = inspect_paths(make_live_photo(edited=True), LivePhotoVersionSize.ADJUSTED)
        self.assertIn(os.path.join(os.path.normpath("/base"), "IMG_1234_HEVC-adjusted.MOV"), paths)
        self.assertNotIn(os.path.join(os.path.normpath("/base"), "IMG_1234_HEVC.MOV"), paths)

    def test_unedited_video_keeps_the_name_of_the_original_video(self) -> None:
        paths = inspect_paths(make_live_photo(edited=False), LivePhotoVersionSize.ADJUSTED)
        self.assertIn(os.path.join(os.path.normpath("/base"), "IMG_1234_HEVC.MOV"), paths)
        self.assertNotIn(
            os.path.join(os.path.normpath("/base"), "IMG_1234_HEVC-adjusted.MOV"), paths
        )

    def test_other_sizes_keep_their_names(self) -> None:
        photo = make_live_photo(edited=True)
        self.assertIn(
            os.path.join(os.path.normpath("/base"), "IMG_1234_HEVC.MOV"),
            inspect_paths(photo, LivePhotoVersionSize.ORIGINAL),
        )
        self.assertIn(
            os.path.join(os.path.normpath("/base"), "IMG_1234_HEVC-medium.MOV"),
            inspect_paths(photo, LivePhotoVersionSize.MEDIUM),
        )

    def test_filename_follows_file_match_policy(self) -> None:
        paths = inspect_paths(
            make_live_photo(edited=True),
            LivePhotoVersionSize.ADJUSTED,
            FileMatchPolicy.NAME_ID7,
        )
        names = [os.path.basename(path) for path in paths]
        self.assertEqual(1, len([n for n in names if n.endswith("_HEVC-adjusted.MOV")]), names)
        video = next(n for n in names if n.endswith(".MOV"))
        still_stem = next(n for n in names if n.endswith(".HEIC")).rsplit(".", 1)[0]
        self.assertTrue(video.startswith(still_stem), (video, still_stem))

    def test_live_photo_directory_is_honoured(self) -> None:
        paths = inspect_paths(
            make_live_photo(edited=True),
            LivePhotoVersionSize.ADJUSTED,
            live_photo_directory="/live",
        )
        self.assertIn(os.path.normpath("/live/IMG_1234_HEVC-adjusted.MOV"), paths)
        self.assertNotIn(
            os.path.join(os.path.normpath("/base"), "IMG_1234_HEVC-adjusted.MOV"), paths
        )
        unedited = inspect_paths(
            make_live_photo(edited=False),
            LivePhotoVersionSize.ADJUSTED,
            live_photo_directory="/live",
        )
        self.assertIn(os.path.normpath("/live/IMG_1234_HEVC.MOV"), unedited)

    def _sync(
        self,
        photo: PhotoAsset,
        directory: str,
        size: LivePhotoVersionSize,
        policy: FileMatchPolicy = FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX,
    ) -> List[Tuple[str, AssetVersion]]:
        """a sync run: downloads write a file as big as the version they were given"""
        calls: List[Tuple[str, AssetVersion]] = []

        def fake_download(*args: Any) -> bool:
            calls.append((os.path.basename(args[4]), args[5]))
            os.makedirs(os.path.dirname(args[4]), exist_ok=True)
            with open(args[4], "wb") as f:
                f.write(b"x" * args[5].size)
            return True

        with mock.patch("icloudpd.download.download_media", side_effect=fake_download):
            download_builder(
                logging.getLogger("test"),
                "none",
                directory,
                [AssetVersionSize.ORIGINAL],
                False,
                False,
                False,
                False,
                size,
                False,
                policy,
                False,
                lp_filename_concatinator,
                lambda a: build_filename_with_policies(policy, lambda f: f, a),
                RawTreatmentPolicy.AS_IS,
                mock.MagicMock(),
                mock.MagicMock(),
                photo,
            )
        return calls

    def _videos(self, directory: str) -> Dict[str, int]:
        """the videos in a directory, by the part of the name from _HEVC on, with their sizes"""
        return {
            name[name.index("_HEVC") :]: os.path.getsize(os.path.join(directory, name))
            for name in os.listdir(directory)
            if name.endswith(".MOV")
        }

    def _downloaded_versions(self, photo: PhotoAsset) -> List[Tuple[str, AssetVersion]]:
        with tempfile.TemporaryDirectory() as directory:
            return self._sync(photo, directory, LivePhotoVersionSize.ADJUSTED)

    def test_edited_live_photo_downloads_the_medium_video(self) -> None:
        calls = self._downloaded_versions(make_live_photo(edited=True))
        videos = [(name, version) for name, version in calls if name.endswith(".MOV")]
        self.assertEqual(["IMG_1234_HEVC-adjusted.MOV"], [name for name, _ in videos])
        self.assertEqual(700, videos[0][1].size)

    def test_unedited_live_photo_downloads_the_original_video(self) -> None:
        calls = self._downloaded_versions(make_live_photo(edited=False))
        videos = [(name, version) for name, version in calls if name.endswith(".MOV")]
        self.assertEqual(["IMG_1234_HEVC.MOV"], [name for name, _ in videos])
        self.assertEqual(5000, videos[0][1].size)

    def test_switching_from_original_does_not_download_unedited_videos_again(self) -> None:
        for policy in [FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX, FileMatchPolicy.NAME_ID7]:
            with tempfile.TemporaryDirectory() as directory:
                photo = make_live_photo(edited=False)
                self._sync(photo, directory, LivePhotoVersionSize.ORIGINAL, policy)
                before = self._videos(directory)
                calls = self._sync(photo, directory, LivePhotoVersionSize.ADJUSTED, policy)
                self.assertEqual([], [n for n, _ in calls if n.endswith(".MOV")], policy)
                self.assertEqual(before, self._videos(directory), policy)

    def test_switching_from_original_adds_the_edited_video_next_to_the_original(self) -> None:
        for policy in [FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX, FileMatchPolicy.NAME_ID7]:
            with tempfile.TemporaryDirectory() as directory:
                photo = make_live_photo(edited=True)
                self._sync(photo, directory, LivePhotoVersionSize.ORIGINAL, policy)
                self._sync(photo, directory, LivePhotoVersionSize.ADJUSTED, policy)
                self.assertEqual(
                    {"_HEVC.MOV": 5000, "_HEVC-adjusted.MOV": 700},
                    self._videos(directory),
                    policy,
                )

    def test_live_photo_edited_after_an_adjusted_sync_gets_its_edited_video(self) -> None:
        for policy in [FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX, FileMatchPolicy.NAME_ID7]:
            with tempfile.TemporaryDirectory() as directory:
                self._sync(
                    make_live_photo(edited=False), directory, LivePhotoVersionSize.ADJUSTED, policy
                )
                self._sync(
                    make_live_photo(edited=True), directory, LivePhotoVersionSize.ADJUSTED, policy
                )
                self.assertEqual(
                    {"_HEVC.MOV": 5000, "_HEVC-adjusted.MOV": 700},
                    self._videos(directory),
                    policy,
                )

    def test_live_photo_without_video_downloads_only_the_still(self) -> None:
        calls = self._downloaded_versions(make_live_photo(edited=False, with_video=False))
        self.assertEqual(["IMG_1234.HEIC"], [name for name, _ in calls])

    def test_autodelete_removes_the_adjusted_video(self) -> None:
        library = mock.MagicMock()
        library.recently_deleted = [make_live_photo(edited=True)]
        deleted: List[str] = []
        with (
            mock.patch("os.path.exists", return_value=True),
            mock.patch(
                "icloudpd.autodelete.delete_file",
                side_effect=lambda _, path: deleted.append(path),
            ),
        ):
            autodelete_photos(
                logging.getLogger("test"),
                False,
                library,
                "none",
                "/base",
                [AssetVersionSize.ORIGINAL],
                lp_filename_concatinator,
                RawTreatmentPolicy.AS_IS,
                lambda a: a.filename,
                live_photo_directory="/live",
            )
        self.assertIn(os.path.normpath("/live/IMG_1234_HEVC-adjusted.MOV"), deleted)
        self.assertIn(os.path.normpath("/live/IMG_1234_HEVC.MOV"), deleted)
