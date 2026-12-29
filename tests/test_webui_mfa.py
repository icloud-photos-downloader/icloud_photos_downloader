"""Two-factor code entered through the web UI (--mfa-provider webui)."""

import threading
import time
from unittest import TestCase, mock

from requests.exceptions import ConnectionError as RequestsConnectionError

from icloudpd.authentication import request_2fa_web
from icloudpd.logger import setup_logger
from icloudpd.status import Status, StatusExchange
from pyicloud_ipd.exceptions import (
    PyiCloudConnectionErrorException,
    PyiCloudServiceUnavailableException,
)


def _icloud(code_is_valid: bool) -> mock.Mock:
    icloud = mock.Mock()
    icloud.trigger_push_notification.return_value = True
    icloud.validate_2fa_code.return_value = code_is_valid
    return icloud


class WebUIMfaTestCase(TestCase):
    def _start(
        self, icloud: mock.Mock, status_exchange: StatusExchange
    ) -> tuple[threading.Thread, list[BaseException]]:
        errors: list[BaseException] = []

        def run() -> None:
            try:
                request_2fa_web(icloud, setup_logger(), status_exchange)
            except BaseException as error:
                errors.append(error)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self._wait_for_status(status_exchange, Status.NEED_MFA)
        return thread, errors

    def _wait_for_status(self, status_exchange: StatusExchange, status: Status) -> None:
        deadline = time.monotonic() + 5
        while status_exchange.get_status() != status:
            if time.monotonic() > deadline:
                self.fail(f"status is {status_exchange.get_status()}, expected {status}")
            time.sleep(0.01)

    def test_valid_code_returns(self) -> None:
        icloud = _icloud(code_is_valid=True)
        status_exchange = StatusExchange()
        thread, errors = self._start(icloud, status_exchange)

        self.assertTrue(status_exchange.set_payload("123456"))
        thread.join(timeout=5)

        self.assertFalse(thread.is_alive(), "request_2fa_web did not return")
        self.assertEqual(errors, [])
        self.assertEqual(status_exchange.get_status(), Status.NO_INPUT_NEEDED)
        icloud.validate_2fa_code.assert_called_once_with("123456")

    def test_invalid_code_asks_again(self) -> None:
        icloud = _icloud(code_is_valid=False)
        status_exchange = StatusExchange()
        thread, errors = self._start(icloud, status_exchange)

        self.assertTrue(status_exchange.set_payload("000000"))
        self._wait_for_status(status_exchange, Status.NEED_MFA)

        self.assertTrue(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(
            status_exchange.get_error(), "Failed to verify two-factor authentication code"
        )

        icloud.validate_2fa_code.return_value = True
        self.assertTrue(status_exchange.set_payload("123456"))
        thread.join(timeout=5)

        self.assertFalse(thread.is_alive(), "request_2fa_web did not return")
        self.assertEqual(errors, [])
        self.assertEqual(status_exchange.get_status(), Status.NO_INPUT_NEEDED)


class WebUIResendCodeTestCase(WebUIMfaTestCase):
    def test_a_new_code_is_requested_once_per_press(self) -> None:
        icloud = _icloud(code_is_valid=True)
        status_exchange = StatusExchange()
        thread, errors = self._start(icloud, status_exchange)
        self.assertEqual(icloud.trigger_push_notification.call_count, 1)  # the first code

        self.assertEqual(status_exchange.request_resend(now=100.0), "requested")
        deadline = time.monotonic() + 5
        while icloud.trigger_push_notification.call_count < 2:
            if time.monotonic() > deadline:
                self.fail("the new code was not requested")
            time.sleep(0.01)
        time.sleep(1.2)  # one more turn of the loop: nothing is sent without a new request
        self.assertEqual(icloud.trigger_push_notification.call_count, 2)

        self.assertTrue(status_exchange.set_payload("123456"))
        thread.join(timeout=5)
        self.assertEqual(errors, [])

    def test_the_wait_between_requests(self) -> None:
        status_exchange = StatusExchange()
        status_exchange.replace_status(Status.NO_INPUT_NEEDED, Status.NEED_MFA)
        self.assertEqual(status_exchange.request_resend(now=100.0), "requested")
        self.assertEqual(status_exchange.request_resend(now=110.0), "wait")
        self.assertEqual(status_exchange.request_resend(now=131.0), "requested")

    def test_no_request_when_no_code_is_wanted(self) -> None:
        status_exchange = StatusExchange()
        self.assertEqual(status_exchange.request_resend(), "not_needed")
        self.assertFalse(status_exchange.take_resend())

    def test_the_request_survives_a_wrong_code(self) -> None:
        icloud = _icloud(code_is_valid=False)
        status_exchange = StatusExchange()
        thread, errors = self._start(icloud, status_exchange)
        self.assertTrue(status_exchange.set_payload("000000"))
        self._wait_for_status(status_exchange, Status.NEED_MFA)
        self.assertEqual(status_exchange.request_resend(now=100.0), "requested")
        deadline = time.monotonic() + 5
        while icloud.trigger_push_notification.call_count < 2:
            if time.monotonic() > deadline:
                self.fail("the new code was not requested")
            time.sleep(0.01)
        icloud.validate_2fa_code.return_value = True
        self.assertTrue(status_exchange.set_payload("123456"))
        thread.join(timeout=5)
        self.assertEqual(errors, [])

    def test_a_failing_request_for_a_new_code_does_not_end_the_sign_in(self) -> None:
        # a dropped connection or a 503 after the press: the page keeps waiting
        for failure in (
            PyiCloudServiceUnavailableException(
                "Apple iCloud is temporary refusing to serve icloudpd"
            ),
            PyiCloudConnectionErrorException("Cannot connect to Apple iCloud service"),
            RequestsConnectionError("down"),
        ):
            with self.subTest(failure=type(failure).__name__):
                icloud = _icloud(code_is_valid=True)
                status_exchange = StatusExchange()
                thread, errors = self._start(icloud, status_exchange)
                icloud.trigger_push_notification.side_effect = failure
                self.assertEqual(status_exchange.request_resend(now=100.0), "requested")
                deadline = time.monotonic() + 5
                while icloud.trigger_push_notification.call_count < 2:
                    if time.monotonic() > deadline:
                        self.fail("the new code was not requested")
                    time.sleep(0.01)
                time.sleep(1.2)
                self.assertTrue(thread.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(status_exchange.get_status(), Status.NEED_MFA)

                self.assertTrue(status_exchange.set_payload("123456"))
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])

    def test_a_code_entered_before_the_loop_looks_cancels_the_request(self) -> None:
        status_exchange = StatusExchange()
        status_exchange.replace_status(Status.NO_INPUT_NEEDED, Status.NEED_MFA)
        self.assertEqual(status_exchange.request_resend(now=100.0), "requested")
        self.assertTrue(status_exchange.set_payload("123456"))
        self.assertFalse(status_exchange.take_resend())
