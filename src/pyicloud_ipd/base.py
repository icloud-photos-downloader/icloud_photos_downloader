import base64
import getpass
import hashlib
import http.cookiejar as cookielib
import json
import logging
import time
import typing
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from functools import partial
from itertools import chain
from os import makedirs, mkdir, path
from re import Pattern, match
from tempfile import gettempdir
from threading import Event
from typing import Any, Callable, Dict, Generator, List, Mapping, NamedTuple, Sequence
from uuid import uuid1, uuid4

# Use the pure-Python backend: srp._ctsrp converts the salt through an OpenSSL
# BIGNUM, dropping leading 0x00 bytes and breaking SRP sign-in (#1583).
import srp._pysrp as srp
from requests import PreparedRequest, Request, Response

from foundation.core import compose, constant, identity
from foundation.json import (
    Rule,
    apply_rules,
    re_compile_ignorecase,
)
from foundation.string import obfuscate
from pyicloud_ipd.exceptions import (
    PyiCloudAPIResponseException,
    PyiCloudConnectionException,
    PyiCloudFailedLoginException,
    PyiCloudServiceNotActivatedException,
)
from pyicloud_ipd.masking import ALWAYS_MASKED_RULES, mask_identity
from pyicloud_ipd.services.photos import PhotosService
from pyicloud_ipd.session import PyiCloudPasswordFilter, PyiCloudSession
from pyicloud_ipd.sms import (
    AuthenticatedSession,
    TrustedDevice,
    build_send_sms_code_request,
    build_trusted_phone_numbers_request,
    build_verify_sms_code_request,
    parse_trusted_phone_numbers_response,
)

LOGGER = logging.getLogger(__name__)

HEADER_DATA = {
    "X-Apple-ID-Account-Country": "account_country",
    "X-Apple-ID-Session-Id": "session_id",
    "X-Apple-Session-Token": "session_token",
    "X-Apple-TwoSV-Trust-Token": "trust_token",
    "X-Apple-TwoSV-Trust-Eligible": "trust_eligible",
    "X-Apple-I-Rscd": "apple_rscd",
    "X-Apple-I-Ercd": "apple_ercd",
    "scnt": "scnt",
}


def origin_referer_headers(input: str) -> Dict[str, str]:
    return {"Origin": input, "Referer": f"{input}/"}


class TrustedPhoneContextProvider(NamedTuple):
    domain: str
    oauth_session: AuthenticatedSession


def _init_refused_once(response: Response) -> bool:
    """Whether Apple refused signin/init with the answer that a second attempt gets past (#1499)"""
    if response.status_code != 400:
        return False
    try:
        errors = response.json().get("serviceErrors")
    except (ValueError, AttributeError):
        return False
    return isinstance(errors, list) and any(
        isinstance(error, dict) and error.get("code") == "-900007" for error in errors
    )


class PyiCloudService:
    """
    A base authentication class for the iCloud service. Handles the
    authentication required to access iCloud services.

    Usage:
        from pyicloud_ipd import PyiCloudService
        pyicloud = PyiCloudService('username@apple.com', 'password')
        pyicloud_ipd.iphone.location()
    """

    def __init__(
        self,
        domain: str,
        apple_id: str,
        password_provider: Callable[[], str | None],
        response_observer: Callable[[Mapping[str, Any]], None] | None = None,
        cookie_directory: str | None = None,
        verify: bool = True,
        client_id: str | None = None,
        with_family: bool = True,
        http_timeout: float = 30.0,
        ignore_indexing_state: bool = False,
    ):
        self.apple_id = apple_id
        self.password_provider: Callable[[], str | None] = password_provider
        self.data: Dict[str, Any] = {}
        self.params: Dict[str, Any] = {}
        self.client_id: str = client_id or (f"auth-{str(uuid1()).lower()}")
        self.with_family = with_family
        self.http_timeout = http_timeout
        self.ignore_indexing_state = ignore_indexing_state
        self.response_observer = response_observer
        self.observer_rules: Sequence[Rule] = []

        # set it when we get password
        self.password_filter: PyiCloudPasswordFilter | None = None

        if domain == "com":
            self.AUTH_ROOT_ENDPOINT = "https://idmsa.apple.com"
            self.AUTH_ENDPOINT = "https://idmsa.apple.com/appleauth/auth"
            self.HOME_ENDPOINT = "https://www.icloud.com"
            self.SETUP_ENDPOINT = "https://setup.icloud.com/setup/ws/1"
        elif domain == "cn":
            # Apple serves China-region iCloud data from .com.cn, but its
            # identity endpoint currently returns HTTP 503 on .com.cn.
            # Keep China-region service endpoints while authenticating via
            # the global identity endpoint, matching www.icloud.com.cn.
            self.AUTH_ROOT_ENDPOINT = "https://idmsa.apple.com"
            self.AUTH_ENDPOINT = "https://idmsa.apple.com/appleauth/auth"
            self.HOME_ENDPOINT = "https://www.icloud.com.cn"
            self.SETUP_ENDPOINT = "https://setup.icloud.com.cn/setup/ws/1"
        else:
            raise NotImplementedError(f"Domain '{domain}' is not supported yet")

        self.domain = domain

        if cookie_directory:
            self._cookie_directory = path.expanduser(path.normpath(cookie_directory))
            # also create missing parent folders, e.g. --cookie-directory ~/icloudpd/cookies
            makedirs(self._cookie_directory, 0o700, exist_ok=True)
        else:
            topdir = path.join(gettempdir(), "pyicloud")
            self._cookie_directory = path.join(topdir, getpass.getuser())
            if not path.exists(topdir):
                mkdir(topdir, 0o777)
            if not path.exists(self._cookie_directory):
                mkdir(self._cookie_directory, 0o700)

        LOGGER.debug("Using session file %s", self.session_path)

        self.session_data = {}
        try:
            with open(self.session_path, encoding="utf-8") as session_f:
                self.session_data = json.load(session_f)
        except (FileNotFoundError, json.JSONDecodeError):
            LOGGER.info("Session file does not exist")
        session_client_id: str | None = self.session_data.get("client_id")
        if session_client_id:
            self.client_id = session_client_id
        else:
            self.session_data.update({"client_id": self.client_id})

        def apply_rules_and_observe(response: Mapping[str, Any]) -> None:
            if self.response_observer:
                # also for a request that sets no rules itself
                rules = [
                    *ALWAYS_MASKED_RULES,
                    *self.observer_rules,
                    *self.header_obfuscate_rules,
                    *self.header_pass_rules,
                    *self.header_drop_rules,
                    *self.validate_response_body_obfuscate_rules,
                ]
                try:
                    # the identity first, so that a rule's checksum isn't made of a phone number
                    entry = apply_rules("", rules, mask_identity(response, self.apple_id))
                except Exception as error:
                    # a log entry must not end the sign-in, nor be recorded unmasked
                    entry = {"error": f"not recorded, masking failed: {type(error).__name__}"}
                self.response_observer(entry)

        self.session: PyiCloudSession = PyiCloudSession(
            self, apply_rules_and_observe if self.response_observer else None
        )
        self.session.verify = verify
        self.session.headers.update(
            {
                "Origin": self.HOME_ENDPOINT,
                "Referer": f"{self.HOME_ENDPOINT}/",
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36",
            }
        )

        cookiejar_path = self.cookiejar_path
        self.session.cookies = cookielib.LWPCookieJar(filename=cookiejar_path)  # type: ignore[assignment]
        if path.exists(cookiejar_path):
            try:
                self.session.cookies.load(ignore_discard=True, ignore_expires=True)  # type: ignore[attr-defined]
                LOGGER.debug("Read cookies from %s", cookiejar_path)
            except (FileNotFoundError, OSError):
                # Most likely a pickled cookiejar from earlier versions.
                # The cookiejar will get replaced with a valid one after
                # successful authentication.
                LOGGER.warning("Failed to read cookiejar %s", cookiejar_path)

        # Unsure if this is still needed
        self.params = {
            "clientBuildNumber": "2522Project44",
            "clientMasteringNumber": "2522B2",
            "clientId": self.client_id,
        }

        # set observer rules
        def obfuscate_rule(r: Pattern[str]) -> Rule:
            return (r, obfuscate)

        obfuscate_rules_from_pattern: Callable[[Sequence[str]], List[Rule]] = compose(
            list, partial(map, compose(obfuscate_rule, re_compile_ignorecase))
        )
        self.cookie_obfuscate_rules = obfuscate_rules_from_pattern(
            [r"X_APPLE_.*", r"DES.*", r"acn01", r"aasp"]
        )

        self.header_obfuscate_rules = obfuscate_rules_from_pattern([r"X-APPLE-.*", r"scnt"])

        def pass_rule(r: Pattern[str]) -> Rule:
            return (r, identity)

        pass_rules_from_pattern: Callable[[Sequence[str]], List[Rule]] = compose(
            list, partial(map, compose(pass_rule, re_compile_ignorecase))
        )
        self.header_pass_rules = pass_rules_from_pattern(
            [r"^(request|response)\.headers\.(Origin|Referer|Content-Type|Location)$"]
        )

        def drop_rule(r: Pattern[str]) -> Rule:
            return (r, constant(None))

        drop_rules_from_pattern: Callable[[Sequence[str]], List[Rule]] = compose(
            list, partial(map, compose(drop_rule, re_compile_ignorecase))
        )
        self.header_drop_rules: List[Rule] = drop_rules_from_pattern(
            [r"^(request|response)\.headers\..+"]
        )

        self.validate_response_body_obfuscate_rules = obfuscate_rules_from_pattern(
            [
                r"^response\.content\.dsInfo\.appleId$",
                r"^response\.content\.dsInfo\.appleIdAlias$",
                r"^response\.content\.dsInfo\.iCloudAppleIdAlias$",
                r"^response\.content\.dsInfo\.appleIdEntries\.value$",
                r"^response\.content\.dsInfo\.fullName",
                r"^response\.content\.dsInfo\.firstName",
                r"^response\.content\.dsInfo\.lastName",
                r"^response\.content\.dsInfo\.dsid",
                r"^response\.content\.dsInfo\.notificationId",
                r"^response\.content\.dsInfo\.aDsID",
                r"^response\.content\.dsInfo\.primaryEmail",
            ]
        )
        self.validate_response_body_drop_rules = drop_rules_from_pattern(
            [
                r"^response\.content\.webservices\.",
                r"^response\.content\.configBag\.urls\.",
                r"^response\.content\.apps.*",
                r"^response\.content\.dsInfo\.mailFlags",
            ]
        )
        self.auth_srp_init_body_obfuscate_rules = obfuscate_rules_from_pattern(
            [
                r"^request\.content\.accountName",
                r"^request\.content\.a$",
                r"^response\.content\.salt",
                r"^response\.content\.b",
                r"^response\.content\.c",
            ]
        )
        self.auth_srp_init_body_drop_rules = drop_rules_from_pattern([])
        self.auth_srp_complete_body_obfuscate_rules = obfuscate_rules_from_pattern(
            [
                r"^request\.content\.accountName",
                r"^request\.content\.c",
                r"^request\.content\.m1",
                r"^request\.content\.m2",
                r"^request\.content\.trustTokens\.",
            ]
        )
        self.auth_srp_complete_body_drop_rules = drop_rules_from_pattern([])
        self.auth_srp_repair_complete_body_obfuscate_rules = obfuscate_rules_from_pattern([])
        self.auth_srp_repair_complete_body_drop_rules = drop_rules_from_pattern([])
        self.auth_raw_body_obfuscate_rules = obfuscate_rules_from_pattern(
            [
                r"^request\.content\.accountName",
                r"^request\.content\.password",
                r"^request\.content\.trustTokens\.",
            ]
        )
        self.auth_raw_body_drop_rules = drop_rules_from_pattern([])
        self.auth_token_body_obfuscate_rules = list(
            chain(
                obfuscate_rules_from_pattern(
                    [
                        r"^request\.content\.dsWebAuthToken",
                        r"^request\.content\.trustToken",
                    ]
                ),
                self.validate_response_body_obfuscate_rules,
            )
        )
        self.auth_token_body_drop_rules = self.validate_response_body_drop_rules

        self.authenticate()

        self._photos: PhotosService | None = None

    @contextmanager
    def use_rules(self, rules: Sequence[Rule]) -> Generator[Sequence[Rule], Any, None]:
        temp_rules = self.observer_rules
        try:
            self.observer_rules = rules
            yield temp_rules
        finally:
            self.observer_rules = temp_rules

    def authenticate(self, force_refresh: bool = False) -> None:
        """
        Handles authentication, and persists cookies so that
        subsequent logins will not cause additional e-mails from Apple.
        """

        login_successful = False
        if self.session_data.get("session_token") and not force_refresh:
            LOGGER.debug("Checking session token validity")
            try:
                self.data = self._validate_token()
                login_successful = True
            except PyiCloudAPIResponseException:
                LOGGER.debug("Invalid authentication token, will log in from scratch.")

        if not login_successful:
            password = self.password_provider()
            if not password:
                LOGGER.debug("Password Provider did not give any data")
                raise PyiCloudFailedLoginException(
                    f"Cannot log in as {self.apple_id}: the saved session is missing or no "
                    "longer valid, and no password was provided. Run icloudpd with a password "
                    "provider that can supply the password to sign in again."
                )
            # set logging filter
            self.password_filter = PyiCloudPasswordFilter(password)
            LOGGER.addFilter(self.password_filter)

            LOGGER.debug(f"Authenticating as {self.apple_id}")
            self._authenticate_srp(password)
            # try:
            #     self._authenticate_srp(password)
            # except PyiCloudFailedLoginException as error:
            #     LOGGER.error("Failed to login with srp, falling back to old raw password authentication. Error: %s", error)
            #     try:
            #         self._authenticate_raw_password(password)
            #     except PyiCloudFailedLoginException as error:
            #         LOGGER.error("Failed to login with raw password. Error: %s", error)
            #         raise error

            self._authenticate_with_token()

        # Is this needed?
        self.params.update({"dsid": self.data["dsInfo"]["dsid"]})

        self._webservices = self.data["webservices"]

        # icloudpd reports the result itself; the params hold the account's dsid, which
        # shouldn't end up in logs pasted into issues
        LOGGER.debug("Signed in to iCloud")

    def _authenticate_with_token(self) -> None:
        """Authenticate using session token."""
        data = {
            "accountCountryCode": self.session_data.get("account_country"),
            "dsWebAuthToken": self.session_data.get("session_token"),
            "extended_login": True,
            "trustToken": self.session_data.get("trust_token", ""),
        }

        try:
            # set observer with obfuscator
            if self.response_observer:
                rules = list(
                    chain(
                        self.cookie_obfuscate_rules,
                        self.header_obfuscate_rules,
                        self.header_pass_rules,
                        self.header_drop_rules,
                        self.auth_token_body_obfuscate_rules,
                        self.auth_token_body_drop_rules,
                    )
                )
            else:
                rules = []

            with self.use_rules(rules):
                req = self.session.post(
                    f"{self.SETUP_ENDPOINT}/accountLogin", data=json.dumps(data)
                )
            self.data = req.json()
        except PyiCloudAPIResponseException as error:
            msg = "Invalid authentication token."
            raise PyiCloudFailedLoginException(msg, error) from error

        # {'domainToUse': 'iCloud.com'}
        domain_to_use = self.data.get("domainToUse")
        if domain_to_use is not None:
            msg = f"Apple insists on using {domain_to_use} for your request. Please use --domain parameter"
            raise PyiCloudConnectionException(msg)

    def _authenticate_srp(self, password: str) -> None:
        class SrpPassword:
            # srp uses the encoded password at process_challenge(), thus set_encrypt_info() should be called before that
            def __init__(self, password: str):
                self.pwd = password

            def set_encrypt_info(self, protocol: str, salt: bytes, iterations: int) -> None:
                self.protocol = protocol
                self.salt = salt
                self.iterations = iterations

            def encode(self) -> bytes:
                password_hash = hashlib.sha256(self.pwd.encode())
                password_digest = (
                    password_hash.hexdigest().encode()
                    if self.protocol == "s2k_fo"
                    else password_hash.digest()
                )
                key_length = 32
                return hashlib.pbkdf2_hmac(
                    "sha256", password_digest, self.salt, self.iterations, key_length
                )

        # Step 1: client generates private key a (stored in srp.User) and public key A, sends to server
        srp_password = SrpPassword(password)
        srp.rfc5054_enable()
        srp.no_username_in_x()
        try:
            if self.response_observer:
                rules = list(
                    chain(
                        self.cookie_obfuscate_rules,
                        self.header_obfuscate_rules,
                        self.header_pass_rules,
                        self.header_drop_rules,
                        self.auth_srp_init_body_obfuscate_rules,
                        self.auth_srp_init_body_drop_rules,
                    )
                )
            else:
                rules = []

            # Apple can refuse the first signin/init for an account with 400 and -900007, and
            # accept one sent straight after with a new key and the scnt from the refusal; the
            # browser does the same (#1499)
            for attempt in range(2):
                usr = srp.User(
                    self.apple_id, srp_password, hash_alg=srp.SHA256, ng_type=srp.NG_2048
                )
                uname, A = usr.start_authentication()
                data = {
                    "a": base64.b64encode(A).decode(),
                    "accountName": uname,
                    "protocols": ["s2k", "s2k_fo"],
                }
                headers = self._get_auth_headers(origin_referer_headers(self.AUTH_ROOT_ENDPOINT))
                with self.use_rules(rules):
                    response = self.session.post(
                        f"{self.AUTH_ENDPOINT}/signin/init", data=json.dumps(data), headers=headers
                    )
                if attempt > 0 or not _init_refused_once(response):
                    break
            # Apple also refuses with other codes (400 and -900007, #1499), with a body without salt
            if not response.ok:
                raise PyiCloudAPIResponseException(response.text, str(response.status_code))
            # Step 2: server sends public key B, salt, and c to client
            try:
                body = response.json()
                salt = base64.b64decode(body["salt"])
                b = base64.b64decode(body["b"])
                c = body["c"]
                iterations = body["iteration"]
                protocol = body["protocol"]
            except (ValueError, KeyError, TypeError) as error:
                raise PyiCloudAPIResponseException(
                    response.text, str(response.status_code)
                ) from error
        except PyiCloudAPIResponseException as error:
            msg = "Failed to initiate srp authentication."
            raise PyiCloudFailedLoginException(msg, error) from error

        # Step 3: client generates session key M1 and M2 with salt and b, sends to server
        srp_password.set_encrypt_info(protocol, salt, iterations)
        m1 = usr.process_challenge(salt, b)
        m2 = usr.H_AMK

        data = {
            "accountName": uname,
            "c": c,
            "m1": base64.b64encode(m1).decode(),
            "m2": base64.b64encode(m2).decode(),
            "rememberMe": True,
            "trustTokens": [],
        }

        if self.session_data.get("trust_token"):
            data["trustTokens"] = [self.session_data.get("trust_token")]

        try:
            # set observer with obfuscator
            if self.response_observer:
                rules = list(
                    chain(
                        self.cookie_obfuscate_rules,
                        self.header_obfuscate_rules,
                        self.header_pass_rules,
                        self.header_drop_rules,
                        self.auth_srp_complete_body_obfuscate_rules,
                        self.auth_srp_complete_body_drop_rules,
                    )
                )
            else:
                rules = []

            with self.use_rules(rules):
                response = self.session.post(
                    f"{self.AUTH_ENDPOINT}/signin/complete",
                    params={"isRememberMeEnabled": "true"},
                    data=json.dumps(data),
                    headers=headers,
                )
            if response.status_code == 409:
                # requires 2FA
                pass
            elif response.status_code == 412:
                # non 2FA account returns 412 "precondition no met"
                headers = self._get_auth_headers()
                # set observer with obfuscator
                if self.response_observer:
                    rules = list(
                        chain(
                            self.cookie_obfuscate_rules,
                            self.header_obfuscate_rules,
                            self.header_pass_rules,
                            self.header_drop_rules,
                            self.auth_srp_repair_complete_body_obfuscate_rules,
                            self.auth_srp_repair_complete_body_drop_rules,
                        )
                    )
                else:
                    rules = []

                with self.use_rules(rules):
                    response = self.session.post(
                        f"{self.AUTH_ENDPOINT}/repair/complete",
                        data=json.dumps({}),
                        headers=headers,
                    )
            elif response.status_code >= 400 and response.status_code < 600:
                raise PyiCloudAPIResponseException(response.text, str(response.status_code))
        except PyiCloudAPIResponseException as error:
            msg = "Invalid email/password combination."
            raise PyiCloudFailedLoginException(msg, error) from error

    def _authenticate_raw_password(self, password: str) -> None:
        data = {
            "accountName": self.apple_id,
            "password": password,
            "rememberMe": True,
            "trustTokens": [],
        }
        if self.session_data.get("trust_token"):
            data["trustTokens"] = [self.session_data.get("trust_token")]

        headers = self._get_auth_headers(origin_referer_headers(self.AUTH_ROOT_ENDPOINT))
        try:
            # set observer with obfuscator
            if self.response_observer:
                rules = list(
                    chain(
                        self.cookie_obfuscate_rules,
                        self.header_obfuscate_rules,
                        self.header_pass_rules,
                        self.header_drop_rules,
                        self.auth_raw_body_obfuscate_rules,
                        self.auth_raw_body_drop_rules,
                    )
                )
            else:
                rules = []

            with self.use_rules(rules):
                self.session.post(
                    f"{self.AUTH_ENDPOINT}/signin",
                    params={"isRememberMeEnabled": "true"},
                    data=json.dumps(data),
                    headers=headers,
                )
        except PyiCloudAPIResponseException as error:
            msg = "Invalid email/password combination."
            raise PyiCloudFailedLoginException(msg, error) from error

    def _validate_token(self) -> Dict[str, Any]:
        """Checks if the current access token is still valid."""
        LOGGER.debug("Checking session token validity")
        headers = origin_referer_headers(self.HOME_ENDPOINT)
        try:
            # set observer with obfuscator
            if self.response_observer:
                rules = list(
                    chain(
                        self.cookie_obfuscate_rules,
                        self.header_obfuscate_rules,
                        self.header_pass_rules,
                        self.header_drop_rules,
                        self.validate_response_body_obfuscate_rules,
                        self.validate_response_body_drop_rules,
                    )
                )
            else:
                rules = []

            with self.use_rules(rules):
                response = self.session.post(
                    f"{self.SETUP_ENDPOINT}/validate", data="null", headers=headers
                )
            LOGGER.debug("Session token is still valid")
            result: Dict[str, Any] = response.json()
            return result
        except PyiCloudAPIResponseException as err:
            LOGGER.debug("Invalid authentication token")
            raise err

    def _get_auth_headers(self, overrides: Dict[str, str] | None = None) -> Dict[str, str]:
        headers = {
            "Accept": "application/json, text/javascript",
            "Content-Type": "application/json",
            "X-Apple-OAuth-Client-Id": "d39ba9916b7251055b22c7f910e2ea796ee65e98b2ddecea8f5dde8d9d1a815d",
            "X-Apple-OAuth-Client-Type": "firstPartyAuth",
            "X-Apple-OAuth-Redirect-URI": "https://www.icloud.com.cn"
            if self.domain == "cn"
            else "https://www.icloud.com",
            "X-Apple-OAuth-Require-Grant-Code": "true",
            "X-Apple-OAuth-Response-Mode": "web_message",
            "X-Apple-OAuth-Response-Type": "code",
            "X-Apple-OAuth-State": self.client_id,
            # Apple refuses signin/init with 503 without it since December 2026 (#1557)
            "X-Apple-Frame-Id": self.client_id,
            "X-Apple-Widget-Key": "d39ba9916b7251055b22c7f910e2ea796ee65e98b2ddecea8f5dde8d9d1a815d",
        }
        scnt = self.session_data.get("scnt")
        if scnt:
            headers["scnt"] = scnt

        session_id = self.session_data.get("session_id")
        if session_id:
            headers["X-Apple-ID-Session-Id"] = session_id

        if overrides:
            headers.update(overrides)
        return headers

    @property
    def cookiejar_path(self) -> str:
        """Get path for cookiejar file."""
        return path.join(
            self._cookie_directory,
            "".join([c for c in self.apple_id if match(r"\w", c)]),
        )

    @property
    def session_path(self) -> str:
        """Get path for session data file."""
        return path.join(
            self._cookie_directory,
            "".join([c for c in self.apple_id if match(r"\w", c)]) + ".session",
        )

    @property
    def requires_2sa(self) -> bool:
        """Returns True if two-step authentication is required."""
        return self.data.get("dsInfo", {}).get("hsaVersion", 0) >= 1 and (
            self.data.get("hsaChallengeRequired", False) or not self.is_trusted_session
        )

    @property
    def requires_2fa(self) -> bool:
        """Returns True if two-factor authentication is required."""
        return (
            self.data.get("dsInfo", {}).get("hsaVersion", 0) == 2
            and (self.data.get("hsaChallengeRequired", False) or not self.is_trusted_session)
            and self.data.get("dsInfo", {}).get("hasICloudQualifyingDevice", False)
        )

    @property
    def is_trusted_session(self) -> bool:
        """Returns True if the session is trusted."""
        return typing.cast(bool, self.data.get("hsaTrustedBrowser", False))

    @property
    def trusted_devices(self) -> Sequence[Dict[str, Any]]:
        """Returns devices trusted for two-step authentication."""
        request = self.session.get(f"{self.SETUP_ENDPOINT}/listDevices", params=self.params)
        devices: Sequence[Dict[str, Any]] | None = request.json().get("devices")
        if devices:
            return devices
        return []

    def send_request(self, request: PreparedRequest) -> Response:
        return self.session.send(request)

    def get_oauth_session(self) -> AuthenticatedSession:
        return AuthenticatedSession(
            client_id=self.client_id,
            scnt=self.session_data["scnt"],
            session_id=self.session_data["session_id"],
        )

    def get_trusted_phone_numbers(self) -> Sequence[TrustedDevice]:
        """Returns list of trusted phone number for sms 2fa"""

        oauth_session = self.get_oauth_session()
        context = TrustedPhoneContextProvider(domain=self.domain, oauth_session=oauth_session)

        req = build_trusted_phone_numbers_request(context)
        request = Request(method=req.method, url=req.url, headers=req.headers).prepare()

        if self.response_observer:
            rules = list(
                chain(
                    self.cookie_obfuscate_rules,
                    self.header_obfuscate_rules,
                    self.header_pass_rules,
                    self.header_drop_rules,
                )
            )
        else:
            rules = []

        with self.use_rules(rules):
            response = self.send_request(request)

        return parse_trusted_phone_numbers_response(response)

    def trigger_push_notification(self) -> bool:
        """Triggers a push notification to trusted devices for 2FA code entry.

        Sends PUT to /verify/trusteddevice/securitycode (no body). Apple's new
        auth flow (2026+) uses this endpoint to push a code to trusted devices.
        """
        headers = self._get_auth_headers({"Accept": "application/json"})
        try:
            if self.response_observer:
                rules = list(
                    chain(
                        self.cookie_obfuscate_rules,
                        self.header_obfuscate_rules,
                        self.header_pass_rules,
                        self.header_drop_rules,
                    )
                )
            else:
                rules = []

            with self.use_rules(rules):
                self.session.put(
                    f"{self.AUTH_ENDPOINT}/verify/trusteddevice/securitycode",
                    headers=headers,
                )
            return True
        except PyiCloudAPIResponseException:
            return False

    def send_2fa_code_sms(self, device_id: int) -> bool:
        """Requests that a verification code is sent to the given device"""

        oauth_session = self.get_oauth_session()
        context = TrustedPhoneContextProvider(domain=self.domain, oauth_session=oauth_session)

        req = build_send_sms_code_request(context, device_id)
        request = Request(
            method=req.method,
            url=req.url,
            headers=req.headers,
            data=req.data,
            json=req.json,
        ).prepare()

        if self.response_observer:
            rules = list(
                chain(
                    self.cookie_obfuscate_rules,
                    self.header_obfuscate_rules,
                    self.header_pass_rules,
                    self.header_drop_rules,
                )
            )
        else:
            rules = []

        with self.use_rules(rules):
            response = self.send_request(request)

        return response.ok

    def send_verification_code(self, device: Dict[str, Any]) -> bool:
        """Requests that a verification code is sent to the given device"""
        data = json.dumps(device)
        request = self.session.post(
            f"{self.SETUP_ENDPOINT}/sendVerificationCode", params=self.params, data=data
        )
        return typing.cast(bool, request.json().get("success", False))

    def validate_verification_code(self, device: Dict[str, Any], code: str) -> bool:
        """Verifies a verification code received on a trusted device."""
        device.update({"verificationCode": code, "trustBrowser": True})
        data = json.dumps(device)

        try:
            self.session.post(
                f"{self.SETUP_ENDPOINT}/validateVerificationCode",
                params=self.params,
                data=data,
            )
        except PyiCloudAPIResponseException as error:
            if str(error.code) == "-21669":
                # Wrong verification code
                return False
            raise

        # When validating a code through the 2SA endpoint
        # the /2sv/trust URL returns 404 and won't return a trust token
        # self.trust_session()
        self._authenticate_with_token()

        return not self.requires_2sa

    def validate_2fa_code_sms(self, device_id: int, code: str) -> bool:
        """Verifies a verification code received via Apple's 2FA system through SMS."""

        oauth_session = self.get_oauth_session()
        context = TrustedPhoneContextProvider(domain=self.domain, oauth_session=oauth_session)

        req = build_verify_sms_code_request(context, device_id, code)
        request = Request(
            method=req.method,
            url=req.url,
            headers=req.headers,
            data=req.data,
            json=req.json,
        ).prepare()
        if self.response_observer:
            rules = list(
                chain(
                    self.cookie_obfuscate_rules,
                    self.header_obfuscate_rules,
                    self.header_pass_rules,
                    self.header_drop_rules,
                )
            )
        else:
            rules = []

        with self.use_rules(rules):
            response = self.send_request(request)

        # Apple can answer a correct SMS code with HTTP 409 and
        # `securityCode.valid: true`, so the status alone does not tell.
        # Trust the body: success only when `valid` is true; `valid: false`,
        # locked or too-many-codes answers stay a wrong code.
        if self._sms_code_is_valid(response):
            return self.trust_session() and not self.requires_2sa
        return False

    @staticmethod
    def _sms_code_is_valid(response: Response) -> bool:
        """2xx is a success unless the body says otherwise; a non-2xx answer
        counts only when the body explicitly reports ``valid: true``."""
        try:
            body = response.json()
        except ValueError:
            return bool(response.ok)
        security_code = body.get("securityCode") if isinstance(body, dict) else None
        if not isinstance(security_code, dict):
            return bool(response.ok)
        if security_code.get("tooManyCodesValidated") or security_code.get("securityCodeLocked"):
            return False
        if response.ok:
            return security_code.get("valid") is not False
        return security_code.get("valid") is True

    def validate_2fa_code(self, code: str) -> bool:
        """Verifies a verification code received via Apple's 2FA system (HSA2)."""
        data = {"securityCode": {"code": code}}

        headers = self._get_auth_headers({"Accept": "application/json"})

        try:
            if self.response_observer:
                rules = list(
                    chain(
                        self.cookie_obfuscate_rules,
                        self.header_obfuscate_rules,
                        self.header_pass_rules,
                        self.header_drop_rules,
                    )
                )
            else:
                rules = []

            with self.use_rules(rules):
                self.session.post(
                    f"{self.AUTH_ENDPOINT}/verify/trusteddevice/securitycode",
                    data=json.dumps(data),
                    headers=headers,
                )
        except PyiCloudAPIResponseException as error:
            if str(error.code) == "-21669":
                # Wrong verification code
                LOGGER.error("Code verification failed.")
                return False
            raise

        LOGGER.debug("Code verification successful.")

        self.trust_session()
        return not self.requires_2sa

    def trust_session(self) -> bool:
        """Request session trust to avoid user log in going forward."""
        headers = self._get_auth_headers()

        try:
            if self.response_observer:
                rules = list(
                    chain(
                        self.cookie_obfuscate_rules,
                        self.header_obfuscate_rules,
                        self.header_pass_rules,
                        self.header_drop_rules,
                    )
                )
            else:
                rules = []

            with self.use_rules(rules):
                self.session.get(
                    f"{self.AUTH_ENDPOINT}/2sv/trust",
                    headers=headers,
                )
            self._authenticate_with_token()
            return True
        except PyiCloudAPIResponseException:
            LOGGER.error("Session trust failed.")
            return False

    def get_security_key_challenge(self) -> Dict[str, Any] | None:
        """Returns the WebAuthn challenge if the account signs in with security keys (FIDO)."""
        headers = self._get_auth_headers({"Accept": "application/json"})
        try:
            if self.response_observer:
                rules = list(
                    chain(
                        self.cookie_obfuscate_rules,
                        self.header_obfuscate_rules,
                        self.header_pass_rules,
                        self.header_drop_rules,
                    )
                )
            else:
                rules = []

            with self.use_rules(rules):
                data = self.session.get(self.AUTH_ENDPOINT, headers=headers).json()
        except (PyiCloudAPIResponseException, ValueError):
            return None

        challenge = data.get("fsaChallenge") if isinstance(data, dict) else None
        if not isinstance(challenge, dict) or not all(
            challenge.get(key) for key in ("challenge", "keyHandles", "rpId")
        ):
            return None
        return {**challenge, "keyNames": data.get("keyNames") or []}

    def confirm_security_key(self, challenge: Mapping[str, Any]) -> bool:
        """Signs the challenge with the security key that is touched and trusts the session."""
        # fido2 loads cryptography, so import it only for accounts that use security keys
        from fido2.client import ClientError, DefaultClientDataCollector, Fido2Client
        from fido2.hid import CtapHidDevice
        from fido2.webauthn import (
            AuthenticationResponse,
            PublicKeyCredentialDescriptor,
            PublicKeyCredentialRequestOptions,
            PublicKeyCredentialType,
            UserVerificationRequirement,
        )

        def b64url_decode(value: str) -> bytes:
            return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

        def b64_encode(value: bytes) -> str:
            return base64.b64encode(value).decode()

        devices = list(CtapHidDevice.list_devices())
        if not devices:
            LOGGER.error("No security key found")
            return False

        options = PublicKeyCredentialRequestOptions(
            challenge=b64url_decode(challenge["challenge"]),
            rp_id=challenge["rpId"],
            allow_credentials=[
                PublicKeyCredentialDescriptor(
                    id=b64url_decode(key_handle), type=PublicKeyCredentialType.PUBLIC_KEY
                )
                for key_handle in challenge["keyHandles"]
            ],
            user_verification=UserVerificationRequirement.DISCOURAGED,
        )
        cancel = Event()

        def sign(device: CtapHidDevice) -> AuthenticationResponse:
            client = Fido2Client(
                device, client_data_collector=DefaultClientDataCollector("https://apple.com")
            )
            return client.get_assertion(options, event=cancel).get_response(0)

        # Like a browser: ask every key, use the first one touched
        assertion = None
        with ThreadPoolExecutor(len(devices)) as executor:
            try:
                for future in as_completed([executor.submit(sign, device) for device in devices]):
                    try:
                        assertion = future.result()
                        break
                    except ClientError as error:
                        LOGGER.error("Security key confirmation failed: %s", error)
            finally:
                cancel.set()
        if assertion is None:
            return False

        user_handle = assertion.response.user_handle
        data = {
            "challenge": challenge["challenge"],
            "clientData": b64_encode(assertion.response.client_data),
            "signatureData": b64_encode(assertion.response.signature),
            "authenticatorData": b64_encode(assertion.response.authenticator_data),
            "userHandle": b64_encode(user_handle) if user_handle else None,
            "credentialID": b64_encode(assertion.raw_id),
            "rpId": challenge["rpId"],
        }
        headers = self._get_auth_headers({"Accept": "application/json"})
        try:
            if self.response_observer:
                rules = list(
                    chain(
                        self.cookie_obfuscate_rules,
                        self.header_obfuscate_rules,
                        self.header_pass_rules,
                        self.header_drop_rules,
                    )
                )
            else:
                rules = []

            with self.use_rules(rules):
                self.session.post(
                    f"{self.AUTH_ENDPOINT}/verify/security/key",
                    data=json.dumps(data),
                    headers=headers,
                )
        except PyiCloudAPIResponseException:
            LOGGER.error("Security key verification failed.")
            return False

        LOGGER.debug("Security key verification successful.")
        return self.trust_session()

    def request_pcs_consent(self, app_name: str = "photos", timeout_seconds: int = 120) -> None:
        """Replay the icloud.com sequence that unlocks PCS protected data (Advanced Data Protection).

        Needs "Access iCloud Data on the Web" enabled on the account. The first call sends a
        notification to the user's Apple devices that must be approved; once consented, later
        calls skip straight to requestPCS.
        """
        workflow = {"workflowUuid": str(uuid4()).upper()}
        params = {**self.params, "clientId": self.client_id}

        def call(method: str, name: str, body: Dict[str, Any] | None = None) -> Dict[str, Any]:
            response = self.session.request(
                method,
                f"{self.SETUP_ENDPOINT}/{name}",
                params=params,
                headers={"Content-Type": "text/plain;charset=UTF-8"},
                **({"data": json.dumps(body)} if body is not None else {}),
            )
            return typing.cast(Dict[str, Any], response.json())

        state = call("POST", "requestWebAccessState", workflow)
        if not state.get("isWebAccessAllowed"):
            raise PyiCloudFailedLoginException(
                "Web access to iCloud data is disabled: "
                "enable 'Access iCloud Data on the Web' on your Apple device"
            )
        if not state.get("isDeviceConsentedForPCS"):
            call("POST", "enableDeviceConsentForPCS", workflow)
            LOGGER.info(
                "Approve the iCloud web access request on your Apple device (waiting %ss)",
                timeout_seconds,
            )
            deadline = time.monotonic() + timeout_seconds
            while not state.get("isDeviceConsentedForPCS"):
                if time.monotonic() > deadline:
                    raise PyiCloudFailedLoginException(
                        "Timed out waiting for the iCloud web access approval"
                    )
                time.sleep(3)
                state = call("POST", "requestWebAccessState", workflow)
        call("GET", "generateSessionIdToken")

        pcs = {"appName": app_name, "isFinalAttempt": False, **workflow}
        result = call("POST", "requestPCS", {"derivedFromUserAction": True, **pcs})
        for _ in range(10):
            if result.get("status") == "success":
                break
            time.sleep(3)
            result = call("POST", "requestPCS", {"derivedFromUserAction": False, **pcs})
        LOGGER.debug(
            "requestPCS: status=%s message=%s", result.get("status"), result.get("message")
        )
        if result.get("status") != "success":
            LOGGER.warning(
                "iCloud did not confirm web access to %s data (status=%s); "
                "downloads may fail with ACCESS_DENIED",
                app_name,
                result.get("status"),
            )

    def _get_webservice_url(self, ws_key: str) -> str:
        """Get webservice URL, raise an exception if not exists."""
        if self._webservices.get(ws_key) is None:
            raise PyiCloudServiceNotActivatedException("Webservice not available", ws_key)
        return typing.cast(str, self._webservices[ws_key]["url"])

    @property
    def photos(self) -> PhotosService:
        """Gets the 'Photo' service, deferring indexing checks until library selection."""
        if not self._photos:
            service_root = self._get_webservice_url("ckdatabasews")
            self._photos = PhotosService(
                service_root,
                self.session,
                self.params,
                ignore_indexing_state=self.ignore_indexing_state,
                check_indexing_state=False,
            )
        return self._photos

    def __unicode__(self) -> str:
        return f"iCloud API: {self.apple_id}"

    def __str__(self) -> str:
        as_unicode = self.__unicode__()
        return as_unicode

    def __repr__(self) -> str:
        return f"<{str(self)}>"
