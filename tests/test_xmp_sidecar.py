import base64
import logging
import os
import tempfile
import zlib
from datetime import UTC, datetime
from typing import Any, Dict
from unittest import TestCase, mock
from xml.etree import ElementTree

from foundation import version_info
from icloudpd.base import download_builder, lp_filename_concatinator
from icloudpd.counter import Counter
from icloudpd.xmp_sidecar import XMPMetadata, build_metadata, generate_xml, generate_xmp_file
from pyicloud_ipd.asset_version import AssetVersion
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.item_type import AssetItemType
from pyicloud_ipd.raw_policy import RawTreatmentPolicy
from pyicloud_ipd.services.photos import PhotoAsset
from pyicloud_ipd.version_size import AssetVersionSize, LivePhotoVersionSize


class BuildXMPMetadata(TestCase):
    def test_build_metadata(self) -> None:
        assetRecordStub: Dict[str, Dict[str, Any]] = {
            "fields": {
                "captionEnc": {"value": "VGl0bGUgSGVyZQ==", "type": "ENCRYPTED_BYTES"},
                "extendedDescEnc": {"value": "Q2FwdGlvbiBIZXJl", "type": "ENCRYPTED_BYTES"},
                "adjustmentSimpleDataEnc": {
                    "type": "ENCRYPTED_BYTES",
                    "value": "PU67DoIwFP2XMzemBRKxo5Mummiig3G4QJEaCqS9sBD+XRDjdnLeI5xhKogJeoSjwMYfjH1VDB3LKBE/7m4LrqATGUcCrbemYWLbNtDpJFC23hHfjA9fSgkMKz42ZbsUZ72ti1PvMuOhESX7nYIAdd0/g61SG7lRqZyFkFfG0cUMdhWlQFcTLzOz01F+vmKepeLdB3bzlwD9eE4f",
                },
                "assetSubtypeV2": {"value": 2, "type": "INT64"},
                "keywordsEnc": {
                    "value": "YnBsaXN0MDChAVxzb21lIGtleXdvcmQICgAAAAAAAAEBAAAAAAAAAAIAAAAAAAAAAAAAAAAAAAAX",
                    "type": "ENCRYPTED_BYTES",
                },
                "locationEnc": {
                    "value": "YnBsaXN0MDDYAQIDBAUGBwgJCQoLCQwNCVZjb3Vyc2VVc3BlZWRTYWx0U2xvbld2ZXJ0QWNjU2xhdFl0aW1lc3RhbXBXaG9yekFjYyMAAAAAAAAAACNAdG9H6P0fpCNAWL2oZnRhiiNAMtKmTC+DezMAAAAAAAAAAAgZICYqLjY6RExVXmdwAAAAAAAAAQEAAAAAAAAADgAAAAAAAAAAAAAAAAAAAHk=",
                    "type": "ENCRYPTED_BYTES",
                },
                "assetDate": {"value": 1532951050176, "type": "TIMESTAMP"},
                "isHidden": {"value": 0, "type": "INT64"},
                "isDeleted": {"value": 0, "type": "INT64"},
                "isFavorite": {"value": 0, "type": "INT64"},
            },
        }

        # Test full metadata record
        metadata: XMPMetadata = build_metadata(assetRecordStub)
        self.assertCountEqual(
            metadata,
            XMPMetadata(
                XMPToolkit="icloudpd " + version_info.version + "+" + version_info.commit_sha,
                Title="Title Here",
                Description="Caption Here",
                Orientation=8,
                Make=None,
                DigitalSourceType=None,
                Keywords=["some keyword"],
                GPSAltitude=326.9550561797753,
                GPSLatitude=18.82285,
                GPSLongitude=98.96340333333333,
                GPSSpeed=0.0,
                GPSTimeStamp=datetime.strptime(
                    "2001:01:01 00:00:00.000000+00:00", "%Y:%m:%d %H:%M:%S.%f%z"
                ).replace(tzinfo=None),
                CreateDate=datetime.strptime(
                    "2018:07:30 11:44:10.176000+00:00", "%Y:%m:%d %H:%M:%S.%f%z"
                ),
                Rating=None,
            ),
        )

        # Some files have different types of adjustmentSimpleDataEnc which are not supported

        # - a binary plist - starting with 'bplist00', example is taken from a video file
        assetRecordStub["fields"]["adjustmentSimpleDataEnc"]["value"] = (
            "YnBsaXN0MDDRAQJac2xvd01vdGlvbtIDBAUWV3JlZ2lvbnNUcmF0ZaEG0QcIWXRpbWVSYW5nZdIJCgsUVXN0YXJ0WGR1cmF0aW9u1AwNDg8QERITVWZsYWdzVXZhbHVlWXRpbWVzY2FsZVVlcG9jaBABER8cEQJYEADUDA0ODxAVEhMRBAQiPoAAAAgLFhsjKCotNzxCS1RaYGpwcnV4eoOGAAAAAAAAAQEAAAAAAAAAFwAAAAAAAAAAAAAAAAAAAIs="
        )
        metadata = build_metadata(assetRecordStub)
        assert metadata.Orientation is None

        # - a CRDT (Conflict-free Replicated Data Types) - starting with 'crdt', example is taken from a photo with a drawing on top
        assetRecordStub["fields"]["adjustmentSimpleDataEnc"]["value"] = (
            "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"
        )
        metadata = build_metadata(assetRecordStub)
        assert metadata.Orientation is None

        # Test Screenshot Tagging
        assetRecordStub["fields"]["assetSubtypeV2"]["value"] = 3
        metadata = build_metadata(assetRecordStub)
        assert metadata.Make == "Screenshot"
        assert metadata.DigitalSourceType == "screenCapture"

        # Test Favorites
        assetRecordStub["fields"]["isFavorite"]["value"] = 1
        metadata = build_metadata(assetRecordStub)
        assert metadata.Rating == 5

        # Test favorites not present
        del assetRecordStub["fields"]["isFavorite"]
        metadata = build_metadata(assetRecordStub)
        assert metadata.Rating is None

        # Test Deleted
        assetRecordStub["fields"]["isDeleted"]["value"] = 1
        metadata = build_metadata(assetRecordStub)
        assert metadata.Rating == -1

        # Test Hidden
        assetRecordStub["fields"]["isDeleted"]["value"] = 0
        assetRecordStub["fields"]["isHidden"]["value"] = 1
        metadata = build_metadata(assetRecordStub)
        assert metadata.Rating == -1

        # Test locationEnc in xml format, not binary format
        # Note, this value is taken from a real photo, see https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1059
        assetRecordStub["fields"]["locationEnc"]["value"] = (
            "PD94bWwgdmVyc2lvbj0iMS4wIiBlbmNvZGluZz0iVVRGLTgiIHN0YW5kYWxvbmU9InllcyI/Pgo8IURPQ1RZUEUgcGxpc3QgUFVCTElDICItLy9BcHBsZS8vRFREIFBMSVNUIDEuMC8vRU4iICJodHRwOi8vd3d3LmFwcGxlLmNvbS9EVERzL1Byb3BlcnR5TGlzdC0xLjAuZHRkIj4KPHBsaXN0IHZlcnNpb249IjEuMCI+Cgk8ZGljdD4KCQk8a2V5PnZlcnRBY2M8L2tleT4KCQk8cmVhbD4wLjA8L3JlYWw+CgoJCTxrZXk+YWx0PC9rZXk+CgkJPHJlYWw+MC4wPC9yZWFsPgoKCQk8a2V5Pmxvbjwva2V5PgoJCTxyZWFsPi0xMjIuODgxNTY2NjY2NjY2NjY8L3JlYWw+CgoJCTxrZXk+bGF0PC9rZXk+CgkJPHJlYWw+NTAuMDk0MTgzMzMzMzMzMzM8L3JlYWw+CgoJCTxrZXk+dGltZXN0YW1wPC9rZXk+CgkJPGRhdGU+MjAyMC0wMi0yOVQxODozNTo0OVo8L2RhdGU+CgoJPC9kaWN0Pgo8L3BsaXN0Pg=="
        )
        metadata = build_metadata(assetRecordStub)
        assert (
            metadata.GPSAltitude,
            metadata.GPSLongitude,
            metadata.GPSLatitude,
            metadata.GPSTimeStamp,
        ) == (
            0.0,
            -122.88156666666666,
            50.09418333333333,
            datetime.fromisoformat("2020-02-29T18:35:49"),
        )


def _raw_deflate(data: bytes) -> bytes:
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return compressor.compress(data) + compressor.flush()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class UndecodableXMPFields(TestCase):
    """Fields that cannot be decoded are left out instead of failing the run (#1063, #1056, #1277)"""

    def asset_record(self, **fields: str) -> Dict[str, Dict[str, Any]]:
        record: Dict[str, Dict[str, Any]] = {
            "fields": {
                "captionEnc": {"value": _b64(b"Title Here"), "type": "ENCRYPTED_BYTES"},
                "assetDate": {"value": 1532951050176, "type": "TIMESTAMP"},
            }
        }
        for name, value in fields.items():
            record["fields"][name] = {"value": value, "type": "ENCRYPTED_BYTES"}
        return record

    def test_adjustments_that_are_not_deflate_data(self) -> None:
        metadata = build_metadata(
            self.asset_record(adjustmentSimpleDataEnc=_b64(b"definitely not deflate data"))
        )
        self.assertIsNone(metadata.Orientation)
        self.assertEqual(metadata.Title, "Title Here")

    def test_adjustments_that_are_not_json(self) -> None:
        metadata = build_metadata(
            self.asset_record(adjustmentSimpleDataEnc=_b64(_raw_deflate(b"not json")))
        )
        self.assertIsNone(metadata.Orientation)
        self.assertEqual(metadata.Title, "Title Here")

    def test_keywords_and_location_that_are_not_plists(self) -> None:
        metadata = build_metadata(
            self.asset_record(
                keywordsEnc=_b64(b"not a plist"), locationEnc=_b64(b"not a plist either")
            )
        )
        self.assertIsNone(metadata.Keywords)
        self.assertIsNone(metadata.GPSLatitude)
        self.assertIsNone(metadata.GPSLongitude)
        self.assertEqual(metadata.Title, "Title Here")

    def test_undecodable_caption_and_description_are_left_out(self) -> None:
        metadata = build_metadata(
            self.asset_record(
                captionEnc="!!!not-valid-base64!!!",
                extendedDescEnc=_b64(b"\xff\xfe"),
            )
        )
        self.assertIsNone(metadata.Title)
        self.assertIsNone(metadata.Description)
        self.assertIsNotNone(metadata.CreateDate)

    def test_zero_latitude_and_longitude_are_written_to_xml(self) -> None:
        metadata = XMPMetadata(
            XMPToolkit="icloudpd test",
            Title=None,
            Description=None,
            Orientation=None,
            Make=None,
            DigitalSourceType=None,
            Keywords=None,
            GPSAltitude=0.0,
            GPSLatitude=0.0,
            GPSLongitude=0.0,
            GPSSpeed=0.0,
            GPSTimeStamp=None,
            CreateDate=None,
            Rating=None,
        )
        xml_doc = generate_xml(metadata)
        parsed = ElementTree.fromstring(
            ElementTree.tostring(xml_doc, encoding="utf-8", xml_declaration=True)
        )
        exif_ns = "http://ns.adobe.com/exif/1.0/"
        self.assertEqual(parsed.findtext(f".//{{{exif_ns}}}GPSLatitude"), "0.0")
        self.assertEqual(parsed.findtext(f".//{{{exif_ns}}}GPSLongitude"), "0.0")
        # iCloud uses 0.0 as a "not set" placeholder for altitude and speed
        self.assertIsNone(parsed.find(f".//{{{exif_ns}}}GPSAltitude"))
        self.assertIsNone(parsed.find(f".//{{{exif_ns}}}GPSSpeed"))

    def test_real_location_zero_placeholders_are_omitted_from_xml(self) -> None:
        """Real iCloud locationEnc records with 0.0 speed or altitude placeholders must not emit
        bogus exif:GPSSpeed / exif:GPSAltitude elements."""
        exif_ns = "http://ns.adobe.com/exif/1.0/"

        # Fixture with speed: 0.0, vertAcc: 0.0, horzAcc: 0.0 (and real non-zero altitude)
        binary_location = "YnBsaXN0MDDYAQIDBAUGBwgJCQoLCQwNCVZjb3Vyc2VVc3BlZWRTYWx0U2xvbld2ZXJ0QWNjU2xhdFl0aW1lc3RhbXBXaG9yekFjYyMAAAAAAAAAACNAdG9H6P0fpCNAWL2oZnRhiiNAMtKmTC+DezMAAAAAAAAAAAgZICYqLjY6RExVXmdwAAAAAAAAAQEAAAAAAAAADgAAAAAAAAAAAAAAAAAAAHk="
        metadata = build_metadata(self.asset_record(locationEnc=binary_location))
        parsed = ElementTree.fromstring(
            ElementTree.tostring(generate_xml(metadata), encoding="utf-8", xml_declaration=True)
        )
        self.assertEqual(parsed.findtext(f".//{{{exif_ns}}}GPSLatitude"), "18.82285")
        self.assertEqual(parsed.findtext(f".//{{{exif_ns}}}GPSLongitude"), "98.96340333333333")
        self.assertIsNotNone(parsed.find(f".//{{{exif_ns}}}GPSAltitude"))
        self.assertIsNone(parsed.find(f".//{{{exif_ns}}}GPSSpeed"))

        # Fixture from #1059 with alt: 0.0 and vertAcc: 0.0 at a location well above sea level
        xml_location = "PD94bWwgdmVyc2lvbj0iMS4wIiBlbmNvZGluZz0iVVRGLTgiIHN0YW5kYWxvbmU9InllcyI/Pgo8IURPQ1RZUEUgcGxpc3QgUFVCTElDICItLy9BcHBsZS8vRFREIFBMSVNUIDEuMC8vRU4iICJodHRwOi8vd3d3LmFwcGxlLmNvbS9EVERzL1Byb3BlcnR5TGlzdC0xLjAuZHRkIj4KPHBsaXN0IHZlcnNpb249IjEuMCI+Cgk8ZGljdD4KCQk8a2V5PnZlcnRBY2M8L2tleT4KCQk8cmVhbD4wLjA8L3JlYWw+CgoJCTxrZXk+YWx0PC9rZXk+CgkJPHJlYWw+MC4wPC9yZWFsPgoKCQk8a2V5Pmxvbjwva2V5PgoJCTxyZWFsPi0xMjIuODgxNTY2NjY2NjY2NjY8L3JlYWw+CgoJCTxrZXk+bGF0PC9rZXk+CgkJPHJlYWw+NTAuMDk0MTgzMzMzMzMzMzM8L3JlYWw+CgoJCTxrZXk+dGltZXN0YW1wPC9rZXk+CgkJPGRhdGU+MjAyMC0wMi0yOVQxODozNTo0OVo8L2RhdGU+CgoJPC9kaWN0Pgo8L3BsaXN0Pg=="
        metadata_xml = build_metadata(self.asset_record(locationEnc=xml_location))
        parsed_xml = ElementTree.fromstring(
            ElementTree.tostring(generate_xml(metadata_xml), encoding="utf-8", xml_declaration=True)
        )
        self.assertEqual(parsed_xml.findtext(f".//{{{exif_ns}}}GPSLatitude"), "50.09418333333333")
        self.assertEqual(
            parsed_xml.findtext(f".//{{{exif_ns}}}GPSLongitude"), "-122.88156666666666"
        )
        self.assertIsNone(parsed_xml.find(f".//{{{exif_ns}}}GPSAltitude"))
        self.assertIsNone(parsed_xml.find(f".//{{{exif_ns}}}GPSSpeed"))

    def test_characters_that_are_not_valid_in_xml_are_left_out(self) -> None:
        """A caption or keyword holding a control character must not make the whole
        sidecar unparseable: XML 1.0 cannot represent it, so it is dropped"""
        metadata = XMPMetadata(
            XMPToolkit="icloudpd test",
            Title="a\x0bb\x00c",
            Description="\x1f",
            Orientation=None,
            Make=None,
            DigitalSourceType=None,
            Keywords=["x\x1fy", "keep\tme"],
            GPSAltitude=None,
            GPSLatitude=None,
            GPSLongitude=None,
            GPSSpeed=None,
            GPSTimeStamp=None,
            CreateDate=None,
            Rating=None,
        )
        parsed = ElementTree.fromstring(
            ElementTree.tostring(generate_xml(metadata), encoding="utf-8", xml_declaration=True)
        )
        dc_ns = "http://purl.org/dc/elements/1.1/"
        rdf_ns = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
        self.assertEqual(parsed.findtext(f".//{{{dc_ns}}}title"), "abc")
        self.assertIsNone(parsed.find(f".//{{{dc_ns}}}description"))
        self.assertEqual(
            [element.text for element in parsed.iter(f"{{{rdf_ns}}}li")], ["xy", "keep\tme"]
        )

    def test_asset_without_location_has_no_gps_elements(self) -> None:
        metadata = build_metadata(self.asset_record())
        parsed = ElementTree.fromstring(
            ElementTree.tostring(generate_xml(metadata), encoding="utf-8", xml_declaration=True)
        )
        exif_ns = "http://ns.adobe.com/exif/1.0/"
        gps_elements = [el for el in parsed.iter() if el.tag.startswith(f"{{{exif_ns}}}GPS")]
        self.assertEqual(gps_elements, [])

    def test_creation_date_before_1970(self) -> None:
        # A scanned photo: fromtimestamp raises OSError for this date on Windows,
        # so the photo was left without a sidecar
        record: Dict[str, Dict[str, Any]] = {
            "fields": {
                "assetDate": {"value": -315619200000, "type": "TIMESTAMP"},
                "timeZoneOffset": {"value": 3600, "type": "INT64"},
            }
        }
        xml = ElementTree.fromstring(ElementTree.tostring(generate_xml(build_metadata(record))))
        self.assertEqual(xml.findtext(".//{*}CreateDate"), "1960-01-01T01:00:00+0100")

    def test_creation_date_out_of_range_is_left_out(self) -> None:
        # PhotoAsset also counts such an asset as having no creation date
        for value in (253402300800000, -62135596800001, 10**20, None):
            with self.subTest(value=value):
                record: Dict[str, Dict[str, Any]] = {
                    "fields": {
                        "captionEnc": {"value": "VGl0bGUgSGVyZQ==", "type": "ENCRYPTED_BYTES"},
                        "assetDate": {"value": value, "type": "TIMESTAMP"},
                    }
                }
                metadata = build_metadata(record)
                self.assertIsNone(metadata.CreateDate)
                self.assertEqual(metadata.Title, "Title Here")

    def test_sidecar_failure_does_not_stop_the_download(self) -> None:
        logger = logging.getLogger("test_xmp_sidecar")
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch(
                "icloudpd.xmp_sidecar.build_metadata", side_effect=RuntimeError("unexpected")
            ),
            self.assertLogs(logger, level="WARNING") as logs,
        ):
            download_path = os.path.join(directory, "IMG_0001.JPG")
            generate_xmp_file(
                logger, download_path, self.asset_record(), False, AssetVersionSize.ORIGINAL
            )
            self.assertFalse(os.path.exists(download_path + ".xmp"))
        self.assertIn("Could not write XMP sidecar", logs.output[0])
        self.assertIn("unexpected", logs.output[0])


class AdjustedOrientation(TestCase):
    """The adjusted file is already rotated, so its sidecar must not rotate it again (#1080)"""

    def test_orientation_only_in_the_original_sidecar(self) -> None:
        # same adjustments as in test_build_metadata: orientation 8
        asset_record: Dict[str, Dict[str, Any]] = {
            "fields": {
                "adjustmentSimpleDataEnc": {
                    "type": "ENCRYPTED_BYTES",
                    "value": "PU67DoIwFP2XMzemBRKxo5Mummiig3G4QJEaCqS9sBD+XRDjdnLeI5xhKogJeoSjwMYfjH1VDB3LKBE/7m4LrqATGUcCrbemYWLbNtDpJFC23hHfjA9fSgkMKz42ZbsUZ72ti1PvMuOhESX7nYIAdd0/g61SG7lRqZyFkFfG0cUMdhWlQFcTLzOz01F+vmKepeLdB3bzlwD9eE4f",
                },
                "assetDate": {"value": 1532951050176, "type": "TIMESTAMP"},
            },
        }
        media = mock.MagicMock(spec=PhotoAsset)
        media.created = datetime(2018, 7, 30, 11, 44, 10, tzinfo=UTC)
        media.filename = "IMG_0001.HEIC"
        media.item_type = AssetItemType.IMAGE
        media._asset_record = asset_record
        media.versions_with_raw_policy.return_value = {
            AssetVersionSize.ORIGINAL: AssetVersion(
                5, "https://example.invalid/original", "public.heic", ""
            ),
            AssetVersionSize.ADJUSTED: AssetVersion(
                5, "https://example.invalid/adjusted", "public.jpeg", ""
            ),
        }

        def write_media(*args: Any) -> bool:
            with open(args[4], "wb") as f:
                f.write(b"photo")
            return True

        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch("icloudpd.base.download.download_media", side_effect=write_media),
        ):
            download_builder(
                logging.getLogger("test_xmp_sidecar"),
                "none",
                directory,
                [AssetVersionSize.ORIGINAL, AssetVersionSize.ADJUSTED],
                False,
                False,
                False,
                True,
                LivePhotoVersionSize.ORIGINAL,
                False,
                FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX,
                True,
                lp_filename_concatinator,
                lambda item: item.filename,
                RawTreatmentPolicy.AS_IS,
                mock.MagicMock(),
                Counter(),
                media,
            )
            self.assertEqual(
                ["IMG_0001.HEIC", "IMG_0001.HEIC.xmp", "IMG_0001.JPG", "IMG_0001.JPG.xmp"],
                sorted(os.listdir(directory)),
            )
            original = ElementTree.parse(os.path.join(directory, "IMG_0001.HEIC.xmp"))
            adjusted = ElementTree.parse(os.path.join(directory, "IMG_0001.JPG.xmp"))

        orientation = ".//{http://ns.adobe.com/tiff/1.0/}Orientation"
        self.assertEqual("8", original.findtext(orientation))
        self.assertIsNone(adjusted.find(orientation))
        # the rest of the metadata is still there
        create_date = ".//{http://ns.adobe.com/xap/1.0/}CreateDate"
        self.assertEqual(original.findtext(create_date), adjusted.findtext(create_date))
