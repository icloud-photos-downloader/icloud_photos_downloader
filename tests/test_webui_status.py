import logging
from unittest import TestCase

from icloudpd.cli import parse
from icloudpd.server import create_app, without_secrets
from icloudpd.status import StatusExchange


class WebUIStatusTestCase(TestCase):
    def test_status_page_hides_passwords(self) -> None:
        global_config, user_configs = parse(
            [
                "--password-provider",
                "parameter",
                "-d",
                "photos",
                "--username",
                "user@example.com",
                "--password",
                "icloud-secret-1",
                "--smtp-username",
                "mail@example.com",
                "--smtp-password",
                "smtp-secret-2",
            ]
        )
        status_exchange = StatusExchange()
        status_exchange.set_global_config(global_config)
        status_exchange.set_user_configs(user_configs)

        app = create_app(logging.getLogger("test"), status_exchange)
        response = app.test_client().get("/status")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("user@example.com", page)
        self.assertIn("mail@example.com", page)
        self.assertIn("password_providers", page)
        self.assertNotIn("icloud-secret-1", page)
        self.assertNotIn("smtp-secret-2", page)

    def test_without_secrets(self) -> None:
        self.assertEqual(
            without_secrets(
                {
                    "username": "u",
                    "password": "p",
                    "smtp_password": "s",
                    "password_providers": ["parameter"],
                }
            ),
            {"username": "u", "password_providers": ["parameter"]},
        )

    def test_progress_without_a_photo_count(self) -> None:
        """With --until-found there is no count, but the run goes on and can be cancelled"""
        status_exchange = StatusExchange()
        client = create_app(logging.getLogger("test"), status_exchange).test_client()

        def page() -> str:
            return client.get("/status").get_data(as_text=True)

        self.assertNotIn("Last Message", page())  # nothing has run yet

        progress = status_exchange.get_progress()
        progress.photos_last_message = "All photos and videos have been downloaded"
        self.assertIn(progress.photos_last_message, page())
        self.assertNotIn("/cancel", page())

        progress.photos_counter = 3  # the next run
        self.assertNotIn(progress.photos_last_message, page())
        self.assertIn("Photos checked", page())
        self.assertIn("/cancel", page())
