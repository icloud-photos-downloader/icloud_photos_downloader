"""Sign-in prompts when nobody can answer them, e.g. in cron or a detached container"""

import tempfile
from pathlib import Path
from unittest import TestCase, mock

from tests import helpers

CASSETTES = Path(__file__).parent / "vcr_cassettes"


class ConsoleWithoutInputTestCase(TestCase):
    def run_without_input(self, cassette: str, *options: str) -> helpers.TestResult:
        with tempfile.TemporaryDirectory() as cookie_directory:
            return helpers.run_cassette(
                str(CASSETTES / cassette),
                [
                    "--username",
                    "jdoe@gmail.com",
                    "--auth-only",
                    "--cookie-directory",
                    cookie_directory,
                    *options,
                ],
                input="",
            )

    def test_code(self) -> None:
        for cassette in ("2fa_flow_valid_code.yml", "2sa_flow_valid_code.yml"):
            with self.subTest(cassette):
                result = self.run_without_input(cassette, "--password", "password1")
                self.assertIsNone(result.exception)
                self.assertIn("No code was entered", result.output)
                self.assertEqual(result.exit_code, 1)

    def test_password(self) -> None:
        with mock.patch("getpass.getpass", side_effect=EOFError):
            result = self.run_without_input(
                "2fa_flow_valid_code.yml", "--password-provider", "console"
            )
        self.assertIsNone(result.exception)
        self.assertIn("no password was provided", result.output)
        self.assertEqual(result.exit_code, 1)
