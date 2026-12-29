"""The web UI says why a run failed while icloudpd waits for the next one"""

import logging
import os
import tempfile
from typing import NoReturn
from unittest import TestCase, mock

from icloudpd.base import run_with_configs
from icloudpd.cli import parse
from icloudpd.server import create_app
from icloudpd.status import StatusExchange
from tests.helpers import path_from_project_root, run_with_cassette

CASSETTES = os.path.join(path_from_project_root(__file__), "vcr_cassettes")
REFUSED = "Sync failed: Apple iCloud is temporary refusing to serve icloudpd"
DOWNLOADED = "All photos and videos have been downloaded"


class WebUIFailedRunTestCase(TestCase):
    def _page_while_waiting(self, cassette: str, options: list[str]) -> str:
        """The status page during the wait after a failed run, which follows a successful one"""
        status_exchange = StatusExchange()
        progress = status_exchange.get_progress()
        progress.photos_last_message = DOWNLOADED
        # left behind when a download is interrupted halfway
        progress.photos_count = 10
        progress.photos_counter = 3
        client = create_app(logging.getLogger("test"), status_exchange).test_client()
        pages: list[str] = []

        def look_and_stop(_seconds: float) -> NoReturn:
            pages.append(client.get("/status").get_data(as_text=True))
            raise KeyboardInterrupt

        with tempfile.TemporaryDirectory() as directory:
            global_config, user_configs = parse(
                [
                    "--watch-with-interval",
                    "86400",
                    "--no-progress-bar",
                    *options,
                    "--directory",
                    directory,
                    "--cookie-directory",
                    os.path.join(directory, "cookie"),
                    "--username",
                    "jdoe@gmail.com",
                    "--password",
                    "password1",
                ]
            )
            with (
                mock.patch("icloudpd.base.StatusExchange", return_value=status_exchange),
                mock.patch("icloudpd.base.serve_app"),
                mock.patch("icloudpd.authentication.request_login_confirmation_web"),
                mock.patch("icloudpd.base.time.sleep", side_effect=look_and_stop),
                self.assertRaises(KeyboardInterrupt),
            ):
                run_with_cassette(
                    os.path.join(CASSETTES, cassette),
                    lambda _: run_with_configs(global_config, user_configs),
                    None,
                )
        self.assertEqual(len(pages), 1)
        return pages[0]

    def test_apple_refuses_to_serve(self) -> None:
        for options in (
            ["--mfa-provider", "webui"],
            ["--mfa-provider", "webui", "--login-confirmation", "webui"],
        ):
            with self.subTest(options=options):
                page = self._page_while_waiting("failed_auth_503.yml", options)
                self.assertIn(REFUSED, page)
                self.assertNotIn(DOWNLOADED, page)
                self.assertNotIn("3 / 10", page)
                self.assertIn("Waiting for next iteration", page)

    def test_wrong_password(self) -> None:
        page = self._page_while_waiting("failed_auth.yml", ["--mfa-provider", "webui"])
        self.assertIn("Sync failed: Invalid email/password combination.", page)
        self.assertNotIn(DOWNLOADED, page)

    def test_wrong_code_in_console(self) -> None:
        with mock.patch("builtins.input", return_value="901431"):
            page = self._page_while_waiting(
                "2fa_flow_invalid_code.yml", ["--login-confirmation", "webui"]
            )
        self.assertIn("Sync failed: Failed to verify two-factor authentication code", page)
        self.assertNotIn(DOWNLOADED, page)
