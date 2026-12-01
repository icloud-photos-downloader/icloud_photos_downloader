"""--mfa-no-auto-push: the console 2FA prompt can skip the automatic push to Apple devices."""

from unittest import TestCase, mock

from icloudpd.authentication import request_2fa
from icloudpd.cli import parse
from icloudpd.logger import setup_logger


def _icloud() -> mock.Mock:
    icloud = mock.Mock()
    icloud.get_trusted_phone_numbers.return_value = []
    icloud.get_security_key_challenge.return_value = None
    return icloud


class MfaNoAutoPushTestCase(TestCase):
    def test_push_is_sent_by_default(self) -> None:
        icloud = _icloud()
        with mock.patch("icloudpd.authentication.prompt_string", return_value="123456"):
            request_2fa(icloud, setup_logger())
        icloud.trigger_push_notification.assert_called_once_with()

    def test_push_is_skipped_when_disabled(self) -> None:
        icloud = _icloud()
        with mock.patch("icloudpd.authentication.prompt_string", return_value="123456"):
            request_2fa(icloud, setup_logger(), auto_push=False)
        icloud.trigger_push_notification.assert_not_called()
        icloud.validate_2fa_code.assert_called_once_with("123456")

    def test_option_is_off_by_default_and_parsed(self) -> None:
        self.assertTrue(parse([])[0].mfa_auto_push)
        self.assertFalse(parse(["--mfa-no-auto-push"])[0].mfa_auto_push)
