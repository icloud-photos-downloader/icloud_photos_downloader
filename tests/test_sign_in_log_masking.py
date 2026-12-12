import json
import tempfile
import time
from typing import Any, Dict, List, Mapping
from unittest import TestCase, mock

from requests import PreparedRequest, Request, Response, Session

from foundation.string import obfuscate
from pyicloud_ipd.base import PyiCloudService
from pyicloud_ipd.masking import mask_identity

APPLE_ID = "jane.doe@example.com"


def answer(content: Any, cookies: Dict[str, str] | None = None) -> Any:
    def send(_session: Session, request: PreparedRequest, **_kwargs: Any) -> Response:
        response = Response()
        response.status_code = 200
        response.request = request
        response.headers["Content-Type"] = "application/json"
        response._content = (content if isinstance(content, str) else json.dumps(content)).encode()
        for name, value in (cookies or {}).items():
            response.cookies.set(name, value)
        return response

    return mock.patch.object(Session, "send", send)


class SignInLogMaskingTestCase(TestCase):
    def setUp(self) -> None:
        self.recorded: List[Mapping[str, Any]] = []
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.service = self.make_service(APPLE_ID, directory.name)

    def make_service(self, apple_id: str, directory: str) -> PyiCloudService:
        with mock.patch.object(PyiCloudService, "authenticate"):
            return PyiCloudService(
                "com",
                apple_id,
                lambda: "secret-password",
                self.recorded.append,
                cookie_directory=directory,
            )

    def dump(self) -> str:
        self.assertTrue(self.recorded)
        return json.dumps(self.recorded)

    def test_two_factor_code_and_recovery_links(self) -> None:
        content = {
            "securityCode": {"code": "506831", "valid": True, "length": 6},
            "phoneNumberVerification": {
                "recoveryUrl": "https://iforgot.apple.com/add?prs_account_nm=jane.doe%40example.com&appId=142"
            },
        }
        cookies = {"speedbump-token": "SPEED", "appleauth_shld_bt_m": "SHIELD", "site": "USA"}
        with (
            answer(content, cookies),
            mock.patch.object(PyiCloudService, "trust_session", return_value=True),
        ):
            self.service.validate_2fa_code("506831")

        dump = self.dump()
        for secret in ("506831", "jane.doe", "SPEED", "SHIELD"):
            self.assertNotIn(secret, dump)
        # what helps to diagnose a sign-in stays
        response = self.recorded[0]["response"]
        self.assertEqual(response["content"]["securityCode"]["valid"], True)
        self.assertEqual(response["content"]["securityCode"]["length"], 6)
        self.assertEqual(response["cookies"]["site"], "USA")
        self.assertIn("appId=142", response["content"]["phoneNumberVerification"]["recoveryUrl"])

    def test_icloud_aliases(self) -> None:
        with answer({"dsInfo": {"appleIdAliases": ["jane@icloud.com", "+32470000000"]}}):
            self.service.session.post("https://setup.icloud.com/setup/ws/1/validate", data="null")

        self.assertNotIn("jane@icloud.com", self.dump())
        self.assertNotIn("+32470000000", self.dump())

    def test_request_without_rules_of_its_own(self) -> None:
        self.service.params["dsid"] = "1234567890"
        with answer({"sessionToken": "TOKEN", "status": "success"}, {"X-APPLE-ANY": "COOKIE"}):
            self.service.session.headers["X-Apple-Session"] = "HEADER"
            self.service.session.post(
                "https://setup.icloud.com/setup/ws/1/requestPCS",
                params=self.service.params,
                data=json.dumps({"verificationCode": "123456"}),
            )

        for secret in ("1234567890", "TOKEN", "COOKIE", "HEADER", "123456", self.service.client_id):
            self.assertNotIn(secret, self.dump())
        self.assertEqual(self.recorded[0]["response"]["content"]["status"], "success")

    def test_trust_tokens_in_an_answer(self) -> None:
        with answer({"trustTokens": ["HSARMTKNSRV1234"], "tokenType": "kept"}):
            self.service.session.post("https://setup.icloud.com/setup/ws/1/validate")

        self.assertNotIn("HSARMTKNSRV1234", self.dump())
        self.assertIn("kept", self.dump())

    def test_token_in_a_link(self) -> None:
        with answer({"link": "https://x/?sessionToken=TOKEN&appId=1"}):
            self.service.session.post("https://setup.icloud.com/setup/ws/1/validate")

        self.assertNotIn("=TOKEN", self.dump())
        self.assertIn("appId=1", self.dump())

    def test_password_device_names_and_security_keys(self) -> None:
        content = {
            "keyNames": ["Jane's YubiKey"],
            "devices": [{"deviceName": "Jane's iPhone", "deviceType": "SMS"}],
            "fsaChallenge": {
                "challenge": "CHALLENGE",
                "keyHandles": ["HANDLE"],
                "rpId": "apple.com",
            },
        }
        body = {"password": "secret-password", "credentialID": "CREDENTIAL", "userHandle": "USER"}
        with answer(content):
            self.service.session.post("https://idmsa.apple.com/x", data=json.dumps(body))

        for secret in ("Jane", '"CHALLENGE', "HANDLE", "secret-password", "CREDENTIAL", '"USER'):
            self.assertNotIn(secret, self.dump())
        self.assertIn("SMS", self.dump())
        self.assertIn("apple.com", self.dump())

    def test_escaped_addresses(self) -> None:
        for at in ("%40", "%2540", "&#64;", "\\u0040", "@"):
            for name in ("jane.doe", "other"):
                with self.subTest(at=at, name=name):
                    self.recorded.clear()
                    with answer({"link": f"https://x/?nm={name}{at}example.com&appId=1"}):
                        self.service.session.post("https://setup.icloud.com/x")
                    self.assertNotIn(name, self.dump())
                    self.assertIn("appId=1", self.dump())

    def test_a_masking_error_does_not_end_the_sign_in(self) -> None:
        with answer({"sessionToken": "\ud800", "other": "SECRET"}):
            self.service.session.post("https://setup.icloud.com/setup/ws/1/validate")

        self.assertEqual(
            self.recorded, [{"error": "not recorded, masking failed: UnicodeEncodeError"}]
        )

    def test_long_text_is_masked_quickly(self) -> None:
        started = time.monotonic()
        mask_identity("a" * 200_000, APPLE_ID)
        self.assertLess(time.monotonic() - started, 5)

    def test_apple_id_in_a_web_page(self) -> None:
        page = '<script>{"a":"jane.doe@example.com","b":"Jane.Doe\\u0040example.com"}</script>'
        with answer(page):
            request = Request("GET", "https://idmsa.apple.com/appleauth/auth").prepare()
            self.service.session.observe(self.service.session.send(request))

        self.assertNotIn("jane.doe", self.dump().lower())

    def test_other_address_with_a_tag_in_a_link(self) -> None:
        with answer({"link": "https://x/?nm=john%2Bphotos%40example.org&appId=1"}):
            self.service.session.post("https://setup.icloud.com/setup/ws/1/validate")

        self.assertNotIn("john", self.dump())
        self.assertNotIn("photos%40", self.dump())
        self.assertIn("appId=1", self.dump())

    def test_apple_id_that_is_a_phone_number(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = self.make_service("+32470000000", directory)
            with answer(
                {
                    "link": "https://x/?nm=%2B32470000000",
                    "account": "+32470000000",
                    "bare": "32470000000",
                    "dsInfo": {"appleId": "+32470000000"},
                }
            ):
                service.session.post("https://setup.icloud.com/setup/ws/1/validate")

        self.assertNotIn("32470000000", self.dump())
        # nor as a checksum, which can be reversed for a phone number
        self.assertNotIn(obfuscate("+32470000000"), self.dump())
