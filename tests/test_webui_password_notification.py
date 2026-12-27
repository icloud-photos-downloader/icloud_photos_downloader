"""Notification when the web UI waits for the password (--password-provider webui)."""

from functools import partial
from typing import Any, Callable
from unittest import TestCase, mock

from icloudpd.authentication import authenticator, request_login_confirmation_web
from icloudpd.base import (
    _process_all_users_once,
    get_password_from_webui,
    notificator_builder,
    update_password_status_in_webui,
)
from icloudpd.cli import parse
from icloudpd.logger import setup_logger
from icloudpd.mfa_provider import MFAProvider
from icloudpd.password_provider import PasswordProvider
from icloudpd.status import Status, StatusExchange


class WebUIPasswordNotificationTestCase(TestCase):
    def _read_password(self, status_exchange: StatusExchange, notificator: mock.Mock) -> None:
        with mock.patch("icloudpd.base.time.sleep") as sleep:
            # the password only arrives once the reader is in its wait
            sleep.side_effect = lambda _: status_exchange.set_payload("password1")
            password = get_password_from_webui(setup_logger(), status_exchange, notificator, "jdoe")
        self.assertEqual(password, "password1")

    def test_notifies_while_waiting_for_password(self) -> None:
        status_exchange = StatusExchange()
        statuses: list[Status] = []
        notificator = mock.Mock(side_effect=lambda: statuses.append(status_exchange.get_status()))
        self._read_password(status_exchange, notificator)
        self.assertEqual(statuses, [Status.NEED_PASSWORD])

    def test_wrong_password_does_not_notify_again(self) -> None:
        status_exchange = StatusExchange()
        notificator = mock.Mock()
        self._read_password(status_exchange, notificator)
        self.assertTrue(status_exchange.set_error("Invalid email/password combination."))
        self._read_password(status_exchange, notificator)
        notificator.assert_called_once_with()

    def test_later_sign_in_notifies_again(self) -> None:
        status_exchange = StatusExchange()
        notificator = mock.Mock()
        for _ in range(2):
            self._read_password(status_exchange, notificator)
            update_password_status_in_webui(status_exchange, "jdoe", "password1")
        self.assertEqual(notificator.call_count, 2)

    def test_no_notification_when_not_waiting(self) -> None:
        status_exchange = StatusExchange()
        status_exchange.replace_status(Status.NO_INPUT_NEEDED, Status.NEED_MFA)
        notificator = mock.Mock()
        self.assertIsNone(
            get_password_from_webui(setup_logger(), status_exchange, notificator, "jdoe")
        )
        notificator.assert_not_called()


class MfaNotificationTestCase(TestCase):
    """The notification for the code, after the password came from a provider"""

    def _sign_in(self, password_provider: str, mfa_provider: MFAProvider) -> mock.Mock:
        def service(
            _domain: str, _user: str, password: Callable[[], str], *_: Any, **__: Any
        ) -> Any:
            password()
            return mock.Mock(requires_2fa=True)

        notificator = mock.Mock()
        with (
            mock.patch("icloudpd.authentication.PyiCloudService", side_effect=service),
            mock.patch("icloudpd.authentication.request_2fa"),
            mock.patch("icloudpd.authentication.request_2fa_web"),
        ):
            authenticator(
                setup_logger(),
                "com",
                {password_provider: (lambda _: "password1", lambda _u, _p: None)},
                mfa_provider,
                StatusExchange(),
                "jdoe",
                notificator,
            )
        return notificator

    def test_password_and_code_in_webui_do_not_notify_twice(self) -> None:
        self._sign_in("webui", MFAProvider.WEBUI).assert_not_called()

    def test_code_in_console_notifies(self) -> None:
        self._sign_in("webui", MFAProvider.CONSOLE).assert_called_once_with()

    def test_password_from_elsewhere_notifies(self) -> None:
        self._sign_in("parameter", MFAProvider.WEBUI).assert_called_once_with()


class SignInFromCommandLineTestCase(TestCase):
    """The options of a real command line, up to the sign-in"""

    def test_email_is_sent_before_the_password_is_entered(self) -> None:
        global_config, user_configs = parse(
            [
                "--password-provider",
                "webui",
                "--mfa-provider",
                "webui",
                "--webui-url",
                "http://nas.local:8080",
                "--username",
                "jdoe@example.com",
                "--notification-email",
                "jdoe@example.com",
                "--auth-only",
            ]
        )
        status_exchange = StatusExchange()
        emails_before_password: list[str] = []

        def sign_in(*args: Any) -> int:
            reader, _ = args[4][PasswordProvider.WEBUI]
            self.assertEqual(reader("jdoe@example.com"), "password1")
            return 0

        with (
            mock.patch("icloudpd.base.core_single_run", side_effect=sign_in),
            mock.patch("smtplib.SMTP") as smtp,
            mock.patch("icloudpd.base.time.sleep") as sleep,
        ):

            def enter_password(_seconds: float) -> None:
                emails_before_password.extend(
                    call.args[2] for call in smtp().sendmail.call_args_list
                )
                status_exchange.set_payload("password1")

            sleep.side_effect = enter_password
            _process_all_users_once(global_config, user_configs, setup_logger(), status_exchange)

        self.assertEqual(len(emails_before_password), 1)
        self.assertIn("Password needed", emails_before_password[0])
        self.assertTrue(emails_before_password[0].endswith("\n\nhttp://nas.local:8080"))

    def test_password_after_login_confirmation_does_not_notify_twice(self) -> None:
        """Whoever pressed Start gets the form for the password in the same place"""
        global_config, user_configs = parse(
            ["--password-provider", "webui", "--login-confirmation", "webui"]
            + ["--username", "jdoe@example.com", "--notification-email", "jdoe@example.com"]
            + ["--auth-only"]
        )
        status_exchange = StatusExchange()
        waited_for: list[Status] = []

        def service(
            _domain: str, _user: str, password: Callable[[], str], *_: Any, **__: Any
        ) -> Any:
            self.assertEqual(password(), "password1")
            return mock.Mock(requires_2fa=False, requires_2sa=False)

        def answer(_seconds: float) -> None:
            waited_for.append(status_exchange.get_status())
            if not status_exchange.confirm_login():
                status_exchange.set_payload("password1")

        with (
            mock.patch("icloudpd.authentication.PyiCloudService", side_effect=service),
            mock.patch("smtplib.SMTP") as smtp,
            mock.patch("icloudpd.base.time.sleep", side_effect=answer),
        ):
            _process_all_users_once(global_config, user_configs, setup_logger(), status_exchange)

        self.assertEqual(waited_for, [Status.NEED_LOGIN_CONFIRMATION, Status.NEED_PASSWORD])
        smtp().sendmail.assert_called_once()
        email = smtp().sendmail.call_args.args[2]
        self.assertIn("Subject: icloud_photos_downloader: Sign-in confirmation needed\n", email)

    def test_login_confirmation_after_an_error_does_not_notify_again(self) -> None:
        status_exchange = StatusExchange()
        status_exchange.replace_status(Status.NO_INPUT_NEEDED, Status.CHECKING_PASSWORD)
        status_exchange.set_error("Invalid email/password combination.")
        notificator = mock.Mock()
        with mock.patch(
            "icloudpd.authentication.time.sleep",
            side_effect=lambda _: status_exchange.confirm_login(),
        ):
            request_login_confirmation_web(setup_logger(), status_exchange, "jdoe", notificator)
        notificator.assert_not_called()
        self.assertEqual(status_exchange.get_status(), Status.NO_INPUT_NEEDED)


class NotificationTextTestCase(TestCase):
    def _email(self, **kwargs: Any) -> str:
        notify = partial(
            notificator_builder,
            setup_logger(),
            "jdoe@example.com",
            None,
            None,
            "localhost",
            25,
            True,
            "jdoe@example.com",
            None,
            None,
        )
        with mock.patch("smtplib.SMTP") as smtp:
            notify(**kwargs)
            smtp().sendmail.assert_called_once()
            return str(smtp().sendmail.call_args.args[2])

    def test_password_needed(self) -> None:
        email = self._email(webui=True, password_needed=True)
        self.assertIn("Subject: icloud_photos_downloader: Password needed\n", email)
        self.assertIn("needs the iCloud password of jdoe@example.com.\n", email)
        self.assertNotIn("run the script manually", email)

    def test_login_confirmation_needed(self) -> None:
        email = self._email(webui=True, confirmation_needed=True, webui_url="http://nas.local:8080")
        self.assertIn("Subject: icloud_photos_downloader: Sign-in confirmation needed\n", email)
        self.assertIn("needs to sign in to iCloud as jdoe@example.com.\n", email)
        self.assertIn("press Start in the web UI", email)
        self.assertNotIn("has expired", email)
        self.assertTrue(email.endswith("\n\nhttp://nas.local:8080"))

    def test_code_in_webui(self) -> None:
        email = self._email(webui=True)
        self.assertIn("Two step authentication has expired\n", email)
        self.assertIn("code in the web UI.", email)
        self.assertNotIn("run the script manually", email)

    def test_code_in_console(self) -> None:
        self.assertIn("run the script manually", self._email())

    def test_two_step_code_is_asked_in_the_terminal(self) -> None:
        """2SA has no form in the web UI, so --mfa-provider webui doesn't change its email"""
        global_config, user_configs = parse(
            ["--mfa-provider", "webui", "--webui-url", "http://nas.local:8080"]
            + ["--username", "jdoe@example.com"]
            + ["--password", "password1", "--notification-email", "jdoe@example.com"]
            + ["--auth-only"]
        )
        emails: list[str] = []

        def request_code(*_: Any) -> None:
            emails.extend(call.args[2] for call in smtp().sendmail.call_args_list)

        with (
            mock.patch(
                "icloudpd.authentication.PyiCloudService",
                return_value=mock.Mock(requires_2fa=False, requires_2sa=True),
            ),
            mock.patch("icloudpd.authentication.request_2sa", side_effect=request_code) as request,
            mock.patch("smtplib.SMTP") as smtp,
        ):
            _process_all_users_once(global_config, user_configs, setup_logger(), StatusExchange())

        request.assert_called_once()
        self.assertEqual(len(emails), 1)
        self.assertIn("run the script manually", emails[0])
        self.assertNotIn("web UI", emails[0])
        self.assertNotIn("nas.local", emails[0])

    def test_webui_url_is_on_its_own_line(self) -> None:
        for password_needed in (True, False):
            with self.subTest(password_needed=password_needed):
                email = self._email(
                    webui=True,
                    password_needed=password_needed,
                    webui_url=" https://photos.example.com/ ",
                )
                self.assertTrue(email.endswith(".\n\nhttps://photos.example.com/"))

    def test_no_link_when_the_code_is_asked_in_the_terminal(self) -> None:
        self.assertNotIn("nas.local", self._email(webui_url="http://nas.local:8080"))

    def test_no_webui_url(self) -> None:
        for url in (None, "", " "):
            with self.subTest(url=url):
                self.assertTrue(self._email(webui=True, webui_url=url).endswith("web UI."))

    def test_failed_notification_does_not_stop_the_sign_in(self) -> None:
        with mock.patch("smtplib.SMTP", side_effect=OSError("refused")):
            notificator_builder(
                setup_logger(), "jdoe", None, None, "localhost", 25, True, "a@example.com",
                None, None, webui=True, password_needed=True,
            )  # fmt: skip
