"""SMS code verification: trust the body of Apple's answer, not only the HTTP status."""

from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from requests import Response

from pyicloud_ipd.base import PyiCloudService


def _response(status: int, body: str) -> Response:
    response = Response()
    response.status_code = status
    response._content = body.encode()
    return response


def _verify(status: int, body: str) -> tuple[bool, MagicMock]:
    service: Any = object.__new__(PyiCloudService)
    service.response_observer = None
    service.domain = "com"
    service.get_oauth_session = MagicMock()
    service.use_rules = MagicMock(return_value=nullcontext())
    service.send_request = MagicMock(return_value=_response(status, body))
    service.trust_session = MagicMock(return_value=True)
    with (
        patch("pyicloud_ipd.base.TrustedPhoneContextProvider"),
        patch("pyicloud_ipd.base.build_verify_sms_code_request") as build,
        patch.object(
            PyiCloudService, "requires_2sa", new_callable=PropertyMock, return_value=False
        ),
    ):
        build.return_value = MagicMock(
            method="POST", url="https://example.invalid/verify", headers={}, data=None, json={}
        )
        return service.validate_2fa_code_sms(1, "123456"), service.trust_session


VALID_409 = (
    '{"success": 0, "mode": "sms", "securityCode": {"code": "123456", '
    '"tooManyCodesSent": false, "tooManyCodesValidated": false, '
    '"securityCodeLocked": false, "securityCodeCooldown": false, "valid": true}}'
)


def test_valid_code_answered_with_409_is_accepted() -> None:
    ok, trust = _verify(409, VALID_409)
    assert ok is True
    trust.assert_called_once()


def test_valid_code_answered_with_200_is_accepted() -> None:
    ok, trust = _verify(200, VALID_409)
    assert ok is True
    trust.assert_called_once()


@pytest.mark.parametrize(
    "body",
    [
        '{"securityCode": {"valid": false}}',
        '{"securityCode": {"valid": true, "tooManyCodesValidated": true}}',
        '{"securityCode": {"valid": true, "securityCodeLocked": true}}',
    ],
)
def test_wrong_locked_or_too_many_codes_stay_rejected(body: str) -> None:
    ok, trust = _verify(409, body)
    assert ok is False
    trust.assert_not_called()


def test_error_status_without_a_body_is_rejected() -> None:
    ok, trust = _verify(500, "")
    assert ok is False
    trust.assert_not_called()


def test_200_without_valid_key_is_accepted() -> None:
    body = '{"securityCode": {"length": 6, "tooManyCodesSent": false}}'
    ok, trust = _verify(200, body)
    assert ok is True
    trust.assert_called_once()


@pytest.mark.parametrize("body", ["", "not json", "[]"])
def test_200_with_empty_or_non_json_body_is_accepted(body: str) -> None:
    ok, trust = _verify(200, body)
    assert ok is True
    trust.assert_called_once()


def test_400_wrong_code_without_security_code_is_rejected() -> None:
    ok, trust = _verify(
        400, '{"service_errors": [{"code": "-21669", "title": "Incorrect verification code."}]}'
    )
    assert ok is False
    trust.assert_not_called()


def test_200_valid_false_is_rejected() -> None:
    ok, trust = _verify(200, '{"securityCode": {"valid": false}}')
    assert ok is False
    trust.assert_not_called()


def test_trusted_session_still_requiring_2sa_is_not_signed_in() -> None:
    service: Any = object.__new__(PyiCloudService)
    service.response_observer = None
    service.domain = "com"
    service.get_oauth_session = MagicMock()
    service.use_rules = MagicMock(return_value=nullcontext())
    service.send_request = MagicMock(return_value=_response(200, VALID_409))
    service.trust_session = MagicMock(return_value=True)
    with (
        patch("pyicloud_ipd.base.TrustedPhoneContextProvider"),
        patch("pyicloud_ipd.base.build_verify_sms_code_request") as build,
        patch.object(PyiCloudService, "requires_2sa", new_callable=PropertyMock, return_value=True),
    ):
        build.return_value = MagicMock(
            method="POST", url="https://example.invalid/v", headers={}, data=None, json={}
        )
        assert service.validate_2fa_code_sms(1, "123456") is False
