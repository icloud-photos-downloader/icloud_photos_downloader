"""Two-factor code entered through the web UI (--mfa-provider webui)."""

import threading
import time
from unittest import TestCase, mock

from icloudpd.authentication import request_2fa_web
from icloudpd.logger import setup_logger
from icloudpd.status import Status, StatusExchange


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
