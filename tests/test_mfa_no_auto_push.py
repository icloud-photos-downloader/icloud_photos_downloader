"""--mfa-no-auto-push: the console 2FA prompt can skip the automatic push to Apple devices."""

import sys
from types import SimpleNamespace
from unittest import TestCase, mock

from icloudpd.authentication import request_2fa
from icloudpd.cli import cli, parse
from icloudpd.logger import setup_logger

PHONE = SimpleNamespace(id=1, obfuscated_number="(***) ***-**12")


def _icloud(phones: list[SimpleNamespace]) -> mock.Mock:
    icloud = mock.Mock()
    icloud.get_trusted_phone_numbers.return_value = phones
    icloud.get_security_key_challenge.return_value = None
    icloud.send_2fa_code_sms.return_value = True
    icloud.validate_2fa_code_sms.return_value = True
    icloud.validate_2fa_code.return_value = True
    return icloud


class MfaNoAutoPushTestCase(TestCase):
    def test_push_is_sent_by_default(self) -> None:
        icloud = _icloud([PHONE])
        with (
            mock.patch("icloudpd.authentication.echo"),
            mock.patch("icloudpd.authentication.prompt_string", return_value="123456"),
        ):
            request_2fa(icloud, setup_logger())
        icloud.trigger_push_notification.assert_called_once_with()

    def test_letter_chosen_sends_sms_and_no_push(self) -> None:
        icloud = _icloud([PHONE])
        with (
            mock.patch("icloudpd.authentication.echo"),
            mock.patch("icloudpd.authentication.prompt_string", side_effect=["a", "654321"]),
        ):
            request_2fa(icloud, setup_logger(), auto_push=False)
        icloud.trigger_push_notification.assert_not_called()
        icloud.send_2fa_code_sms.assert_called_once_with(1)
        icloud.validate_2fa_code_sms.assert_called_once_with(1, "654321")

    def test_code_typed_with_phone_number_and_no_push(self) -> None:
        icloud = _icloud([PHONE])
        with (
            mock.patch("icloudpd.authentication.echo"),
            mock.patch("icloudpd.authentication.prompt_string", return_value="123456"),
        ):
            request_2fa(icloud, setup_logger(), auto_push=False)
        icloud.trigger_push_notification.assert_not_called()
        icloud.send_2fa_code_sms.assert_not_called()
        icloud.validate_2fa_code.assert_called_once_with("123456")

    def test_hint_is_logged_when_push_is_skipped(self) -> None:
        icloud = _icloud([PHONE])
        logger = mock.Mock()
        with (
            mock.patch("icloudpd.authentication.echo"),
            mock.patch("icloudpd.authentication.prompt_string", return_value="123456"),
        ):
            request_2fa(icloud, logger, auto_push=False)
        hints = [
            c.args[0] for c in logger.info.call_args_list if "Get Verification Code" in c.args[0]
        ]
        self.assertEqual(len(hints), 1)
        self.assertIn("phone number", hints[0])

    def test_push_is_sent_anyway_without_a_trusted_phone_number(self) -> None:
        icloud = _icloud([])
        with (
            mock.patch("icloudpd.authentication.echo"),
            mock.patch("icloudpd.authentication.prompt_string", return_value="123456"),
        ):
            request_2fa(icloud, setup_logger(), auto_push=False)
        icloud.trigger_push_notification.assert_called_once_with()
        icloud.validate_2fa_code.assert_called_once_with("123456")

    def test_option_is_off_by_default_and_parsed(self) -> None:
        self.assertTrue(parse([])[0].mfa_auto_push)
        self.assertFalse(parse(["--mfa-no-auto-push"])[0].mfa_auto_push)

    def test_option_with_webui_is_rejected(self) -> None:
        argv = [
            "icloudpd",
            "--mfa-no-auto-push",
            "--mfa-provider",
            "webui",
            "--username",
            "a@b.c",
            "--auth-only",
        ]
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch("builtins.print") as printed,
        ):
            self.assertEqual(cli(), 2)
        self.assertIn("--mfa-no-auto-push", printed.call_args[0][0])
