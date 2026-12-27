"""--log-level error still says why a run ended"""

import tempfile
from pathlib import Path
from unittest import TestCase

from tests.helpers import run_cassette

CASSETTES = Path(__file__).parent / "vcr_cassettes"


class LogLevelErrorTestCase(TestCase):
    def test_the_reason_is_logged(self) -> None:
        for cassette, reason in (
            ("failed_auth_503.yml", "Apple iCloud is temporary refusing to serve icloudpd"),
            ("2fa_flow_invalid_code.yml", "Failed to verify two-factor authentication code"),
        ):
            with self.subTest(cassette), tempfile.TemporaryDirectory() as cookie_directory:
                result = run_cassette(
                    str(CASSETTES / cassette),
                    [
                        "--username",
                        "jdoe@gmail.com",
                        "--password",
                        "password1",
                        "--auth-only",
                        "--cookie-directory",
                        cookie_directory,
                        "--log-level",
                        "error",
                    ],
                    input="901431\n",
                )
                self.assertIn(reason, result.output)
                self.assertEqual(result.exit_code, 1)
