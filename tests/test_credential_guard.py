import json
import os
import stat
import tempfile
from typing import Any, cast
from unittest import TestCase, mock, skipUnless

from icloudpd.diagnostics import REDACTED, redact_sensitive, write_photo_error_dump

SIGNED_URL = (
    "https://cvws.icloud-content.com/B/AbCdEf/photo.jpg?o=signature-material&v=1&x=3&a=CAog-token"
)


class RedactSensitiveTestCase(TestCase):
    def test_signed_download_url_is_redacted(self) -> None:
        record: dict[str, Any] = {
            "recordName": "AY6c+BsE0jjaXx9tmVGJM1D2VcEO",
            "fields": {
                "resOriginalRes": {
                    "value": {"downloadURL": SIGNED_URL, "size": 12345},
                    "type": "ASSETID",
                },
                "resOriginalWidth": {"value": 4032, "type": "INT64"},
            },
        }
        redacted = cast("dict[str, Any]", redact_sensitive(record))
        value = cast("dict[str, Any]", redacted["fields"]["resOriginalRes"]["value"])
        self.assertEqual(value["downloadURL"], REDACTED)
        self.assertNotIn("signature-material", json.dumps(redacted))
        # the shape a maintainer needs for debugging is kept
        self.assertEqual(redacted["recordName"], record["recordName"])
        self.assertEqual(value["size"], 12345)
        self.assertEqual(redacted["fields"]["resOriginalWidth"]["value"], 4032)
        # the input record is not mutated
        self.assertEqual(record["fields"]["resOriginalRes"]["value"]["downloadURL"], SIGNED_URL)

    def test_url_values_are_redacted_wherever_they_appear(self) -> None:
        redacted = cast(
            "dict[str, Any]", redact_sensitive({"nested": [{"link": SIGNED_URL}, "plain text"]})
        )
        self.assertEqual(
            redacted["nested"][0]["link"], f"https://cvws.icloud-content.com/{REDACTED}"
        )
        self.assertEqual(redacted["nested"][1], "plain text")

    def test_credential_keys_are_redacted(self) -> None:
        redacted = cast(
            "dict[str, Any]",
            redact_sensitive(
                {"dsWebAuthToken": "abc", "trustToken": "def", "filenameEnc": "aGVsbG8="}
            ),
        )
        self.assertEqual(redacted["dsWebAuthToken"], REDACTED)
        self.assertEqual(redacted["trustToken"], REDACTED)
        self.assertEqual(redacted["filenameEnc"], "aGVsbG8=")

    def test_wrapping_key_and_location_are_redacted(self) -> None:
        redacted = cast(
            "dict[str, Any]",
            redact_sensitive(
                {
                    "wrappingKey": "a2V5LW1hdGVyaWFs",
                    "locationEnc": "eyJsYXQiOjEuMH0=",
                    "locationV2Enc": "eyJsYXQiOjIuMH0=",
                    "locationLatitude": 22.3193,
                    "locationLongitude": 114.1694,
                    # exact-key matching must not hide unrelated fields
                    # that merely contain "key" or "location"
                    "sortKey": "2026-12-15",
                    "locationName": "Hong Kong",
                }
            ),
        )
        self.assertEqual(redacted["wrappingKey"], REDACTED)
        self.assertEqual(redacted["locationEnc"], REDACTED)
        self.assertEqual(redacted["locationV2Enc"], REDACTED)
        self.assertEqual(redacted["locationLatitude"], REDACTED)
        self.assertEqual(redacted["locationLongitude"], REDACTED)
        self.assertEqual(redacted["sortKey"], "2026-12-15")
        self.assertEqual(redacted["locationName"], "Hong Kong")


class WritePhotoErrorDumpTestCase(TestCase):
    def test_dump_is_redacted_and_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "icloudpd-photo-error.json")
            # a pre-existing world-readable file is tightened, not kept
            with open(path, "w", encoding="utf8") as existing:
                existing.write("{}")
            os.chmod(path, 0o644)

            write_photo_error_dump(
                path,
                {"fields": {"resOriginalRes": {"value": {"downloadURL": SIGNED_URL}}}},
                {"recordName": "F2A23C38-0020-42FE-A273-2923ADE3CAED"},
            )

            with open(path, encoding="utf8") as dump:
                contents = dump.read()
            self.assertNotIn("signature-material", contents)
            self.assertEqual(
                json.loads(contents)["asset_record"]["recordName"],
                "F2A23C38-0020-42FE-A273-2923ADE3CAED",
            )
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    @skipUnless(os.name == "posix", "fchmod is only attempted on POSIX")
    def test_dump_is_written_when_fchmod_fails(self) -> None:
        # e.g. an SMB/NAS share where the file can be written but its
        # permissions cannot be tightened: the dump must still be written
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "icloudpd-photo-error.json")
            with mock.patch("icloudpd.diagnostics.os.fchmod", side_effect=OSError("nope")):
                write_photo_error_dump(path, {"recordName": "master"}, {"recordName": "asset"})
            with open(path, encoding="utf8") as dump:
                contents = json.load(dump)
            self.assertEqual(contents["master_record"]["recordName"], "master")
            self.assertEqual(contents["asset_record"]["recordName"], "asset")
