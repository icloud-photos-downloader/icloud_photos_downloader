"""Handles username/password authentication and two-step authentication"""

import logging
import sys
import time
from contextlib import contextmanager
from functools import partial
from typing import Any, Callable, Dict, Iterator, List, Mapping, Tuple

from icloudpd.login_confirmation import LoginConfirmation
from icloudpd.mfa_provider import MFAProvider
from icloudpd.password_provider import PasswordProvider
from icloudpd.status import Status, StatusExchange
from pyicloud_ipd.base import PyiCloudService
from pyicloud_ipd.exceptions import PyiCloudFailedLoginException, PyiCloudFailedMFAException


def prompt_int_range(message: str, default: str, min_val: int, max_val: int) -> int:
    """Prompt user for integer input within a range, similar to click.IntRange"""
    while True:
        try:
            from foundation.string_utils import strip

            response = strip(input(f"{message} [{default}]: ")) or default
            value = int(response)
            if min_val <= value <= max_val:
                return value
            else:
                print(f"Invalid input: {value} is not in the range {min_val}-{max_val}")
        except ValueError:
            print(f"Invalid input: '{response}' is not a valid integer")


def prompt_string(message: str) -> str:
    """Prompt user for string input"""
    return input(f"{message}: ")


@contextmanager
def exit_without_input(logger: logging.Logger) -> Iterator[None]:
    """Without a terminal, e.g. in cron or a detached container, a prompt can't be answered"""
    try:
        yield
    except EOFError:
        echo("")  # the prompt left the line open
        logger.error(
            "No code was entered: there is no terminal, or its input was closed. Run icloudpd with "
            "--auth-only and the same --cookie-directory in a terminal to sign in again. Two-factor "
            "codes can also be entered in the web UI (--mfa-provider webui)"
        )
        sys.exit(1)


# Pure validation functions for 2FA input
def is_empty_string(input: str) -> bool:
    """Check if input is empty string"""
    return input == ""


def is_valid_device_index(input: str, device_count: int, alphabet: str) -> bool:
    """Check if input is a valid device index"""
    is_single_char = len(input) == 1
    is_in_alphabet = input in alphabet
    is_valid_index = alphabet.index(input) <= device_count - 1 if input in alphabet else False

    return is_single_char and is_in_alphabet and is_valid_index


def is_valid_six_digit_code(input: str) -> bool:
    """Check if input is a valid six-digit code"""
    return len(input) == 6 and input.isdigit()


def echo(message: str) -> None:
    """Print message to stdout, similar to click.echo"""
    print(message)


def authenticator(
    logger: logging.Logger,
    domain: str,
    password_providers: Dict[str, Tuple[Callable[[str], str | None], Callable[[str, str], None]]],
    mfa_provider: MFAProvider,
    status_exchange: StatusExchange,
    username: str,
    notificator: Callable[..., None],
    response_observer: Callable[[Mapping[str, Any]], None] | None = None,
    cookie_directory: str | None = None,
    client_id: str | None = None,
    adp_web_access: bool = False,
    ignore_indexing_state: bool = False,
    mfa_auto_push: bool = True,
    login_confirmation: LoginConfirmation = LoginConfirmation.NONE,
) -> PyiCloudService:
    """Authenticate with iCloud username and password"""
    logger.debug("Authenticating...")
    valid_password: List[str] = []
    password_sources: List[str] = []
    login_confirmed: List[bool] = []

    def password_provider(username: str, valid_password: List[str]) -> str | None:
        for name, _pair in password_providers.items():
            reader, _ = _pair
            password = reader(username)
            if password:
                valid_password.append(password)
                password_sources.append(name)
                return password
        return None

    def confirmed_password_provider(
        username: str, valid_password: List[str], login_confirmed: List[bool]
    ) -> str | None:
        # PyiCloudService asks for the password only when a fresh login is needed, so this is the
        # last moment before credentials are sent to Apple. It asks once for every login, also
        # when the session expires during the run, so one confirmation never covers two of them
        request_login_confirmation_web(logger, status_exchange, username, notificator)
        login_confirmed.append(True)
        return password_provider(username, valid_password)

    try:
        icloud = PyiCloudService(
            domain,
            username,
            partial(confirmed_password_provider, username, valid_password, login_confirmed)
            if login_confirmation == LoginConfirmation.WEBUI
            else partial(password_provider, username, valid_password),
            response_observer,
            cookie_directory=cookie_directory,
            client_id=client_id,
            ignore_indexing_state=ignore_indexing_state,
        )
    except PyiCloudFailedLoginException as error:
        # which provider gave the password Apple refused, for the hints after the error (#1348)
        error.password_provider = password_sources[-1] if password_sources else None
        raise

    if not icloud:
        raise NotImplementedError("None of providers gave password")

    if valid_password:
        # save valid password to all providers
        for _, _pair in password_providers.items():
            _, writer = _pair
            writer(username, valid_password[0])

    if icloud.requires_2fa:
        logger.info("Two-factor authentication is required (2fa)")
        # Whoever just pressed Start, or entered the password or a code in the web UI, was notified
        # before that, and gets the form for the code in the same place
        somebody_there = (
            bool(login_confirmed)
            or password_sources[-1:] == [PasswordProvider.WEBUI.value]
            or status_exchange.is_attended()
        )
        if not (somebody_there and mfa_provider == MFAProvider.WEBUI):
            notificator()
        if mfa_provider == MFAProvider.WEBUI:
            request_2fa_web(icloud, logger, status_exchange)
        else:
            with exit_without_input(logger):
                request_2fa(icloud, logger, mfa_auto_push)

    elif icloud.requires_2sa:
        logger.info("Two-step authentication is required (2sa)")
        # The code is only asked for in the terminal, also with --mfa-provider webui
        notificator(webui=False)
        with exit_without_input(logger):
            request_2sa(icloud, logger)

    if adp_web_access:
        icloud.request_pcs_consent("photos")

    return icloud


def request_login_confirmation_web(
    logger: logging.Logger,
    status_exchange: StatusExchange,
    username: str,
    notificator: Callable[..., None],
) -> None:
    """Wait for the user to start sign-in from Webui, so MFA prompts only arrive when expected."""
    logger.info(f"Session expired for {username}, waiting for sign-in confirmation in WebUI")
    # when a session expires during a run, nothing says that the password from the web UI was
    # accepted; see get_password_from_webui
    status_exchange.replace_status(Status.CHECKING_PASSWORD, Status.NO_INPUT_NEEDED)
    if not status_exchange.replace_status(Status.NO_INPUT_NEEDED, Status.NEED_LOGIN_CONFIRMATION):
        raise PyiCloudFailedLoginException(
            f"Expected NO_INPUT_NEEDED, but got {status_exchange.get_status()}"
        )
    # Nobody has to be called when sign-in is retried right after an attempt in the web UI
    if not status_exchange.is_attended():
        notificator(webui=True, confirmation_needed=True)

    # wait for input
    while not status_exchange.replace_status(Status.LOGIN_CONFIRMED, Status.NO_INPUT_NEEDED):
        time.sleep(1)
    logger.info("Sign-in confirmed in WebUI")


def request_security_key(
    icloud: PyiCloudService, logger: logging.Logger, challenge: Mapping[str, Any]
) -> None:
    """Confirm the login with a security key (FIDO) registered to the account."""
    key_names = ", ".join(challenge.get("keyNames") or [])
    logger.info("This account uses security keys instead of codes")
    names_hint = f" ({key_names})" if key_names else ""
    echo(f"Plug in a security key{names_hint} and touch it")
    if not icloud.confirm_security_key(challenge):
        raise PyiCloudFailedMFAException("Failed to verify the security key")
    logger.info(
        "Great, you're all set up. The script can now be run without "
        "user interaction until 2FA expires."
    )


def request_2sa(icloud: PyiCloudService, logger: logging.Logger) -> None:
    """Request two-step authentication. Prompts for SMS or device"""
    devices = icloud.trusted_devices
    devices_count = len(devices)
    device_index: int = 0
    if devices_count > 0:
        for i, device in enumerate(devices):
            number = device["phoneNumber"]
            alt_name = f"SMS to {number}"
            name = device.get("deviceName", alt_name)
            echo(f"  {i}: {name}")

        device_index = prompt_int_range("Please choose an option:", "0", 0, devices_count - 1)

    device = devices[device_index]
    if not icloud.send_verification_code(device):
        logger.error("Failed to send two-step authentication code")
        sys.exit(1)

    code = prompt_string("Please enter two-step authentication code")
    if not icloud.validate_verification_code(device, code):
        logger.error("Failed to verify two-step authentication code")
        sys.exit(1)
    logger.info(
        "Great, you're all set up. The script can now be run without "
        "user interaction until 2SA expires.\n"
        "You can set up email notifications for when "
        "the two-step authentication expires.\n"
        "(Use --help to view information about SMTP options.)"
    )


def request_2fa(icloud: PyiCloudService, logger: logging.Logger, auto_push: bool = True) -> None:
    """Request two-factor authentication."""
    devices = icloud.get_trusted_phone_numbers()

    # Accounts with security keys (FIDO) list no trusted phone numbers and get no code
    if not devices:
        security_key_challenge = icloud.get_security_key_challenge()
        if security_key_challenge:
            request_security_key(icloud, logger, security_key_challenge)
            return

    # Trigger push notification to trusted devices before prompting for code.
    # Apple's auth flow (2026+) requires a PUT to /verify/trusteddevice/securitycode
    # to initiate code delivery. Failure is non-fatal — the user can still enter
    # a code if it arrives via another path.
    # With --mfa-no-auto-push the push is skipped, so a device is not prompted
    # when the code is going to be sent by SMS instead. Without a trusted phone
    # number there is no SMS to choose, so the push is sent anyway.
    if not auto_push and devices:
        logger.debug("2FA push notification skipped (--mfa-no-auto-push)")
        logger.info(
            "No prompt was sent to your Apple devices. Pick a phone number to get a text message, "
            "or get a code on a device (Settings > your name > Sign-In & Security > "
            "Get Verification Code)"
        )
    elif not icloud.trigger_push_notification():
        logger.debug("Failed to trigger 2FA push notification, continuing anyway")
    else:
        if not auto_push:
            logger.debug("--mfa-no-auto-push ignored: no trusted phone number to send an SMS to")
        logger.debug("2FA push notification triggered")

    devices_count = len(devices)
    device_index_alphabet = "abcdefghijklmnopqrstuvwxyz"
    if devices_count > 0:
        if devices_count > len(device_index_alphabet):
            raise PyiCloudFailedMFAException("Too many trusted devices for authentication")

        for i, device in enumerate(devices):
            echo(f"  {device_index_alphabet[i]}: {device.obfuscated_number}")

        index_str = f"..{device_index_alphabet[devices_count - 1]}" if devices_count > 1 else ""
        index_or_code: str = ""
        while True:
            from foundation.string_utils import strip_and_lower

            index_or_code = strip_and_lower(
                prompt_string(
                    f"Please enter two-factor authentication code or device index ({device_index_alphabet[0]}{index_str}) to send SMS with a code"
                )
            )

            # Use pure validation functions
            if is_empty_string(index_or_code):
                echo("Empty string. Try again")
                continue

            if is_valid_device_index(index_or_code, devices_count, device_index_alphabet):
                break

            if is_valid_six_digit_code(index_or_code):
                break

            # Handle invalid input cases
            if len(index_or_code) == 1:
                echo(f"Invalid index, should be ({device_index_alphabet[0]}{index_str}). Try again")
                continue
            elif len(index_or_code) == 6:
                echo("Invalid code, should be six digits. Try again")
                continue

            echo(
                f"Should be index ({device_index_alphabet[0]}{index_str}) or six-digit code. Try again"
            )

        if index_or_code in device_index_alphabet:
            # need to send code
            device_index = device_index_alphabet.index(index_or_code)
            device = devices[device_index]
            if not icloud.send_2fa_code_sms(device.id):
                raise PyiCloudFailedMFAException("Failed to send two-factor authentication code")
            while True:
                from foundation.string_utils import strip

                code: str = strip(
                    prompt_string(
                        "Please enter two-factor authentication code that you received over SMS"
                    )
                )
                if len(code) == 6 and code.isdigit():
                    break
                echo("Invalid code, should be six digits. Try again")

            if not icloud.validate_2fa_code_sms(device.id, code):
                raise PyiCloudFailedMFAException("Failed to verify two-factor authentication code")
        else:
            if not icloud.validate_2fa_code(index_or_code):
                raise PyiCloudFailedMFAException("Failed to verify two-factor authentication code")
    else:
        while True:
            from foundation.string_utils import strip

            code = strip(prompt_string("Please enter two-factor authentication code"))
            if len(code) == 6 and code.isdigit():
                break
            echo("Invalid code, should be six digits. Try again")
        if not icloud.validate_2fa_code(code):
            raise PyiCloudFailedMFAException("Failed to verify two-factor authentication code")
    logger.info(
        "Great, you're all set up. The script can now be run without "
        "user interaction until 2FA expires.\n"
        "You can set up email notifications for when "
        "the two-factor authentication expires.\n"
        "(Use --help to view information about SMTP options.)"
    )


def request_2fa_web(
    icloud: PyiCloudService, logger: logging.Logger, status_exchange: StatusExchange
) -> None:
    """Request two-factor authentication through Webui."""
    # Trigger push notification to trusted devices before prompting for code.
    # Apple's auth flow (2026+) requires a PUT to /verify/trusteddevice/securitycode
    # to initiate code delivery. Failure is non-fatal — the user can still enter
    # a code if it arrives via another path.
    if not icloud.trigger_push_notification():
        logger.debug("Failed to trigger 2FA push notification, continuing anyway")
    else:
        logger.debug("2FA push notification triggered")

    if not status_exchange.replace_status(Status.NO_INPUT_NEEDED, Status.NEED_MFA):
        raise PyiCloudFailedMFAException(
            f"Expected NO_INPUT_NEEDED, but got {status_exchange.get_status()}"
        )

    # wait for input
    while True:
        status = status_exchange.get_status()
        if status == Status.NEED_MFA:
            time.sleep(1)
            continue
        else:
            pass

        if status_exchange.replace_status(Status.SUPPLIED_MFA, Status.CHECKING_MFA):
            code = status_exchange.get_payload()
            if not code:
                raise PyiCloudFailedMFAException(
                    "Internal error: did not get code for SUPPLIED_MFA status"
                )

            if not icloud.validate_2fa_code(code):
                if status_exchange.set_error("Failed to verify two-factor authentication code"):
                    # that will loop forever
                    # TODO give user an option to restart auth in case they missed code
                    continue
                else:
                    raise PyiCloudFailedMFAException("Failed to chage status of invalid code")
            else:
                status_exchange.replace_status(Status.CHECKING_MFA, Status.NO_INPUT_NEEDED)  # done

                logger.info(
                    "Great, you're all set up. The script can now be run without "
                    "user interaction until 2FA expires.\n"
                    "You can set up email notifications for when "
                    "the two-factor authentication expires.\n"
                    "(Use --help to view information about SMTP options.)"
                )
                return
        else:
            raise PyiCloudFailedMFAException("Failed to change status")
