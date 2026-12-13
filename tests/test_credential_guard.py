import json
import logging
import os
import stat
import tempfile
import types
from typing import Any, cast
from unittest import TestCase, mock

import icloudpd.base
from icloudpd.base import warn_if_plaintext_keyring
from icloudpd.diagnostics import REDACTED, redact_sensitive, write_photo_error_dump
from pyicloud_ipd.utils import plaintext_keyring_backend_name

SIGNED_URL = (
    "https://cvws.icloud-content.com/B/AbCdEf/photo.jpg?o=signature-material&v=1&x=3&a=CAog-token"
)


def fake_backend(module: str, name: str) -> object:
    cls = type(name, (), {})
    cls.__module__ = module
    return cls()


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


class PlaintextKeyringBackendTestCase(TestCase):
    def test_plaintext_backends_are_detected(self) -> None:
        self.assertEqual(
            plaintext_keyring_backend_name(fake_backend("keyrings.alt.file", "PlaintextKeyring")),
            "PlaintextKeyring",
        )
        self.assertEqual(
            plaintext_keyring_backend_name(
                fake_backend("keyring.backends.file", "PlaintextKeyring")
            ),
            "PlaintextKeyring",
        )

    def test_system_and_encrypted_backends_are_not_flagged(self) -> None:
        for module, name in [
            ("keyring.backends.macOS", "Keyring"),
            ("keyring.backends.SecretService", "Keyring"),
            ("keyring.backends.kwallet", "DBusKeyring"),
            ("keyring.backends.Windows", "WinVaultKeyring"),
            ("keyrings.alt.file", "EncryptedKeyring"),
        ]:
            self.assertIsNone(plaintext_keyring_backend_name(fake_backend(module, name)))

    def test_chainer_backend_is_unwrapped(self) -> None:
        chainer = types.SimpleNamespace(
            backends=[
                fake_backend("keyring.backends.SecretService", "Keyring"),
                fake_backend("keyrings.alt.file", "PlaintextKeyring"),
            ]
        )
        self.assertEqual(plaintext_keyring_backend_name(chainer), "PlaintextKeyring")


class WarnIfPlaintextKeyringTestCase(TestCase):
    def setUp(self) -> None:
        icloudpd.base._plaintext_keyring_warned = False
        self.logger = logging.getLogger("test_credential_guard")

    def test_warns_once_for_plaintext_backend(self) -> None:
        with (
            mock.patch.object(
                icloudpd.base, "plaintext_keyring_backend_name", return_value="PlaintextKeyring"
            ),
            self.assertLogs(self.logger, level="WARNING") as logs,
        ):
            warn_if_plaintext_keyring(self.logger)
            warn_if_plaintext_keyring(self.logger)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("without encryption", logs.output[0])

    def test_no_warning_for_system_backend(self) -> None:
        with (
            mock.patch.object(icloudpd.base, "plaintext_keyring_backend_name", return_value=None),
            self.assertNoLogs(self.logger, level="WARNING"),
        ):
            warn_if_plaintext_keyring(self.logger)

    def test_backend_inspection_failure_is_ignored(self) -> None:
        with (
            mock.patch.object(
                icloudpd.base,
                "plaintext_keyring_backend_name",
                side_effect=RuntimeError("no backend"),
            ),
            self.assertNoLogs(self.logger, level="WARNING"),
        ):
            warn_if_plaintext_keyring(self.logger)
