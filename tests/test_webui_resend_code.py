"""The "Send a new code" button of the two-factor page of the web UI."""

import logging
from unittest import TestCase

from icloudpd.server import create_app
from icloudpd.status import Status, StatusExchange


class ResendCodeRouteTestCase(TestCase):
    def _client(self, status: Status) -> tuple[StatusExchange, object]:
        exchange = StatusExchange()
        if status != Status.NO_INPUT_NEEDED:
            exchange.replace_status(Status.NO_INPUT_NEEDED, status)
        return exchange, create_app(logging.getLogger("test"), exchange).test_client()

    def test_the_code_page_has_the_button(self) -> None:
        exchange, client = self._client(Status.NEED_MFA)
        exchange.set_current_user("someone@example.com")
        page = client.get("/status").get_data(as_text=True)  # type: ignore[attr-defined]
        self.assertIn('hx-post="/code/resend"', page)
        self.assertIn("Send a new code", page)

    def test_pressing_it_asks_for_a_new_code(self) -> None:
        exchange, client = self._client(Status.NEED_MFA)
        answer = client.post("/code/resend")  # type: ignore[attr-defined]
        self.assertEqual(answer.status_code, 200)
        self.assertIn("A new code was requested", answer.get_data(as_text=True))
        self.assertTrue(exchange.take_resend())

    def test_pressing_it_twice_in_a_row_waits(self) -> None:
        exchange, client = self._client(Status.NEED_MFA)
        client.post("/code/resend")  # type: ignore[attr-defined]
        exchange.take_resend()
        answer = client.post("/code/resend")  # type: ignore[attr-defined]
        self.assertIn("Wait about 30 seconds", answer.get_data(as_text=True))
        self.assertFalse(exchange.take_resend())

    def test_nothing_to_do_when_no_code_is_needed(self) -> None:
        exchange, client = self._client(Status.NO_INPUT_NEEDED)
        answer = client.post("/code/resend")  # type: ignore[attr-defined]
        self.assertIn("No code is needed", answer.get_data(as_text=True))
        self.assertFalse(exchange.take_resend())
