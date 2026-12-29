"""A failed sign-in with the web UI is never repeated without a pause

It used to be: a refused password from the keyring was sent again and again, and so were requests
for a two-factor code after a lost connection. Only the calls to Apple, the keyring and the person
at the web UI are simulated; every wait of icloudpd gives that person a turn.
"""

import tempfile
from typing import Any, Callable, List
from unittest import TestCase, mock

from requests.exceptions import ChunkedEncodingError

from icloudpd.base import _process_all_users_once, create_logger
from icloudpd.cli import parse
from icloudpd.status import Status, StatusExchange
from pyicloud_ipd.exceptions import (
    PyiCloudAPIResponseException,
    PyiCloudConnectionErrorException,
    PyiCloudFailedLoginException,
    PyiCloudServiceUnavailableException,
)

RIGHT, OLD = "right-password", "old-password"
START = "press Start"  # instead of typing something, with --login-confirmation webui


class NobodyThere(BaseException):
    """icloudpd waits for input, and nobody gives it"""


def refusal(code: str, message: str = "Refused by Apple") -> PyiCloudFailedLoginException:
    body = f'{{"serviceErrors": [{{"code": "{code}", "message": "{message}"}}]}}'
    return PyiCloudFailedLoginException(
        "Invalid email/password combination.", PyiCloudAPIResponseException(body, "401")
    )


class SignInRetriesTestCase(TestCase):
    def setUp(self) -> None:
        self.exchange = StatusExchange()
        self.passwords: List[str] = []  # sent to Apple
        self.code_requests = 0
        self.keyring = OLD
        self.asked: List[tuple[Status, str | None]] = []  # what the web UI asked, and the error
        self.needs_code = False
        self.refused_with: Callable[[str], Exception | None] = lambda password: (
            None if password == RIGHT else refusal("-20101")
        )
        self.code_answers: List[Any] = []
        # what happens each time after a sign-in; without it the run ends there
        self.during_run: List[Callable[[Callable[[], str]], None]] = []

    def service(
        self, _domain: str, _user: str, password: Callable[[], str], *_: Any, **__: Any
    ) -> Any:
        given = password()
        if not given:
            raise PyiCloudFailedLoginException("Cannot log in: no password was provided")
        self.passwords.append(given)
        self.assertLess(len(self.passwords), 10, "the sign-in is repeated without a pause")
        error = self.refused_with(given)
        if error is not None:
            raise error

        def request_code() -> bool:
            self.code_requests += 1
            self.assertLess(self.code_requests, 10, "codes are requested without a pause")
            return True

        icloud = mock.Mock(requires_2fa=self.needs_code, requires_2sa=False)
        icloud.trigger_push_notification.side_effect = request_code
        icloud.validate_2fa_code.side_effect = lambda _code: self.answer_code()
        type(icloud).photos = mock.PropertyMock(
            side_effect=lambda: self.during_run.pop(0)(password)
        )
        return icloud

    def answer_code(self) -> bool:
        answer = self.code_answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return bool(answer)

    def run_once(self, *arguments: str, entered: List[str]) -> int:
        """One pass of watch mode; `entered` is what somebody types in the web UI, in order"""

        def person(_seconds: float) -> None:
            self.asked.append((self.exchange.get_status(), self.exchange.get_error()))
            if not entered:
                raise NobodyThere
            given = entered.pop(0)
            if given == START:
                self.assertTrue(self.exchange.confirm_login())
                return
            self.assertEqual(self.exchange.set_payload(given), bool(given))

        def save(_user: str, password: str) -> None:
            self.keyring = password

        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch("icloudpd.authentication.PyiCloudService", self.service),
            mock.patch("icloudpd.base.get_password_from_keyring", lambda _user: self.keyring),
            mock.patch("icloudpd.base.store_password_in_keyring", save),
            mock.patch("icloudpd.base.time.sleep", person),
            mock.patch("icloudpd.base.subprocess.call") as notify,
        ):
            config = parse(
                ["--username", "jdoe@example.com", "--directory", directory]
                + ([] if self.during_run else ["--auth-only"])
                + ["--notification-script", "notify.sh", "--watch-with-interval", "3600"]
                + list(arguments)
            )
            try:
                # like a real run; it also turns the logger on again, which an earlier test
                # with --only-print-filenames leaves disabled
                return _process_all_users_once(*config, create_logger(config[0]), self.exchange)
            finally:
                self.notifications = notify.call_count

    def test_refused_password_from_the_keyring_is_sent_once(self) -> None:
        providers = ["--password-provider", "keyring", "--password-provider", "webui"]
        self.assertEqual(self.run_once(*providers, entered=[RIGHT]), 0)
        self.assertEqual(self.passwords, [OLD, RIGHT])
        # the page says why it asks, and the keyring has the new password for the next time
        ((status, error),) = self.asked
        self.assertEqual(status, Status.NEED_PASSWORD)
        self.assertIn("Refused by Apple", str(error))
        self.assertEqual(self.keyring, RIGHT)

    def test_somebody_is_notified_once_about_the_refused_password(self) -> None:
        providers = ["--password-provider", "keyring", "--password-provider", "webui"]
        with self.assertRaises(NobodyThere):
            self.run_once(*providers, entered=[])
        self.assertEqual(self.passwords, [OLD])
        self.assertEqual(self.notifications, 1)

    def test_refused_password_parameter_is_sent_once(self) -> None:
        providers = ["--password", OLD, "--password-provider", "parameter"]
        providers += ["--password-provider", "webui"]
        self.run_once(*providers, entered=[RIGHT])
        self.assertEqual(self.passwords, [OLD, RIGHT])

    def test_wrong_password_in_the_web_ui_is_asked_again(self) -> None:
        providers = ["--password-provider", "keyring", "--password-provider", "webui"]
        self.run_once(*providers, entered=["typo", RIGHT])
        self.assertEqual(self.passwords, [OLD, "typo", RIGHT])
        self.assertEqual([status for status, _ in self.asked], [Status.NEED_PASSWORD] * 2)
        self.assertEqual(self.notifications, 1)

    def test_same_refused_password_in_two_places_is_sent_once(self) -> None:
        # an accepted --password is saved in the keyring too, so both are often the same
        providers = ["--password", OLD, "--password-provider", "parameter"]
        providers += ["--password-provider", "keyring", "--password-provider", "webui"]
        self.run_once(*providers, entered=[RIGHT])
        self.assertEqual(self.passwords, [OLD, RIGHT])
        self.assertEqual(self.notifications, 1)

    def test_nobody_is_notified_when_the_next_stored_password_is_right(self) -> None:
        providers = ["--password", RIGHT, "--password-provider", "keyring"]
        providers += ["--password-provider", "parameter", "--password-provider", "webui"]
        self.assertEqual(self.run_once(*providers, entered=[]), 0)
        self.assertEqual(self.passwords, [OLD, RIGHT])
        self.assertEqual((self.notifications, self.asked), (0, []))
        self.assertIsNone(self.exchange.get_error())

    def test_an_empty_form_keeps_waiting(self) -> None:
        self.assertEqual(self.run_once("--password-provider", "webui", entered=["", RIGHT]), 0)
        self.assertEqual(self.passwords, [RIGHT])

    def test_broken_answer_during_the_sign_in_ends_the_run(self) -> None:
        self.refused_with = lambda _password: ChunkedEncodingError("cut off")
        for providers in (["keyring"], ["keyring", "webui"]):
            with self.subTest(providers):
                self.passwords = []
                options = [option for name in providers for option in ("--password-provider", name)]
                self.run_once(*options, entered=[])
                self.assertEqual(self.passwords, [OLD])

    def test_wrong_password_in_the_console_is_asked_there_again(self) -> None:
        providers = ["--password-provider", "console", "--password-provider", "webui"]
        with mock.patch("icloudpd.base.getpass.getpass", side_effect=["typo", RIGHT]):
            self.run_once(*providers, entered=[])
        self.assertEqual(self.passwords, ["typo", RIGHT])
        self.assertEqual(self.asked, [])

    def test_another_refusal_ends_the_run(self) -> None:
        # e.g. a locked account: another password doesn't help, and neither does repeating it
        self.refused_with = lambda _password: refusal("-20209")
        providers = ["--password-provider", "keyring", "--password-provider", "webui"]
        with self.assertLogs("icloudpd", level="ERROR") as logs:
            self.run_once(*providers, entered=[])
        self.assertEqual(self.passwords, [OLD])
        self.assertIn("-20209", logs.output[0])

    def test_lost_connection_ends_the_run(self) -> None:
        self.refused_with = lambda _password: PyiCloudConnectionErrorException("no connection")
        self.run_once("--password-provider", "keyring", "--mfa-provider", "webui", entered=[])
        self.assertEqual(self.passwords, [OLD])

    def test_lost_connection_while_the_code_is_checked_asks_for_a_code_again(self) -> None:
        for error in (
            PyiCloudConnectionErrorException("no connection"),
            PyiCloudServiceUnavailableException("temporarily refused"),
            ChunkedEncodingError("cut off"),
            refusal("-1"),
        ):
            with self.subTest(type(error).__name__):
                self.setUp()
                self.keyring, self.needs_code = RIGHT, True
                self.code_answers = [error, True]
                options = ["--password-provider", "keyring", "--mfa-provider", "webui"]
                self.assertEqual(self.run_once(*options, entered=["111111", "222222"]), 0)
                self.assertEqual(self.code_requests, 2)
                self.assertEqual([status for status, _ in self.asked], [Status.NEED_MFA] * 2)
                self.assertIsNotNone(self.asked[1][1])
                # the person who entered the first code is there already
                self.assertEqual(self.notifications, 1)
                # nothing of it is left after the sign-in
                self.assertEqual(self.exchange.get_status(), Status.NO_INPUT_NEEDED)
                self.assertIsNone(self.exchange.get_error())

    def test_next_run_starts_clean(self) -> None:
        # whatever an earlier run left behind, also when it was interrupted
        self.keyring, self.needs_code, self.code_answers = RIGHT, True, [True]
        self.exchange.replace_status(Status.NO_INPUT_NEEDED, Status.CHECKING_MFA)
        self.assertTrue(self.exchange.set_error("an old error"))
        self.assertEqual(self.exchange.get_status(), Status.NEED_MFA)
        options = ["--password-provider", "keyring", "--mfa-provider", "webui"]
        self.run_once(*options, entered=["111111"])
        self.assertEqual(self.asked, [(Status.NEED_MFA, None)])
        self.assertEqual(self.code_requests, 1)
        self.assertEqual(self.notifications, 1)

    def test_every_expired_session_during_a_run_notifies(self) -> None:
        def expires_twice(password: Callable[[], str]) -> None:
            self.assertEqual(password(), RIGHT)
            self.assertEqual(password(), RIGHT)
            raise NobodyThere

        self.during_run = [expires_twice]
        with self.assertRaises(NobodyThere):
            self.run_once("--password-provider", "webui", entered=[RIGHT, RIGHT, RIGHT])
        self.assertEqual((len(self.asked), self.notifications), (3, 3))

    def test_question_long_after_the_last_input_notifies(self) -> None:
        def expires_and_disconnects(password: Callable[[], str]) -> None:
            self.assertEqual(password(), RIGHT)
            raise PyiCloudConnectionErrorException("no connection")

        def ends(_password: Callable[[], str]) -> None:
            raise NobodyThere

        self.during_run = [expires_and_disconnects, ends]
        with self.assertRaises(NobodyThere):
            self.run_once("--password-provider", "webui", entered=[RIGHT, RIGHT, RIGHT])
        self.assertEqual((len(self.asked), self.notifications), (3, 3))

    def test_password_refused_once_is_used_again_after_it_was_accepted(self) -> None:
        self.keyring = RIGHT
        self.refused_with = lambda _password: (
            refusal("-20101") if len(self.passwords) == 1 else None
        )

        def expires(password: Callable[[], str]) -> None:
            self.assertEqual(password(), RIGHT)
            raise NobodyThere

        self.during_run = [expires]
        providers = ["--password-provider", "keyring", "--password-provider", "webui"]
        with self.assertRaises(NobodyThere):
            self.run_once(*providers, entered=[RIGHT])
        self.assertEqual(len(self.asked), 1)

    def test_several_users_are_asked_separately(self) -> None:
        options = ["--password-provider", "keyring", "--password-provider", "webui"]
        options += ["--username", "other@example.com", "--directory", tempfile.gettempdir()]
        self.keyring = OLD
        self.refused_with = lambda _password: (
            refusal("-20209") if len(self.passwords) == 1 else None
        )
        self.assertEqual(self.run_once(*options, "--auth-only", entered=[]), 0)
        # the first one is locked; the second one signs in without its error
        self.assertEqual(len(self.passwords), 2)
        self.assertIsNone(self.exchange.get_error())

    def test_every_expired_session_during_a_run_asks_for_start(self) -> None:
        def expires_twice(password: Callable[[], str]) -> None:
            self.assertEqual(password(), RIGHT)
            self.assertEqual(password(), RIGHT)
            raise NobodyThere

        self.during_run = [expires_twice]
        options = ["--password-provider", "webui", "--login-confirmation", "webui"]
        with self.assertRaises(NobodyThere):
            self.run_once(*options, entered=[START, RIGHT] * 3)
        self.assertEqual(
            [status for status, _ in self.asked],
            [Status.NEED_LOGIN_CONFIRMATION, Status.NEED_PASSWORD] * 3,
        )
        self.assertEqual(self.notifications, 3)

    def test_refused_password_after_start_does_not_notify_again(self) -> None:
        options = ["--password-provider", "keyring", "--password-provider", "webui"]
        options += ["--login-confirmation", "webui"]
        self.assertEqual(self.run_once(*options, entered=[START, START, RIGHT]), 0)
        self.assertEqual(self.passwords, [OLD, RIGHT])
        # whoever pressed Start is still there, and sees why it is asked for again
        self.assertEqual(self.notifications, 1)
        self.assertEqual(self.asked[1][0], Status.NEED_LOGIN_CONFIRMATION)
        self.assertIn("Refused by Apple", str(self.asked[1][1]))

    def test_the_apple_id_is_masked_when_the_password_is_asked_again(self) -> None:
        self.refused_with = lambda password: (
            None if password == RIGHT else refusal("-20101", "jdoe@example.com is refused")
        )
        providers = ["--password-provider", "keyring", "--password-provider", "webui"]
        self.run_once(*providers, entered=["typo", RIGHT])
        self.assertEqual(len(self.asked), 2)
        for _, error in self.asked:
            self.assertIn("*** is refused", str(error))

    def test_the_web_ui_says_why_a_sign_in_ended_the_run(self) -> None:
        for error, reason in (
            (ChunkedEncodingError("cut off"), "interrupted during the sign-in: cut off"),
            (PyiCloudConnectionErrorException("no connection"), "no connection"),
            (refusal("-20209"), "Refused by Apple"),
        ):
            with self.subTest(type(error).__name__):
                self.setUp()
                self.refused_with = lambda _password, error=error: error  # type: ignore[misc]
                self.run_once("--password-provider", "keyring", entered=[])
                message = self.exchange.get_progress().photos_last_message
                self.assertTrue(message.startswith("Sync failed: "), message)
                self.assertIn(reason, message)
