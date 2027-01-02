#!/usr/bin/env python
"""Main script that uses Click to parse command-line arguments"""

import copy
import datetime
import fnmatch
import getpass
import itertools
import json
import logging
import math
import os
import re
import subprocess
import sys
import time
import typing
import urllib
from functools import partial, singledispatch
from logging import Logger
from multiprocessing import freeze_support
from pathlib import Path
from threading import Thread
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    NamedTuple,
    Sequence,
    Tuple,
)

from keyring.errors import KeyringError
from requests.exceptions import (
    ChunkedEncodingError,
    ContentDecodingError,
    RequestException,
    StreamConsumedError,
    UnrewindableBodyError,
)
from tqdm import tqdm
from tqdm.contrib.logging import logging_redirect_tqdm
from tzlocal import get_localzone

from foundation.core import identity, map_, partial_1_1
from icloudpd import download, exif_datetime
from icloudpd.activity import activity_log
from icloudpd.authentication import authenticator
from icloudpd.autodelete import autodelete_photos
from icloudpd.autodelete_manifest import AutoDeleteLockError, AutoDeleteManifest
from icloudpd.config import GlobalConfig, UserConfig
from icloudpd.counter import Counter
from icloudpd.email_notifications import send_2sa_notification
from icloudpd.filename_policies import build_filename_with_policies, create_filename_builder
from icloudpd.log_level import LogLevel
from icloudpd.logger import LastErrors
from icloudpd.login_confirmation import LoginConfirmation
from icloudpd.mfa_provider import MFAProvider
from icloudpd.password_provider import PasswordProvider
from icloudpd.paths import clean_windows_filename, local_download_path, remove_unicode_chars
from icloudpd.prune import PruneSnapshot, file_record, library_photo_ids
from icloudpd.server import serve_app
from icloudpd.status import Status, StatusExchange
from icloudpd.string_helpers import parse_timestamp_or_timedelta, truncate_middle
from icloudpd.xmp_sidecar import InvalidXMPError, SidecarTracker, generate_xmp_file
from pyicloud_ipd.asset_version import add_suffix_to_filename, calculate_version_filename
from pyicloud_ipd.base import PyiCloudService
from pyicloud_ipd.exceptions import (
    PyiCloudAPIResponseException,
    PyiCloudConnectionErrorException,
    PyiCloudException,
    PyiCloudFailedLoginException,
    PyiCloudFailedMFAException,
    PyiCloudServiceNotActivatedException,
    PyiCloudServiceUnavailableException,
)
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.item_type import AssetItemType  # fmt: skip
from pyicloud_ipd.live_photo_mov_filename_policy import LivePhotoMovFilenamePolicy
from pyicloud_ipd.raw_policy import RawTreatmentPolicy
from pyicloud_ipd.services.photos import (
    PhotoAlbum,
    PhotoAsset,
    PhotoLibrary,
    apply_file_match_policy,
)
from pyicloud_ipd.utils import (
    disambiguate_filenames,
    get_password_from_keyring,
    size_to_suffix,
    store_password_in_keyring,
)
from pyicloud_ipd.version_size import AssetVersionSize, LivePhotoVersionSize

freeze_support()  # fmt: skip # fixing tqdm on macos


def build_filename_cleaner(keep_unicode: bool) -> Callable[[str], str]:
    """Build filename cleaner based on unicode preference.

    Args:
        keep_unicode: If True, preserve Unicode characters. If False, remove non-ASCII characters.

    Returns:
        Function that processes filenames according to unicode preference.
        Note: Basic filesystem character cleaning (clean_filename) is always applied in calculate_filename.
    """
    if keep_unicode:
        # Only basic cleaning is needed (already applied in calculate_filename)
        return identity
    else:
        # Apply unicode removal in addition to basic cleaning
        return remove_unicode_chars


def lp_filename_concatinator(filename: str) -> str:
    """Generate concatenator-style live photo filename, adding HEVC suffix for HEIC files"""
    import os

    from foundation.core import compose
    from foundation.string_utils import endswith, lower

    name, ext = os.path.splitext(filename)
    if not ext:
        return filename

    is_heic = compose(endswith(".heic"), lower)(ext)
    return name + ("_HEVC.MOV" if is_heic else ".MOV")


def add_size_suffix(path: str, size: int) -> str:
    """The path for another photo with the same name: IMG_1.HEIC becomes IMG_1-123.HEIC.

    Only looks for the dot in the file name. A name without one gets the suffix at the end; a dot in a
    folder name must not be used instead, and no suffix at all would make the second photo look as if it
    was already downloaded."""
    directory, name = os.path.split(path)
    stem, dot, extension = name.rpartition(".")
    return os.path.join(directory, f"{stem}-{size}.{extension}" if dot else f"{name}-{size}")


def lp_filename_original(filename: str) -> str:
    """Generate original-style live photo filename by replacing extension with .MOV"""
    from foundation.string_utils import replace_extension

    replace_with_mov = replace_extension(".MOV")
    return replace_with_mov(filename)


def ask_password_in_console(_user: str) -> str | None:
    return getpass.getpass(f"iCloud Password for {_user}:")


def get_password_from_webui(
    logger: Logger,
    status_exchange: StatusExchange,
    notificator: Callable[[], None],
    _user: str,
) -> str | None:
    """Request password through Webui."""
    # when a session expires during a run, nothing says that the password was accepted; being
    # asked for one again means that it was, because a refused one restarts the sign-in
    status_exchange.replace_status(Status.CHECKING_PASSWORD, Status.NO_INPUT_NEEDED)
    if not status_exchange.replace_status(Status.NO_INPUT_NEEDED, Status.NEED_PASSWORD):
        logger.error("Expected NO_INPUT_NEEDED, but got something else")
        return None

    # Notify before the wait, which lasts until somebody opens the web UI, unless the password is
    # asked again right after an attempt there
    logger.info("Waiting for the iCloud password in the web UI")
    if not status_exchange.is_attended():
        notificator()

    # wait for input
    while True:
        status = status_exchange.get_status()
        if status == Status.NEED_PASSWORD:
            time.sleep(1)
        else:
            break
    if status_exchange.replace_status(Status.SUPPLIED_PASSWORD, Status.CHECKING_PASSWORD):
        password = status_exchange.get_payload()
        if not password:
            logger.error("Internal error: did not get password for SUPPLIED_PASSWORD status")
            status_exchange.replace_status(
                Status.CHECKING_PASSWORD, Status.NO_INPUT_NEEDED
            )  # TODO Error
            return None
        return password

    return None  # TODO


def update_password_status_in_webui(status_exchange: StatusExchange, _u: str, _p: str) -> None:
    status_exchange.replace_status(Status.CHECKING_PASSWORD, Status.NO_INPUT_NEEDED)


# passwords that are the same every time they are read; the others are typed by somebody
STORED_PASSWORDS = (PasswordProvider.PARAMETER, PasswordProvider.KEYRING)

# Apple's code when it refuses the password (#1348, #1240)
WRONG_PASSWORD_CODE = "-20101"


def apple_service_error(error: PyiCloudFailedLoginException) -> Tuple[str, str] | None:
    """Apple's own message and code for a refused sign-in, when its answer has them"""
    cause = next(
        (arg for arg in error.args[1:] if isinstance(arg, PyiCloudAPIResponseException)), None
    )
    if cause is None:
        return None
    try:
        service_error = json.loads(cause.reason)["serviceErrors"][0]
        message = service_error.get("message")
        code = service_error.get("code") or cause.code
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None
    if not message:
        return None
    return str(message), str(code)


def apple_sign_in_error(error: PyiCloudFailedLoginException) -> str:
    """One readable line for a failed sign-in, with Apple's own message when it gave one (#1348)"""
    message = str(error.args[0]) if error.args else "Sign-in failed"
    service_error = apple_service_error(error)
    if service_error is not None:
        apple_message, apple_code = service_error
        return f'{message} Apple says: "{apple_message}" ({apple_code})'
    cause = next(
        (arg for arg in error.args[1:] if isinstance(arg, PyiCloudAPIResponseException)), None
    )
    if cause is None:
        return message
    return f"{message} Apple's answer: {cause}"


def log_sign_in_hints(
    logger: logging.Logger,
    user_config: UserConfig,
    error: PyiCloudFailedLoginException,
    asks_in_webui: bool = False,
) -> None:
    """What to try after Apple refused the password"""
    if error.password_provider == PasswordProvider.KEYRING.value and not asks_in_webui:
        logger.info(
            "The password came from the keyring and may be out of date; remove it with "
            "`icloud --username %s --delete-from-keyring` and run icloudpd again to enter it",
            user_config.username,
        )
    logger.info(
        "If the password is right, deleting the saved session in %s and signing in again can help",
        os.path.expanduser(user_config.cookie_directory),
    )


# Apple's answer can be a whole HTML page; the log has it in full
MAX_WEBUI_ERROR_LENGTH = 300


def error_for_webui(status_exchange: StatusExchange, error: str) -> str:
    """The error without the Apple ID, which --webui-api doesn't give away, and not too long"""
    username = status_exchange.get_current_user()
    if username:
        # before cutting, which could leave a part of it; Apple may answer in another case
        error = re.sub(re.escape(username), "***", error, flags=re.IGNORECASE)
    error = " ".join(error.split())
    if len(error) > MAX_WEBUI_ERROR_LENGTH:
        error = error[: MAX_WEBUI_ERROR_LENGTH - 1].rstrip() + "…"
    return error


def update_auth_error_in_webui(status_exchange: StatusExchange, error: str) -> bool:
    return status_exchange.set_error(error_for_webui(status_exchange, error))


def show_failed_run_in_webui(status_exchange: StatusExchange, error: str) -> None:
    """Say why the run failed, instead of the result of an earlier one, until the next run"""
    progress = status_exchange.get_progress()
    # the page hides the message behind the progress of a download that was interrupted halfway
    progress.reset()
    progress.photos_last_message = f"Sync failed: {error_for_webui(status_exchange, error)}"


# def get_click_param_by_name(_name: str, _params: List[Parameter]) -> Optional[Parameter]:
#     _with_password = [_p for _p in _params if _name in _p.name]
#     if len(_with_password) == 0:
#         return None
#     return _with_password[0]


def dummy_password_writter(_u: str, _p: str) -> None:
    pass


def keyring_password_reader(logger: Logger) -> Callable[[str], str | None]:
    def _intern(username: str) -> str | None:
        try:
            return get_password_from_keyring(username)
        except KeyringError as e:
            # e.g. a locked or missing keyring on a headless machine: try the next provider
            logger.warning(f"Could not read password from keyring: {type(e).__name__}: {e}")
            return None

    return _intern


def keyring_password_writter(logger: Logger) -> Callable[[str, str], None]:
    def _intern(username: str, password: str) -> None:
        try:
            store_password_in_keyring(username, password)
        except Exception:
            logger.warning("Password was not saved to keyring")

    return _intern


def skip_created_generator(
    name: str, formatted: str | None
) -> datetime.datetime | datetime.timedelta | None:
    """Converts ISO dates to datetime and interval in days to timeinterval using supplied name as part of raised exception in case of the error"""
    if formatted is None:
        return None
    result = parse_timestamp_or_timedelta(formatted)
    if result is None:
        raise ValueError(f"{name} parameter did not parse ISO timestamp or interval successfully")
    if isinstance(result, datetime.datetime):
        return ensure_tzinfo(get_localzone(), result)
    return result


def ensure_tzinfo(tz: datetime.tzinfo, input: datetime.datetime) -> datetime.datetime:
    if input.tzinfo is None:
        # attach tz; astimezone() would read the naive time in the system time zone instead
        return input.replace(tzinfo=tz)
    return input


# Must import the constants object so that we can mock values in tests.


def create_logger(config: GlobalConfig) -> logging.Logger:
    logging.basicConfig(
        format="%(asctime)s %(levelname)-8s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    logger = logging.getLogger("icloudpd")
    library_logger = logging.getLogger("pyicloud_ipd")
    for handler in [handler for handler in logger.handlers if isinstance(handler, LastErrors)]:
        logger.removeHandler(handler)  # the logger instance is shared between tests
    logger.propagate = not config.only_print_filenames
    logger.disabled = False
    if config.only_print_filenames:
        # stdout is the list of filenames, so nothing is logged there. The errors are kept for
        # run_with_configs: without them, nobody can see why a run failed
        logger.setLevel(logging.ERROR)
        logger.addHandler(LastErrors())
        # stdout is the list of filenames: only the library's warnings and errors, as before
        # (set explicitly, because the logger instances are shared between tests)
        library_logger.setLevel(logging.WARNING)
        logging.getLogger("pyicloud_ipd.http").setLevel(logging.NOTSET)
        logging.getLogger("pyicloud_ipd.session").setLevel(logging.NOTSET)
    else:
        if config.log_level == LogLevel.DEBUG:
            level = logging.DEBUG
        elif config.log_level == LogLevel.INFO:
            level = logging.INFO
        elif config.log_level == LogLevel.ERROR:
            level = logging.ERROR
        else:
            # Developer's error - not an exhaustive match
            raise ValueError(f"Unsupported logging level {config.log_level}")
        logger.setLevel(level)
        # The iCloud library logs under its own name; without a level it stays at WARNING and
        # its debug lines (e.g. the indexing state retries) never show (#1488)
        library_logger.setLevel(level)
        # Per request it logs the request, the response headers and body (session tokens) and
        # that it saved the session: keep that out of the output, also at the default debug level.
        # This holds the whole pyicloud_ipd.session logger at INFO on purpose: its only debug
        # lines are the two per-request "saved" lines
        quiet = max(level, logging.INFO)
        logging.getLogger("pyicloud_ipd.http").setLevel(quiet)
        logging.getLogger("pyicloud_ipd.session").setLevel(quiet)
    return logger


def run_with_configs(global_config: GlobalConfig, user_configs: Sequence[UserConfig]) -> int:
    """Run the application with the new configuration system"""

    # Create shared logger
    logger = create_logger(global_config)

    # Create shared status exchange for web server and progress tracking
    shared_status_exchange = StatusExchange()

    # Check if any user needs web server (webui for MFA, passwords, or login confirmation)
    needs_web_server = (
        global_config.mfa_provider == MFAProvider.WEBUI
        or global_config.login_confirmation == LoginConfirmation.WEBUI
        or any(provider == PasswordProvider.WEBUI for provider in global_config.password_providers)
    )

    if global_config.webui_api and not needs_web_server:
        logger.warning(
            "--webui-api has no effect: the web server only starts when 'webui' is the MFA provider, "
            "a password provider or the login confirmation"
        )

    # Start web server ONCE if needed, outside all loops
    if needs_web_server:
        logger.info("Starting web server for WebUI authentication...")
        server_thread = Thread(
            target=serve_app,
            daemon=True,
            args=[logger, shared_status_exchange, global_config.webui_host],
        )
        server_thread.start()

    for user_config in user_configs:
        for warning in keep_icloud_recent_days_warnings(user_config):
            logger.warning(warning)
        for warning in delete_after_download_warnings(user_config):
            logger.warning(warning)

    # Check if we're in watch mode
    activity_log.enabled = global_config.webui_api and needs_web_server
    watch_interval = global_config.watch_with_interval

    if not watch_interval:
        # No watch mode - process each user once and exit
        result = _run_pass(global_config, user_configs, logger, shared_status_exchange)
        if result != 0:
            for handler in logger.handlers:
                if isinstance(handler, LastErrors):
                    handler.show()
        return result
    else:
        # Watch mode - infinite loop processing all users, then wait
        skip_bar = not os.environ.get("FORCE_TQDM") and (
            global_config.only_print_filenames
            or global_config.no_progress_bar
            or not sys.stdout.isatty()
        )

        while True:
            # Process all user configs in this iteration
            result = _run_pass(global_config, user_configs, logger, shared_status_exchange)

            # If any critical operation (auth-only, list commands) succeeded, exit
            if result == 0:
                first_user = user_configs[0] if user_configs else None
                if first_user and (
                    first_user.auth_only or first_user.list_albums or first_user.list_libraries
                ):
                    return 0

            # Wait for the watch interval before next iteration
            # Clear current user during wait period to avoid misleading UI
            shared_status_exchange.clear_current_user()
            logger.info(f"Waiting for {watch_interval} sec...")
            interval: Sequence[int] = range(watch_interval)
            iterable: Sequence[int] = (
                interval
                if skip_bar
                else typing.cast(
                    Sequence[int],
                    tqdm(
                        iterable=interval,
                        desc="Waiting...",
                        ascii=True,
                        leave=False,
                        dynamic_ncols=True,
                    ),
                )
            )
            for counter in iterable:
                # Update shared status exchange with wait progress
                shared_status_exchange.get_progress().waiting = watch_interval - counter
                if shared_status_exchange.get_progress().resume:
                    shared_status_exchange.get_progress().reset()
                    break
                time.sleep(1)


def _run_pass(
    global_config: GlobalConfig,
    user_configs: Sequence[UserConfig],
    logger: logging.Logger,
    shared_status_exchange: StatusExchange,
) -> int:
    """One pass over all users, flagged as running for the status API (also during sign-in and listing)."""
    progress = shared_status_exchange.get_progress()
    progress.waiting = 0  # the wait of the previous interval is over
    progress.cancel = False  # pressed after the previous pass had ended: not meant for this one
    progress.running = True
    try:
        return _process_all_users_once(global_config, user_configs, logger, shared_status_exchange)
    finally:
        progress.running = False


def _process_all_users_once(
    global_config: GlobalConfig,
    user_configs: Sequence[UserConfig],
    logger: logging.Logger,
    shared_status_exchange: StatusExchange,
) -> int:
    """Process all user configs once (used by both single run and watch mode)"""

    # Set global config and all user configs to status exchange once, before processing
    shared_status_exchange.set_global_config(global_config)
    shared_status_exchange.set_user_configs(user_configs)

    for user_config in user_configs:
        with logging_redirect_tqdm():
            # Use shared status exchange instead of creating new ones per user
            status_exchange = shared_status_exchange

            notificator = partial(
                notificator_builder,
                logger,
                user_config.username,
                user_config.smtp_username,
                user_config.smtp_password,
                user_config.smtp_host,
                user_config.smtp_port,
                user_config.smtp_no_tls,
                user_config.notification_email,
                user_config.notification_email_from,
                str(user_config.notification_script) if user_config.notification_script else None,
                webui=global_config.mfa_provider == MFAProvider.WEBUI,
                webui_url=global_config.webui_url,
            )

            # Set up password providers with proper function replacements
            password_providers_dict: Dict[
                PasswordProvider, Tuple[Callable[[str], str | None], Callable[[str, str], None]]
            ] = {}

            for provider in global_config.password_providers:
                if provider == PasswordProvider.WEBUI:
                    password_providers_dict[provider] = (
                        partial(
                            get_password_from_webui,
                            logger,
                            status_exchange,
                            # Whoever pressed Start was notified right before, and gets the form
                            # for the password in the same place
                            (lambda: None)
                            if global_config.login_confirmation == LoginConfirmation.WEBUI
                            else partial(notificator, webui=True, password_needed=True),
                        ),
                        partial(update_password_status_in_webui, status_exchange),
                    )
                elif provider == PasswordProvider.CONSOLE:
                    password_providers_dict[provider] = (
                        ask_password_in_console,
                        dummy_password_writter,
                    )
                elif provider == PasswordProvider.KEYRING:
                    password_providers_dict[provider] = (
                        keyring_password_reader(logger),
                        keyring_password_writter(logger),
                    )
                elif provider == PasswordProvider.PARAMETER:

                    def create_constant_password_provider(
                        password: str | None,
                    ) -> Callable[[str], str | None]:
                        def password_provider(_username: str) -> str | None:
                            return password

                        return password_provider

                    password_providers_dict[provider] = (
                        create_constant_password_provider(user_config.password),
                        dummy_password_writter,
                    )

            # Only set current user - global config and user configs are already set
            status_exchange.set_current_user(user_config.username)

            # Web server is now started once outside the user loop - no need to start it here

            # Set up filename processors directly since we don't have click context
            # filename_cleaner was removed from services and should be passed explicitly to functions that need it

            # Set up live photo filename generator directly
            lp_filename_generator = (
                lp_filename_original
                if user_config.live_photo_mov_filename_policy == LivePhotoMovFilenamePolicy.ORIGINAL
                else lp_filename_concatinator
            )

            # Set up filename cleaner based on user preference
            filename_cleaner = build_filename_cleaner(user_config.keep_unicode_in_filenames)

            # Create filename builder with pre-configured policy and cleaner
            filename_builder = create_filename_builder(
                user_config.file_match_policy, filename_cleaner
            )

            # Set up function builders
            passer = partial(
                where_builder,
                logger,
                user_config.skip_videos,
                user_config.skip_created_before,
                user_config.skip_created_after,
                user_config.skip_photos,
                filename_builder,
                skip_screenshots=user_config.skip_screenshots,
                exclude_filenames=user_config.exclude_filenames,
            )

            downloader = (
                partial(
                    download_builder,
                    logger,
                    user_config.folder_structure,
                    user_config.directory,
                    user_config.sizes,
                    user_config.force_size,
                    global_config.only_print_filenames,
                    user_config.set_exif_datetime,
                    user_config.skip_live_photos,
                    user_config.live_photo_size,
                    user_config.dry_run,
                    user_config.file_match_policy,
                    user_config.xmp_sidecar,
                    lp_filename_generator,
                    filename_builder,
                    user_config.align_raw,
                    temp_suffix=user_config.temp_suffix,
                    xmp_sidecar_only=user_config.xmp_sidecar_only,
                    live_photo_directory=user_config.live_photo_directory,
                    screenshot_directory=user_config.screenshot_directory,
                    video_directory=user_config.video_directory,
                    auto_delete_requested=user_config.auto_delete,
                )
                if user_config.directory is not None
                else (lambda _s, _c, _p, **_options: NOT_DOWNLOADED)
            )

            # Use core_single_run since we've disabled watch at this level
            logger.info(f"Processing user: {user_config.username}")
            result = core_single_run(
                logger,
                status_exchange,
                global_config,
                user_config,
                password_providers_dict,
                passer,
                downloader,
                notificator,
                lp_filename_generator,
            )

            # If any user config fails and we're not in watch mode, return the error code
            if result != 0:
                if not global_config.watch_with_interval:
                    return result
                else:
                    # In watch mode, log error and continue with next user
                    logger.error(
                        f"Error processing user {user_config.username}, continuing with next user..."
                    )

    return 0


def download_scope(
    global_config: GlobalConfig, user_config: UserConfig, library_object: PhotoLibrary
) -> str:
    """Shared account/library/output identity for pruning and auto-delete snapshots."""
    output_settings = {
        name: str(Path(directory).resolve())
        for name in ("live_photo_directory", "screenshot_directory", "video_directory")
        if (directory := getattr(user_config, name)) is not None
    }
    if user_config.xmp_sidecar_only:
        output_settings["xmp_sidecar_only"] = str(user_config.xmp_sidecar_only)
    return json.dumps(
        {
            "account": user_config.username.casefold(),
            "domain": global_config.domain,
            "zone": library_object.zone_id,
            "timezone": str(get_localzone()),
            "settings": output_settings
            | {
                name: str(getattr(user_config, name))
                for name in (
                    "sizes",
                    "force_size",
                    "folder_structure",
                    "xmp_sidecar",
                    "skip_live_photos",
                    "live_photo_size",
                    "live_photo_mov_filename_policy",
                    "align_raw",
                    "file_match_policy",
                    "keep_unicode_in_filenames",
                    "set_exif_datetime",
                )
            },
        },
        sort_keys=True,
    )


def load_auto_delete_manifest(
    logger: logging.Logger,
    global_config: GlobalConfig,
    user_config: UserConfig,
    library_object: PhotoLibrary,
) -> AutoDeleteManifest | None:
    """Filtered runs keep downloading without reading or advancing deletion state."""
    if not user_config.auto_delete:
        return None
    if (
        global_config.only_print_filenames
        or user_config.recent is not None
        or user_config.until_found is not None
        or user_config.albums
        or user_config.skip_created_before is not None
        or user_config.skip_created_after is not None
        or user_config.skip_photos
        or user_config.skip_videos
        or user_config.skip_screenshots
        or user_config.exclude_filenames
    ):
        logger.warning(
            "Skipping auto-delete: a complete unfiltered active-library scan is required"
        )
        return None
    if (
        user_config.ignore_indexing_state
        and library_object.indexing_state_ignored
        and not library_object.indexing_check_failed_on_missing_index
    ):
        logger.warning("Skipping auto-delete: iCloud is still indexing the library")
        return None
    try:
        return AutoDeleteManifest.open(
            Path(user_config.directory),
            download_scope(global_config, user_config, library_object),
            user_config.dry_run,
            additional_roots=(
                Path(directory)
                for directory in (
                    user_config.live_photo_directory,
                    user_config.screenshot_directory,
                    user_config.video_directory,
                )
                if directory is not None
            ),
            temp_suffix=user_config.temp_suffix,
        )
    except AutoDeleteLockError:
        raise
    except (OSError, ValueError) as error:
        logger.warning("Skipping auto-delete: %s", error)
        logger.debug("Auto-delete setup failed", exc_info=True)
        return None


def keep_icloud_recent_days_warnings(user_config: UserConfig) -> List[str]:
    """Options that leave assets in iCloud that --keep-icloud-recent-days would otherwise delete"""
    if user_config.keep_icloud_recent_days is None:
        return []
    warnings = []
    if user_config.recent is not None:
        warnings.append(
            f"--keep-icloud-recent-days is used with --recent {user_config.recent}: "
            f"only the first {user_config.recent} assets are checked, older assets are not deleted from iCloud"
        )
    if user_config.until_found is not None:
        warnings.append(
            f"--keep-icloud-recent-days is used with --until-found {user_config.until_found}: "
            "assets after the point where the run stops are not deleted from iCloud"
        )
    if user_config.skip_live_photos:
        warnings.append(
            "--keep-icloud-recent-days is used with --skip-live-photos: Live Photos are not "
            "deleted from iCloud, since their video is not downloaded"
        )
    return warnings


def delete_after_download_warnings(user_config: UserConfig) -> List[str]:
    """Options that leave assets in iCloud that --delete-after-download would otherwise delete"""
    if not user_config.delete_after_download:
        return []
    warnings = []
    if user_config.skip_live_photos:
        warnings.append(
            "--delete-after-download is used with --skip-live-photos: Live Photos are not "
            "deleted from iCloud, since their video is not downloaded"
        )
    return warnings


def _keep_live_photo_without_video(
    logger: logging.Logger, user_config: UserConfig, item: PhotoAsset
) -> bool:
    """True when --skip-live-photos left a Live Photo's video out, so deleting would lose it."""
    if user_config.skip_live_photos and any(
        isinstance(size, LivePhotoVersionSize) for size in item.versions
    ):
        logger.debug(
            "Not deleting %s from iCloud: it is a Live Photo and --skip-live-photos did not download its video",
            build_filename_with_policies(
                user_config.file_match_policy,
                build_filename_cleaner(user_config.keep_unicode_in_filenames),
                item,
            ),
        )
        return True
    return False


def notificator_builder(
    logger: logging.Logger,
    username: str,
    smtp_username: str | None,
    smtp_password: str | None,
    smtp_host: str,
    smtp_port: int,
    smtp_no_tls: bool,
    notification_email: str | None,
    notification_email_from: str | None,
    notification_script: str | None,
    webui: bool = False,
    password_needed: bool = False,
    webui_url: str | None = None,
    confirmation_needed: bool = False,
) -> None:
    try:
        if notification_script is not None:
            logger.debug("Executing notification script...")
            # ./notify.sh arrives here as notify.sh, which would only be searched in PATH
            if os.path.isfile(notification_script):
                notification_script = os.path.abspath(notification_script)
            subprocess.call([notification_script])
        else:
            pass
        if smtp_username is not None or notification_email is not None:
            send_2sa_notification(
                logger,
                username,
                smtp_username,
                smtp_password,
                smtp_host,
                smtp_port,
                smtp_no_tls,
                notification_email,
                notification_email_from,
                webui=webui,
                password_needed=password_needed,
                webui_url=webui_url,
                confirmation_needed=confirmation_needed,
            )
        else:
            pass
    except Exception as error:
        logger.error(
            "Notification of the required %s failed",
            "sign-in confirmation"
            if confirmation_needed
            else "password"
            if password_needed
            else "MFA",
        )
        logger.debug(error)


@singledispatch
def offset_to_datetime(offset: Any) -> datetime.datetime:
    raise NotImplementedError()


@offset_to_datetime.register(datetime.datetime)
def _(offset: datetime.datetime) -> datetime.datetime:
    return offset


@offset_to_datetime.register(datetime.timedelta)
def _(offset: datetime.timedelta) -> datetime.datetime:
    return datetime.datetime.now(get_localzone()) - offset


def matches_exclude_filename(filename: str, patterns: Sequence[str]) -> bool:
    """Whether the filename matches one of the --exclude-filename patterns, ignoring case"""
    return any(
        re.match(fnmatch.translate(pattern), filename, flags=re.IGNORECASE) for pattern in patterns
    )


def where_builder(
    logger: logging.Logger,
    skip_videos: bool,
    skip_created_before: datetime.datetime | datetime.timedelta | None,
    skip_created_after: datetime.datetime | datetime.timedelta | None,
    skip_photos: bool,
    filename_builder: Callable[[PhotoAsset], str],
    photo: PhotoAsset,
    *,
    skip_screenshots: bool = False,
    exclude_filenames: Sequence[str] = (),
) -> bool:
    if skip_videos and photo.item_type == AssetItemType.MOVIE:
        logger.debug(asset_type_skip_message(AssetItemType.IMAGE, filename_builder, photo))
        return False
    if skip_photos and photo.item_type == AssetItemType.IMAGE:
        logger.debug(asset_type_skip_message(AssetItemType.MOVIE, filename_builder, photo))
        return False

    if skip_screenshots and photo.is_screenshot:
        logger.debug(f"Skipping {filename_builder(photo)}, as it is a screenshot.")
        return False

    if skip_created_before is not None:
        temp_created_before = offset_to_datetime(skip_created_before)
        if photo.created < temp_created_before:
            logger.debug(skip_created_before_message(temp_created_before, photo, filename_builder))
            return False

    if skip_created_after is not None:
        temp_created_after = offset_to_datetime(skip_created_after)
        if photo.created > temp_created_after:
            logger.debug(skip_created_after_message(temp_created_after, photo, filename_builder))
            return False

    if exclude_filenames:
        filename = filename_builder(photo)
        if matches_exclude_filename(filename, exclude_filenames):
            logger.debug(f"Skipping {filename}, as it matches --exclude-filename.")
            return False

    return True


def skip_created_before_message(
    target_created_date: datetime.datetime,
    photo: PhotoAsset,
    filename_builder: Callable[[PhotoAsset], str],
) -> str:
    filename = filename_builder(photo)
    return f"Skipping {filename}, as it was created {photo.created}, before {target_created_date}."


def skip_created_after_message(
    target_created_date: datetime.datetime,
    photo: PhotoAsset,
    filename_builder: Callable[[PhotoAsset], str],
) -> str:
    filename = filename_builder(photo)
    return f"Skipping {filename}, as it was created {photo.created}, after {target_created_date}."


class DownloadResult(NamedTuple):
    downloaded: bool
    """at least one file was downloaded in this run and every requested file is on disk (what --delete-after-download acts on)"""
    present: bool
    """every requested file is on disk now, downloaded earlier or in this run"""
    created_paths: tuple[str, ...] = ()
    expected_paths: tuple[str, ...] = ()
    failed: int = 0
    """files that could not be downloaded in this run"""


NOT_DOWNLOADED = DownloadResult(downloaded=False, present=False)


class Downloader(typing.Protocol):
    def __call__(
        self,
        icloud: PyiCloudService,
        counter: Counter,
        photo: PhotoAsset,
        /,
        *,
        auto_delete_manifest: AutoDeleteManifest | None = None,
        sidecars: SidecarTracker | None = None,
        planned_download_sizes: dict[str, int] | None = None,
    ) -> DownloadResult: ...


def download_builder(
    logger: logging.Logger,
    folder_structure: str,
    directory: str,
    primary_sizes: Sequence[AssetVersionSize],
    force_size: bool,
    only_print_filenames: bool,
    set_exif_datetime: bool,
    skip_live_photos: bool,
    live_photo_size: LivePhotoVersionSize,
    dry_run: bool,
    file_match_policy: FileMatchPolicy,
    xmp_sidecar: bool,
    lp_filename_generator: Callable[[str], str],
    filename_builder: Callable[[PhotoAsset], str],
    raw_policy: RawTreatmentPolicy,
    icloud: PyiCloudService,
    counter: Counter,
    photo: PhotoAsset,
    *,
    inspect_only: bool = False,
    temp_suffix: str = ".part",
    xmp_sidecar_only: bool = False,
    live_photo_directory: str | None = None,
    screenshot_directory: str | None = None,
    video_directory: str | None = None,
    auto_delete_manifest: AutoDeleteManifest | None = None,
    auto_delete_requested: bool = False,
    sidecars: SidecarTracker | None = None,
    planned_download_sizes: dict[str, int] | None = None,
) -> DownloadResult:
    """Download files, or inspect their selected paths without writing or fetching media."""

    def exists_in_run(path: str) -> bool:
        return os.path.isfile(path) or (
            not inspect_only
            and planned_download_sizes is not None
            and path in planned_download_sizes
        )

    def size_in_run(path: str) -> int:
        if planned_download_sizes is not None and path in planned_download_sizes:
            return planned_download_sizes[path]
        return os.stat(path).st_size

    try:
        created_date = photo.created.astimezone(get_localzone())
    except (ValueError, OSError):
        logger.error("Could not convert photo created date to local timezone (%s)", photo.created)
        created_date = photo.created

    from foundation.core import compose
    from foundation.string_utils import eq, lower

    is_none_folder = compose(eq("none"), lower)

    if is_none_folder(folder_structure):
        date_path = ""
    else:
        try:
            date_path = folder_structure.format(created_date)
        except ValueError:  # pragma: no cover
            # This error only seems to happen in Python 2
            logger.error("Photo created date was not valid (%s)", photo.created)
            # e.g. ValueError: year=5 is before 1900
            # (https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/122)
            # Just use the Unix epoch
            created_date = datetime.datetime.fromtimestamp(0)
            date_path = folder_structure.format(created_date)

    try:
        versions, filename_overrides = disambiguate_filenames(
            photo.versions_with_raw_policy(raw_policy),
            primary_sizes,
            photo,
            lp_filename_generator,
            filename_builder(photo),
        )
    except KeyError as ex:
        if inspect_only:
            raise ValueError("Cannot determine existing mirror filenames") from ex
        print(f"KeyError: {ex} attribute was not found in the photo fields.")
        with open(file="icloudpd-photo-error.json", mode="w", encoding="utf8") as outfile:
            json.dump(
                {
                    "master_record": photo._master_record,
                    "asset_record": photo._asset_record,
                },
                outfile,
            )
        print("icloudpd has saved the photo record to: ./icloudpd-photo-error.json")
        print("Please create a Gist with the contents of this file: https://gist.github.com")
        print(
            "Then create an issue on GitHub: "
            "https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues"
        )
        print("Include a link to the Gist in your issue, so that we can see what went wrong.\n")
        return NOT_DOWNLOADED

    if photo.is_screenshot and screenshot_directory:
        base_target_dir = screenshot_directory
    elif photo.item_type == AssetItemType.MOVIE and video_directory:
        base_target_dir = video_directory
    else:
        base_target_dir = directory
    download_dir = os.path.normpath(os.path.join(base_target_dir, date_path))
    downloaded_any = False
    failed = 0
    created_paths: list[str] = []
    expected_paths: list[str] = []
    # nothing is written in --only-print-filenames mode
    present = not only_print_filenames and not inspect_only
    # --until-found counts photos, not files: with several sizes, a photo counts once when
    # all its files are already there
    found_existing = False
    found_missing = False

    for download_size in primary_sizes:
        if download_size not in versions and download_size != AssetVersionSize.ORIGINAL:
            if force_size:
                error_filename = filename_builder(photo)
                logger.error(
                    "%s size does not exist for %s. Skipping...",
                    download_size.value,
                    error_filename,
                )
                # a requested size is not kept locally
                present = False
                continue
            if AssetVersionSize.ORIGINAL in primary_sizes:
                continue  # that should avoid double download for original
            download_size = AssetVersionSize.ORIGINAL

        if download_size not in versions:
            # iCloud lists some assets without an original (e.g. damaged or never fully
            # uploaded); skip them instead of stopping the whole run with a KeyError
            logger.error(
                "%s size does not exist for %s. Skipping...",
                download_size.value,
                filename_builder(photo),
            )
            present = False
            continue

        version = versions[download_size]
        photo_filename = filename_builder(photo)
        # Windows reserved-name cleaning runs on the final version name,
        # after the size suffix: CON-medium.JPG is already valid there
        filename = clean_windows_filename(
            calculate_version_filename(
                photo_filename,
                version,
                download_size,
                lp_filename_generator,
                photo.item_type,
                filename_overrides.get(download_size),
            )
        )

        download_path = local_download_path(filename, download_dir)

        if inspect_only:
            expected_paths.append(download_path)
            if download_size == AssetVersionSize.ORIGINAL:
                expected_paths.append(add_suffix_to_filename("-original", download_path))
            if file_match_policy == FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX:
                expected_paths.append(add_size_suffix(download_path, version.size))

        original_download_path = None
        file_exists = exists_in_run(download_path)
        if not file_exists and download_size == AssetVersionSize.ORIGINAL:
            # Deprecation - We used to download files like IMG_1234-original.jpg,
            # so we need to check for these.
            # Now we match the behavior of iCloud for Windows: IMG_1234.jpg
            original_download_path = add_suffix_to_filename("-original", download_path)
            file_exists = exists_in_run(original_download_path)

        if file_exists:
            # With --xmp-sidecar-only nothing is downloaded, so a local copy of a different
            # size (an export, say) must keep the plain name and get the sidecar
            if (
                file_match_policy == FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX
                and not xmp_sidecar_only
            ):
                # for later: this crashes if download-size medium is specified
                file_size = size_in_run(original_download_path or download_path)
                photo_size = version.size
                if file_size != photo_size and not (
                    set_exif_datetime
                    and (
                        planned_download_sizes is None
                        or (original_download_path or download_path) not in planned_download_sizes
                    )
                    and exif_datetime.has_own_exif_date(
                        logger,
                        original_download_path or download_path,
                        created_date.strftime("%Y:%m:%d %H:%M:%S"),
                        file_size,
                        photo_size,
                    )
                ):
                    download_path = add_size_suffix(download_path, photo_size)
                    original_download_path = None
                    logger.debug("%s deduplicated", truncate_middle(download_path, 96))
                    file_exists = exists_in_run(download_path)
            if file_exists:
                found_existing = True
                logger.debug("%s already exists", truncate_middle(download_path, 96))

        expected_paths.append(
            original_download_path if file_exists and original_download_path else download_path
        )

        if not file_exists and not inspect_only:
            found_missing = True
            counter.reset()
            if xmp_sidecar_only:
                # only the sidecar is written; without the media file the asset is not kept locally
                present = False
            elif only_print_filenames:
                print(download_path)
            else:
                truncated_path = truncate_middle(download_path, 96)
                logger.debug("Downloading %s...", truncated_path)

                download_result = download.download_media(
                    logger,
                    dry_run,
                    icloud,
                    photo,
                    download_path,
                    version,
                    download_size,
                    filename_builder,
                    temp_suffix,
                )
                downloaded_any = downloaded_any or download_result
                present = present and download_result
                failed += not download_result

                if download_result:
                    if dry_run and planned_download_sizes is not None:
                        planned_download_sizes[download_path] = version.size
                    from foundation.core import compose
                    from foundation.string_utils import endswith, lower

                    is_jpeg = compose(endswith((".jpg", ".jpeg")), lower)

                    if (
                        not dry_run
                        and set_exif_datetime
                        and is_jpeg(filename)
                        and not exif_datetime.get_photo_exif(logger, download_path)
                    ):
                        # %Y:%m:%d looks wrong, but it's the correct format
                        date_str = created_date.strftime("%Y-%m-%d %H:%M:%S%z")
                        logger.debug("Setting EXIF timestamp for %s: %s", download_path, date_str)
                        exif_datetime.set_photo_exif(
                            logger,
                            download_path,
                            created_date.strftime("%Y:%m:%d %H:%M:%S"),
                        )
                    if not dry_run:
                        download.set_utime(download_path, created_date)
                    logger.info("Downloaded %s", truncated_path)
                    if not dry_run:
                        created_paths.append(download_path)
                        activity_log.record_download(download_path)

        if xmp_sidecar and not only_print_filenames:
            expected_paths.append(download_path + ".xmp")
            if not inspect_only:
                if xmp_sidecar_only and not dry_run:
                    os.makedirs(download_dir, exist_ok=True)
                sidecar_path = download_path + ".xmp"
                sidecar_existed = os.path.lexists(sidecar_path)
                # With no manifest auto-delete may only replace a file written in this run.
                keep_existing = (
                    auto_delete_requested and auto_delete_manifest is None and sidecar_existed
                )
                content: dict[str, Any] | bytes
                if sidecars is not None:
                    update = sidecars.add(
                        download_path,
                        photo.id,
                        photo._asset_record,
                        download_size,
                        keep_existing=keep_existing,
                    )
                    if update is None:
                        continue
                    owner, content = update
                elif keep_existing:
                    continue
                else:
                    owner, content = photo.id, photo._asset_record
                write_sidecar = partial(
                    generate_xmp_file, logger, download_path, content, dry_run, download_size
                )
                try:
                    if auto_delete_manifest is not None and not dry_run:
                        written = auto_delete_manifest.rewrite_sidecar(
                            owner, sidecar_path, write_sidecar
                        )
                        if not written:
                            logger.info("Keeping existing XMP sidecar %s", sidecar_path)
                    else:
                        written = write_sidecar() is not None
                except (OSError, ValueError) as error:
                    if sidecars is not None:
                        sidecars.write_failed(download_path)
                        if isinstance(error, InvalidXMPError):
                            # Keep the item in iCloud without aborting unrelated local cleanup.
                            sidecars.preserve(download_path)
                    logger.warning("Could not write XMP sidecar %s: %s", sidecar_path, error)
                else:
                    if not dry_run and not sidecar_existed and os.path.isfile(sidecar_path):
                        created_paths.append(sidecar_path)
                    elif not dry_run and not written and sidecars is not None:
                        sidecars.preserve(download_path)

    # Also download the live photo if present
    if not skip_live_photos and not xmp_sidecar_only:
        lp_size = live_photo_size
        photo_versions_with_policy = photo.versions_with_raw_policy(raw_policy)
        if lp_size in photo_versions_with_policy:
            version = photo_versions_with_policy[lp_size]
            lp_photo_filename = filename_builder(photo)
            lp_filename = calculate_version_filename(
                lp_photo_filename,
                version,
                lp_size,
                lp_filename_generator,
                photo.item_type,
            )
            if live_photo_size != LivePhotoVersionSize.ORIGINAL and not (
                live_photo_size == LivePhotoVersionSize.ADJUSTED
                and version == photo_versions_with_policy.get(LivePhotoVersionSize.ORIGINAL)
            ):
                # Add size to filename if not original
                lp_filename = add_suffix_to_filename(
                    size_to_suffix(live_photo_size),
                    lp_filename,
                )
            else:
                pass
            # As above, only a live-photo stem that is itself reserved
            # changes; CON_HEVC.MOV is already valid on Windows
            lp_filename = clean_windows_filename(lp_filename)
            # --live-photo-directory keeps the videos apart, with the same folder structure (#94)
            lp_download_dir = (
                os.path.normpath(os.path.join(live_photo_directory, date_path))
                if live_photo_directory
                else download_dir
            )
            lp_download_path = os.path.join(lp_download_dir, lp_filename)

            if inspect_only:
                expected_paths.append(lp_download_path)
                if file_match_policy == FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX:
                    expected_paths.append(add_size_suffix(lp_download_path, version.size))

            lp_file_exists = exists_in_run(lp_download_path)

            if only_print_filenames:
                if (
                    lp_file_exists
                    and file_match_policy == FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX
                ):
                    lp_file_size = size_in_run(lp_download_path)
                    lp_photo_size = version.size
                    if lp_file_size != lp_photo_size:
                        lp_download_path = add_size_suffix(lp_download_path, lp_photo_size)
                        logger.debug("%s deduplicated", truncate_middle(lp_download_path, 96))
                        lp_file_exists = exists_in_run(lp_download_path)
                if lp_file_exists:
                    found_existing = True
                else:
                    found_missing = True
                    counter.reset()
                    print(lp_download_path)
            else:
                if lp_file_exists:
                    if file_match_policy == FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX:
                        lp_file_size = size_in_run(lp_download_path)
                        lp_photo_size = version.size
                        if lp_file_size != lp_photo_size:
                            lp_download_path = add_size_suffix(lp_download_path, lp_photo_size)
                            logger.debug("%s deduplicated", truncate_middle(lp_download_path, 96))
                            lp_file_exists = exists_in_run(lp_download_path)
                    if lp_file_exists:
                        found_existing = True
                        logger.debug("%s already exists", truncate_middle(lp_download_path, 96))
                if not lp_file_exists and not inspect_only:
                    found_missing = True
                    counter.reset()
                    truncated_path = truncate_middle(lp_download_path, 96)
                    logger.debug("Downloading %s...", truncated_path)
                    download_result = download.download_media(
                        logger,
                        dry_run,
                        icloud,
                        photo,
                        lp_download_path,
                        version,
                        lp_size,
                        filename_builder,
                        temp_suffix,
                    )
                    downloaded_any = downloaded_any or download_result
                    present = present and download_result
                    failed += not download_result
                    if download_result:
                        if dry_run and planned_download_sizes is not None:
                            planned_download_sizes[lp_download_path] = version.size
                        logger.info("Downloaded %s", truncated_path)
                        if not dry_run:
                            created_paths.append(lp_download_path)
                            activity_log.record_download(lp_download_path)
                expected_paths.append(lp_download_path)
        elif any(isinstance(size, LivePhotoVersionSize) for size in photo_versions_with_policy):
            # a live photo without the requested video size: the video is not kept locally
            present = False

    if found_existing and not found_missing:
        counter.increment()

    return DownloadResult(
        downloaded=downloaded_any and present,
        present=present,
        created_paths=tuple(created_paths),
        expected_paths=tuple(dict.fromkeys(expected_paths)),
        failed=failed,
    )


def delete_photo(
    logger: logging.Logger,
    library_object: PhotoLibrary,
    photo: PhotoAsset,
    filename_builder: Callable[[PhotoAsset], str],
) -> bool:
    """Delete a photo from the iCloud account. Returns False if iCloud asked to try again later."""
    clean_filename_local = filename_builder(photo)
    logger.debug("Deleting %s in iCloud...", clean_filename_local)
    url = (
        f"{library_object.service_endpoint}/records/modify?"
        f"{urllib.parse.urlencode(library_object.params)}"
    )
    post_data = json.dumps(
        {
            "atomic": True,
            "desiredKeys": ["isDeleted"],
            "operations": [
                {
                    "operationType": "update",
                    "record": {
                        "fields": {"isDeleted": {"value": 1}},
                        "recordChangeTag": photo._asset_record["recordChangeTag"],
                        "recordName": photo._asset_record["recordName"],
                        "recordType": "CPLAsset",
                    },
                }
            ],
            "zoneID": library_object.zone_id,
        }
    )
    try:
        library_object.session.post(
            url, data=post_data, headers={"Content-type": "application/json"}
        )
    except PyiCloudAPIResponseException as error:
        # e.g. "Sync zone CAS Op-Lock failed" when another change to the library happened at
        # the same time (#1283); the photo stays in iCloud and the run goes on
        if error.code != "TRY_AGAIN_LATER":
            raise
        logger.error("Could not delete %s in iCloud: %s", clean_filename_local, error)
        return False
    logger.info("Deleted %s in iCloud", clean_filename_local)
    return True


def delete_photo_dry_run(
    logger: logging.Logger,
    library_object: PhotoLibrary,
    photo: PhotoAsset,
    filename_builder: Callable[[PhotoAsset], str],
) -> bool:
    """Dry run for deleting a photo from the iCloud"""
    filename = filename_builder(photo)
    logger.info(
        "[DRY RUN] Would delete %s in iCloud library %s",
        filename,
        library_object.zone_id["zoneName"],
    )
    return True


DELETE_LIST_DATE_TOLERANCE_SECONDS = 120
# --set-exif-datetime makes a file about a hundred bytes larger; with --dry-run, a line that is larger than an
# asset with its name and date by up to this much is reported as a near match (never deleted)
DELETE_LIST_NEAR_MATCH_BYTES = 1024


class PathEntry(NamedTuple):
    """A `path:` line of a `--delete-list` file: a local file looked up in the auto-delete record."""

    path: str
    line: int


DELETE_LIST_PATH_PREFIX = "path:"


class DeleteEntry(NamedTuple):
    """One line of a `--delete-list` file."""

    name: str
    size: int
    timestamp: float | None
    line: int

    @property
    def key(self) -> str:
        return self.name.upper()


MIN_UNIX_TIMESTAMP = 1_000_000_000  # 2001-09-09; anything smaller is not a plausible photo date
MAX_UNIX_TIMESTAMP = 4_102_444_800  # 2100-01-01; anything larger is not either, and may overflow


def parse_delete_list_date(raw_date: str) -> float:
    """A unix timestamp (seconds) or an ISO 8601 date and time with a UTC offset or `Z`."""
    try:
        timestamp = float(raw_date)
    except ValueError:
        pass
    else:
        if (
            not math.isfinite(timestamp)
            or not MIN_UNIX_TIMESTAMP <= timestamp <= MAX_UNIX_TIMESTAMP
        ):
            raise ValueError(
                f"DATE {raw_date!r} is not a unix timestamp in seconds between 2001 and 2100 "
                "(a date such as 20240101 must be written as 2024-01-01T00:00:00Z)"
            )
        return timestamp
    try:
        parsed = datetime.datetime.fromisoformat(raw_date)
    except ValueError:
        raise ValueError(f"invalid DATE {raw_date!r}") from None
    if parsed.tzinfo is None:
        raise ValueError(
            f"DATE {raw_date!r} has no UTC offset; write it like 2024-01-31T14:05:09+01:00 or ...Z"
        )
    try:
        timestamp = parsed.timestamp()
    except (OverflowError, OSError, ValueError):
        raise ValueError(f"DATE {raw_date!r} is out of range") from None
    if not MIN_UNIX_TIMESTAMP <= timestamp <= MAX_UNIX_TIMESTAMP:
        raise ValueError(f"DATE {raw_date!r} is not between 2001 and 2100")
    return timestamp


def read_delete_list(path: str, allow_undated: bool = False) -> List[DeleteEntry | PathEntry]:
    """Parse `FILENAME<TAB>SIZE<TAB>DATE` lines.

    DATE is a unix timestamp or an ISO 8601 date and time with a UTC offset. An asset only matches if its own
    date is within DELETE_LIST_DATE_TOLERANCE_SECONDS of it, and the asset is found without reading the whole
    library. A line without DATE is an error unless `allow_undated` is set: it would match by name and size
    alone, which can be a different photo once the intended one is gone, and needs the whole library read.
    Every line is kept: two lines with the same name and size may be two different photos.
    A line `path:FILE` names a local file instead, looked up in the auto-delete record (#1556).
    """
    entries: List[DeleteEntry | PathEntry] = []
    with open(path, encoding="utf-8-sig") as f:
        for number, line in enumerate(f, start=1):
            line = line.rstrip("\r\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if line.startswith(DELETE_LIST_PATH_PREFIX):
                local = line[len(DELETE_LIST_PATH_PREFIX) :].strip()
                if not local:
                    raise ValueError(
                        f"{path}:{number}: expected a file after {DELETE_LIST_PATH_PREFIX!r}"
                    )
                entries.append(PathEntry(local, number))
                continue
            parts = line.split("\t")
            if len(parts) not in (2, 3) or not parts[0].strip() or not parts[1].strip().isdigit():
                raise ValueError(
                    f"{path}:{number}: expected FILENAME<TAB>SIZE<TAB>DATE, got {line!r}"
                )
            timestamp: float | None = None
            if len(parts) == 3 and parts[2].strip():
                try:
                    timestamp = parse_delete_list_date(parts[2].strip())
                except ValueError as error:
                    raise ValueError(f"{path}:{number}: {error}") from None
            elif not allow_undated:
                raise ValueError(
                    f"{path}:{number}: no DATE (a line without it can match another photo with the same "
                    "name and size; add the date or use --delete-list-allow-undated)"
                )
            entries.append(DeleteEntry(parts[0].strip(), int(parts[1]), timestamp, number))
    return entries


def _with_windows_variants(names: Iterable[str]) -> set[str]:
    # On Windows the name on disk has reserved-name cleaning applied, but a
    # --delete-list line may carry the raw iCloud name (CON.HEIC), so match
    # both; off Windows the cleaned names equal the raw ones
    return {variant.upper() for name in names for variant in (name, clean_windows_filename(name))}


def _plain_names(asset: PhotoAsset) -> set[str]:
    """The names without a size suffix: plain, or with the id suffix of `--file-match-policy name-id7`
    (files downloaded that way carry the iCloud ID in their name, and so do the photos imported from them)."""
    plain = asset.filename
    return _with_windows_variants(
        [plain, apply_file_match_policy(FileMatchPolicy.NAME_ID7, asset.id)(plain)]
    )


def _suffixed_names(filename: str, size: int) -> set[str]:
    """The name `name-size-dedup-with-suffix` gives a second photo with the same name; the download
    cleans the name before adding the size (Windows)."""
    return _with_windows_variants(
        [add_size_suffix(filename, size), add_size_suffix(clean_windows_filename(filename), size)]
    )


def _asset_names(asset: PhotoAsset, line_size: int | None = None) -> set[str]:
    """The names an asset can have on disk: its plain names, or with its own size as suffix.

    An asset without a size (no resOriginalRes) may be the one a suffixed line means, so it also gets
    `line_size` as suffix: that makes the line ambiguous instead of deleting another asset."""
    size = _asset_size(asset)
    suffix = line_size if size is None else size
    names = _plain_names(asset)
    return names if suffix is None else names | _suffixed_names(asset.filename, suffix)


def _asset_size(asset: PhotoAsset) -> int | None:
    """Original asset size, or None when iCloud omitted resOriginalRes (damaged/incomplete asset)."""
    try:
        return asset.size
    except KeyError:
        return None


def _entry_date_matches(entry: DeleteEntry, asset: PhotoAsset) -> bool:
    if entry.timestamp is None:
        return True
    return abs(asset.asset_date.timestamp() - entry.timestamp) <= DELETE_LIST_DATE_TOLERANCE_SECONDS


def _entry_matches(entry: DeleteEntry, asset: PhotoAsset) -> bool:
    """Name and size must be equal, and so must the date (within the tolerance) when the line has one."""
    size = _asset_size(asset)
    if size is None or size != entry.size or entry.key not in _asset_names(asset):
        return False
    return _entry_date_matches(entry, asset)


def _log_near_matches(
    logger: logging.Logger, entry: DeleteEntry, assets: Iterable[PhotoAsset]
) -> None:
    """A hint only: a JPEG with the line's name and date that is slightly smaller than the line, as the
    original is when --set-exif-datetime changed the downloaded file. It may also be a different photo,
    so the hint never calls it a match. Matching is not relaxed for deletion.

    Only for lines with a date (without one, any photo with that name would fit) and for JPEGs, the only
    files --set-exif-datetime changes; when several assets fit it says so instead of suggesting one size."""
    if entry.timestamp is None:
        return
    similar = [
        asset
        for asset in assets
        if os.path.splitext(asset.filename)[1].lower() in (".jpg", ".jpeg")
        and (size := _asset_size(asset)) is not None
        and 0 < entry.size - size <= DELETE_LIST_NEAR_MATCH_BYTES
        and entry.key in _asset_names(asset)
        and _entry_date_matches(entry, asset)
    ]
    if len(similar) == 1:
        size = _asset_size(similar[0])
        assert size is not None
        logger.warning(
            "Similar photo for line %d, not deleted: %s with this date is %d bytes in iCloud, %d fewer "
            "than the line. It may be this photo before --set-exif-datetime changed the file, or a "
            "different photo: changing SIZE in the line to %d deletes that photo, so open it in iCloud "
            "and compare it with your file first",
            entry.line,
            similar[0].filename,
            size,
            entry.size - size,
            size,
        )
    elif similar:
        logger.warning(
            "Similar photos for line %d, not deleted: %d photos in iCloud with this name and date are "
            "slightly smaller than the line (%s bytes); it can't tell which one, if any, is meant",
            entry.line,
            len(similar),
            ", ".join(str(_asset_size(asset)) for asset in similar),
        )


def _rank_date(
    album: PhotoAlbum, rank: int, cache: Dict[int, float | None] | None = None
) -> float | None:
    """Asset date (unix seconds) of the asset at the given position, None past the end.
    Every lookup is a network request, so results can be remembered in `cache`."""
    if cache is not None and rank in cache:
        return cache[rank]
    page = copy.copy(album)
    page.offset = rank
    page.page_size = 1
    asset = next(page.photos, None)
    date = None if asset is None else asset.asset_date.timestamp()
    if cache is not None:
        cache[rank] = date
    return date


def _listing_ended_early(
    logger: logging.Logger, album: PhotoAlbum, size: int, first_listed: str | None
) -> bool:
    """Whether a listing that stopped short of the count iCloud gave really ended early.

    The listing stops at the first page without assets. iCloud's count can include assets
    that the listing never returns (#1523), so a short listing only ended early when iCloud
    still returns an asset at the position where it stopped, or at the last position the
    count expects (#1390). `size` is the count minus the assets deleted during the listing.

    On some accounts iCloud returns the first asset again (`first_listed` is its record name)
    for every position between the real end and such a count (#1562). So the first asset at
    the last position is no sign of more, but only if it already comes back right after the
    stop, as measured there: after an early end, an empty position or an asset that wasn't
    listed is expected instead.
    Anything that fails counts as ended early."""

    def ask(rank: int) -> str | None:
        """Record name of the asset iCloud returns at this position, None when there is none"""
        page = copy.copy(album)
        page.offset = rank
        page.page_size = 1
        try:
            asset = next(page.photos, None)
        except Exception as error:
            logger.debug("Asking iCloud again at position %d failed: %r", rank, error)
            raise
        if asset is None:
            logger.debug("Asking iCloud again at position %d returned no asset", rank)
            return None
        name = str(asset._asset_record.get("recordName"))
        logger.debug(
            "Asking iCloud again at position %d returned %s",
            rank,
            "the first asset again" if name == first_listed else "an asset",
        )
        return name

    stopped, last = album.offset, size - 1
    try:
        if ask(stopped) is not None:
            return True
        at_last = ask(last)
        if at_last is None:
            return False
        if at_last != first_listed or last == stopped:
            # with one item too many counted both questions are about the same position, and
            # it was empty just now: answers that change are no proof of the end
            return True
        return stopped + 1 < last and ask(stopped + 1) != first_listed
    except Exception:
        return True


def _first_rank_at_or_before(
    album: PhotoAlbum,
    total: int,
    timestamp: float,
    cache: Dict[int, float | None] | None = None,
    low: int = 0,
) -> int:
    """Binary search. The library is ordered newest first; returns the first position whose
    asset date is <= timestamp. Positions below `low` are known to be newer."""
    high = total
    while low < high:
        middle = (low + high) // 2
        date = _rank_date(album, middle, cache)
        if date is None or date <= timestamp:
            high = middle
        else:
            low = middle + 1
    return low


def _assets_around(
    album: PhotoAlbum,
    total: int,
    timestamp: float,
    cache: Dict[int, float | None] | None = None,
    low: int = 0,
) -> Iterable[PhotoAsset]:
    """Assets whose date is within the tolerance of timestamp, found without scanning everything."""
    tolerance = DELETE_LIST_DATE_TOLERANCE_SECONDS
    start = max(0, _first_rank_at_or_before(album, total, timestamp + tolerance, cache, low) - 5)
    page = copy.copy(album)
    page.offset = start
    for asset in page.photos:
        if asset.asset_date.timestamp() < timestamp - tolerance:
            break
        yield asset


def _master_creation_date(
    library_object: PhotoLibrary, master_id: str
) -> tuple[bool, float | None]:
    """Whether iCloud still has this master record, and its original creation date (unix seconds).
    One request by record name, without reading the library."""
    url = f"{library_object.service_endpoint}/records/lookup?{urllib.parse.urlencode(library_object.params)}"
    response = library_object.session.post(
        url,
        data=json.dumps({"records": [{"recordName": master_id}], "zoneID": library_object.zone_id}),
        headers={"Content-type": "text/plain"},
    )
    records = response.json().get("records", [])
    if not records or "fields" not in records[0]:
        return False, None
    created = records[0]["fields"].get("originalCreationDate", {}).get("value")
    return True, created / 1000 if isinstance(created, (int, float)) else None


def _resolve_paths(
    entries: List[PathEntry], directory: str | None, scope: str | None
) -> tuple[Dict[int, str], Dict[int, str]]:
    """For each `path:` line, the master record name the auto-delete record has for that file, or why
    there is none. Never guesses by name, size or date: a file the record can't vouch for is skipped."""
    if not directory or scope is None:
        return {}, {
            entry.line: "no --directory to find the auto-delete record in" for entry in entries
        }
    try:
        manifest = AutoDeleteManifest.load(Path(directory), scope)
    except ValueError as error:
        return {}, {entry.line: str(error) for entry in entries}
    if not manifest.files:
        reason = f"no auto-delete record in {directory} (--auto-delete runs write it)"
        return {}, {entry.line: reason for entry in entries}
    masters: Dict[int, str] = {}
    reasons: Dict[int, str] = {}
    for entry in entries:
        local = Path(directory, entry.path)  # an absolute path stays absolute
        recorded = manifest.recorded(str(local))
        if recorded is None:
            reasons[entry.line] = (
                "not in the auto-delete record (downloaded without --auto-delete, or moved or renamed since)"
            )
        elif not local.is_file():
            reasons[entry.line] = "the file is missing"
        elif file_record(local) != recorded[1]:
            reasons[entry.line] = "the file changed since the auto-delete record noted it"
        else:
            masters[entry.line] = recorded[0]
    return masters, reasons


def delete_from_list(
    logger: logging.Logger,
    library_object: PhotoLibrary,
    list_path: str,
    max_entries: int,
    dry_run: bool,
    filename_builder: Callable[[PhotoAsset], str],
    allow_undated: bool = False,
    directory: str | None = None,
    scope: str | None = None,
) -> int:
    """Delete from iCloud the assets listed in a file (matched by original filename, size and date, or
    for a `path:` line by the asset ID the auto-delete record in `directory` has for that file).

    Returns 0 only when every line was dealt with; entries that are not found, ambiguous or refused by iCloud
    give 1. The last log line is a summary with the counts."""
    listed = read_delete_list(list_path, allow_undated)
    if len(listed) == 0:
        logger.info("Delete list %s is empty", list_path)
        return 0
    if len(listed) > max_entries:
        logger.error(
            "Delete list has %d entries, more than --delete-list-max %d. Refusing to run",
            len(listed),
            max_entries,
        )
        return 1
    entries = [entry for entry in listed if isinstance(entry, DeleteEntry)]
    path_entries = [entry for entry in listed if isinstance(entry, PathEntry)]
    path_masters, path_reasons = (
        _resolve_paths(path_entries, directory, scope) if path_entries else ({}, {})
    )
    wanted_masters = set(path_masters.values())
    by_master: Dict[
        str, Dict[str, PhotoAsset]
    ] = {}  # assets of a path line's master, by recordName

    album = library_object.all
    wanted = {(entry.key, entry.size) for entry in entries}
    seen: Dict[str, PhotoAsset] = {}  # matching assets by unique CPLAsset recordName
    unsized: Dict[
        str, PhotoAsset
    ] = {}  # damaged assets missing resOriginalRes whose name matches a line
    listed_names = {entry.key for entry in entries}
    named: Dict[
        str, PhotoAsset
    ] = {}  # with --dry-run, assets whose name matches a line (near-match hint)

    def consider(asset: PhotoAsset) -> None:
        if asset.id in wanted_masters:
            by_master.setdefault(asset.id, {})[asset._asset_record["recordName"]] = asset
        names = _asset_names(asset)
        size = _asset_size(asset)
        if dry_run and size is not None and any(name in listed_names for name in names):
            named[asset._asset_record["recordName"]] = asset
        if size is None:
            plain = _plain_names(asset)
            if any(
                key in plain or key in _suffixed_names(asset.filename, line_size)
                for key, line_size in wanted
            ):
                record_id = asset._asset_record["recordName"]
                if record_id not in unsized:
                    logger.warning(
                        "Asset %s (%s) is missing original size metadata (resOriginalRes); "
                        "treating it as a possible match",
                        asset.filename,
                        record_id,
                    )
                    unsized[record_id] = asset
            return
        if any((name, size) in wanted for name in names):
            seen[asset._asset_record["recordName"]] = asset

    dated = [entry for entry in entries if entry.timestamp is not None]
    missing: List[DeleteEntry] = []  # dated entries the search by date did not find
    suffixed: List[DeleteEntry] = []  # dated entries found only through a size suffix
    if dated:
        # Deleted photos are usually among the newest, so one request for the first page (the newest
        # ~100 assets) answers most lists. Only entries older than that page need the binary search.
        head_page = copy.copy(album)
        head_page.offset = 0
        head_page.page_size = 100
        head = list(itertools.islice(head_page.photos, 100))
        for asset in head:
            consider(asset)
        oldest_in_head = head[-1].asset_date.timestamp() if head else None

        tolerance = DELETE_LIST_DATE_TOLERANCE_SECONDS
        rank_dates: Dict[int, float | None] = {}
        total: int | None = None
        for dated_entry in dated:
            assert dated_entry.timestamp is not None
            if oldest_in_head is not None and dated_entry.timestamp - tolerance >= oldest_in_head:
                continue  # everything near this date is in the first page already
            if total is None:
                total = len(album)
            for asset in _assets_around(
                album, total, dated_entry.timestamp, rank_dates, low=len(head)
            ):
                consider(asset)
        missing = [
            entry
            for entry in dated
            if not any(_entry_matches(entry, asset) for asset in seen.values())
        ]
        # A line that matches only through the size suffix may mean another asset really named like
        # that, listed out of date order; only the whole library shows whether the line is ambiguous
        suffixed = [
            entry
            for entry in dated
            if any(
                _entry_matches(entry, asset) and entry.key not in _plain_names(asset)
                for asset in seen.values()
            )
        ]

    path_missing: List[PathEntry] = []  # path lines whose asset the search by date did not find
    if path_masters:
        path_total = len(album)
        path_ranks: Dict[int, float | None] = {}
        for path_entry in path_entries:
            master = path_masters.get(path_entry.line)
            if master is None:
                continue
            exists, created = _master_creation_date(library_object, master)
            if not exists:
                path_reasons[path_entry.line] = "no longer in iCloud"
                del path_masters[path_entry.line]
                continue
            if created is not None:
                for asset in _assets_around(album, path_total, created, path_ranks):
                    consider(asset)
            if master not in by_master:
                path_missing.append(path_entry)

    read_everything = False
    if len(dated) < len(entries):
        logger.info("Some entries have no date, scanning the whole iCloud library...")
        read_everything = True
    elif missing:
        # The search by date assumes that iCloud lists the library newest first by capture date, and nothing
        # guarantees that (a photo imported later with an old capture date may sit elsewhere). So an entry
        # that is not found is looked for in the whole library before it is reported as missing.
        logger.warning(
            "%d of %d entries not found near their date (first: line %d, %s %d), "
            "reading the whole iCloud library; it is not necessarily ordered by capture date",
            len(missing),
            len(dated),
            missing[0].line,
            missing[0].name,
            missing[0].size,
        )
        read_everything = True
    elif suffixed:
        logger.info(
            "%d entries match only through a size suffix (first: line %d, %s), reading the whole "
            "iCloud library to rule out another asset with that name",
            len(suffixed),
            suffixed[0].line,
            suffixed[0].name,
        )
        read_everything = True
    elif path_missing:
        logger.warning(
            "%d path entries not found near their date (first: line %d, %s), reading the whole iCloud library",
            len(path_missing),
            path_missing[0].line,
            path_missing[0].path,
        )
        read_everything = True
    if read_everything:
        for scanned, asset in enumerate(album, start=1):
            consider(asset)
            if scanned % 2000 == 0:
                logger.info("Scanned %d assets...", scanned)

    deleted = not_found = failed = ambiguous = 0
    requested: Dict[str, int] = {}  # asset id -> the line that asked for it
    for entry in listed:
        if isinstance(entry, PathEntry):
            described = DELETE_LIST_PATH_PREFIX + entry.path
            reason = path_reasons.get(entry.line)
            if reason is not None:
                logger.warning("Not found (line %d): %s: %s", entry.line, described, reason)
                not_found += 1
                continue
            found = list(by_master.get(path_masters[entry.line], {}).values())
            possible_damaged: List[PhotoAsset] = []
        else:
            found = [asset for asset in seen.values() if _entry_matches(entry, asset)]
            possible_damaged = [
                asset
                for asset in unsized.values()
                if entry.key in _asset_names(asset, entry.size)
                and (_entry_date_matches(entry, asset) or not asset.has_asset_date)
            ]
            described = f"{entry.name} {entry.size}" + (
                " taken "
                + datetime.datetime.fromtimestamp(entry.timestamp, datetime.UTC).isoformat(
                    timespec="seconds"
                )
                if entry.timestamp is not None
                else ""
            )
        if len(found) == 1 and not possible_damaged:
            asset = found[0]
            record_id = asset._asset_record["recordName"]
            if record_id in requested:
                logger.warning(
                    "Line %d is the same photo as line %d, nothing more to do: %s",
                    entry.line,
                    requested[record_id],
                    described,
                )
                continue
            requested[record_id] = entry.line
            if dry_run:
                delete_photo_dry_run(logger, library_object, asset, filename_builder)
                deleted += 1
            else:
                try:
                    done = delete_photo(logger, library_object, asset, filename_builder)
                except (PyiCloudException, RequestException) as error:
                    # one failing entry must not end the run without the summary and the exit code
                    logger.error("Could not delete %s (line %d): %s", described, entry.line, error)
                    done = False
                if done:
                    deleted += 1
                else:
                    failed += 1
        elif len(found) == 0 and not possible_damaged:
            logger.warning("Not found in iCloud (line %d): %s", entry.line, described)
            not_found += 1
            if dry_run and isinstance(entry, DeleteEntry):
                _log_near_matches(logger, entry, named.values())
        else:
            if possible_damaged:
                logger.warning(
                    "Ambiguous, %d asset(s) in iCloud match (%d missing original size metadata) "
                    "(line %d): %s. Skipping",
                    len(found) + len(possible_damaged),
                    len(possible_damaged),
                    entry.line,
                    described,
                )
            else:
                logger.warning(
                    "Ambiguous, %d assets in iCloud match (line %d): %s. Skipping",
                    len(found),
                    entry.line,
                    described,
                )
            ambiguous += 1
    logger.info(
        "Delete list summary: %s=%d not_found=%d failed=%d ambiguous=%d",
        "would_delete" if dry_run else "deleted",
        deleted,
        not_found,
        failed,
        ambiguous,
    )
    return 0 if not_found == failed == ambiguous == 0 else 1


def dump_responses(dumper: Callable[[Any], None], responses: List[Mapping[str, Any]]) -> None:
    # dump captured responses
    for entry in responses:
        # compose(logger.debug, compose(json.dumps, response_to_har))(response)
        dumper(json.dumps(entry, indent=2))


def asset_type_skip_message(
    desired_item_type: AssetItemType,
    filename_builder: Callable[[PhotoAsset], str],
    photo: PhotoAsset,
) -> str:
    photo_video_phrase = "photos" if desired_item_type == AssetItemType.IMAGE else "videos"
    filename = filename_builder(photo)
    return f"Skipping {filename}, only downloading {photo_video_phrase}. (Item type was: {photo.item_type})"


def core_single_run(
    logger: logging.Logger,
    status_exchange: StatusExchange,
    global_config: GlobalConfig,
    user_config: UserConfig,
    password_providers_dict: Dict[
        PasswordProvider, Tuple[Callable[[str], str | None], Callable[[str, str], None]]
    ],
    passer: Callable[[PhotoAsset], bool],
    downloader: Downloader,
    notificator: Callable[..., None],
    lp_filename_generator: Callable[[str], str],
) -> int:
    """Download all iCloud photos to a local directory for a single execution (no watch loop)"""

    skip_bar = not os.environ.get("FORCE_TQDM") and (
        global_config.only_print_filenames
        or global_config.no_progress_bar
        or not sys.stdout.isatty()
    )
    listing_incomplete = False
    # Keep deletion protections across immediate retries. Each cleanup attempt
    # starts a fresh scan with its own manifest or snapshot.
    deleting_from_icloud = (
        user_config.delete_after_download or user_config.keep_icloud_recent_days is not None
    )
    deleted_records: set[str] = set()
    sidecars: SidecarTracker | None = None
    planned_download_sizes: dict[str, int] = {}

    # stored passwords that Apple refused in this run
    refused_passwords: set[str] = set()
    # the last password given to Apple, and where it came from
    given: tuple[PasswordProvider, str] | None = None

    def read_password(
        provider: PasswordProvider, read: Callable[[str], str | None], username: str
    ) -> str | None:
        nonlocal given
        password = read(username)
        if password and provider in STORED_PASSWORDS and password in refused_passwords:
            return None  # ask the next provider
        if password:
            given = (provider, password)
        return password

    # A failed sign-in is only repeated with new input: something was entered in the web UI or
    # the console, or the refused password is left out. Anything else ends the run, because
    # repeating it right away floods Apple, which can lock the account. `attended`: that input
    # was just given, so nobody has to be called; after the sign-in it can be hours old
    error_to_show: str | None = None
    attended = False
    while True:  # retry loop (not watch - only for immediate retries)
        status_exchange.restart_sign_in(
            error_for_webui(status_exchange, error_to_show) if error_to_show else None, attended
        )
        signed_in = False
        auto_delete_manifest: AutoDeleteManifest | None = None
        prune_snapshot: PruneSnapshot | None = None
        captured_responses: List[Mapping[str, Any]] = []

        def append_response(captured: List[Mapping[str, Any]], response: Mapping[str, Any]) -> None:
            captured.append(response)

        try:
            icloud = authenticator(
                logger,
                global_config.domain,
                {
                    provider.value: (partial(read_password, provider, read), save)
                    for provider, (read, save) in password_providers_dict.items()
                },
                global_config.mfa_provider,
                status_exchange,
                user_config.username,
                notificator,
                partial(append_response, captured_responses),
                user_config.cookie_directory,
                os.environ.get("CLIENT_ID"),
                user_config.adp_web_access,
                user_config.ignore_indexing_state,
                global_config.mfa_auto_push,
                global_config.login_confirmation,
            )
            signed_in = True
            refused_passwords.clear()  # for a session that expires later in this run
            error_to_show, attended = None, False
            status_exchange.restart_sign_in()

            # dump captured responses for debugging
            # dump_responses(logger.debug, captured_responses)

            # turn off response capture
            icloud.response_observer = None

            if user_config.auth_only:
                logger.info("Authentication completed successfully")
                return 0

            else:
                photos_service = icloud.photos

                if user_config.list_libraries:
                    library_names = (
                        photos_service.private_libraries.keys()
                        | photos_service.shared_libraries.keys()
                    )
                    print(*library_names, sep="\n")
                    return 0

                # Access to the selected library. Defaults to the primary photos object.
                if user_config.library:
                    if user_config.library in photos_service.private_libraries:
                        library_object: PhotoLibrary = photos_service.private_libraries[
                            user_config.library
                        ]
                    elif user_config.library == "PrimarySync":
                        # the default: on accounts whose library moved to another zone, such as
                        # PrimarySync1 (#1361), the primary library is that zone
                        library_object = photos_service
                    elif user_config.library in photos_service.shared_libraries:
                        library_object = photos_service.shared_libraries[user_config.library]
                    else:
                        logger.error("Unknown library: %s", user_config.library)
                        return 1
                else:
                    library_object = photos_service

                library_object.ensure_indexing_checked()

                if user_config.delete_list is not None:
                    return delete_from_list(
                        logger,
                        library_object,
                        str(user_config.delete_list),
                        user_config.delete_list_max,
                        user_config.dry_run,
                        create_filename_builder(
                            user_config.file_match_policy,
                            build_filename_cleaner(user_config.keep_unicode_in_filenames),
                        ),
                        user_config.delete_list_allow_undated,
                        user_config.directory,
                        download_scope(global_config, user_config, library_object),
                    )

                if user_config.list_albums:
                    print("Albums:")
                    album_titles = [str(a) for a in library_object.albums.values()]
                    print(*album_titles, sep="\n")
                    return 0
                else:
                    if not user_config.directory:
                        # should be checked upstream
                        raise NotImplementedError()
                    else:
                        pass

                    directory = os.path.normpath(user_config.directory)
                    auto_delete_manifest = load_auto_delete_manifest(
                        logger, global_config, user_config, library_object
                    )
                    auto_delete_complete = True
                    auto_delete_seen: dict[str, str] = {}

                    if user_config.prune_orphans:
                        if library_object.library_type != "shared":
                            logger.warning(
                                "Skipping orphan pruning: only supported for shared libraries"
                            )
                        elif (
                            user_config.ignore_indexing_state
                            and library_object.indexing_state_ignored
                            and not library_object.indexing_check_failed_on_missing_index
                        ):
                            logger.warning(
                                "Skipping orphan pruning: iCloud is still indexing the library"
                            )
                        else:
                            try:
                                scope = download_scope(global_config, user_config, library_object)
                                prune_snapshot = PruneSnapshot(
                                    directory,
                                    scope,
                                    user_config.dry_run,
                                    temp_suffix=user_config.temp_suffix,
                                )
                            except Exception as error:
                                logger.warning("Skipping orphan pruning: %s", error)
                                logger.debug("Orphan-pruning setup failed", exc_info=True)
                    prune_complete = True

                    if (
                        user_config.xmp_sidecar
                        and not global_config.only_print_filenames
                        and (sidecars is None or not deleting_from_icloud)
                    ):
                        sidecars = SidecarTracker(
                            logger,
                            dry_run=user_config.dry_run,
                            prune=prune_snapshot,
                            auto_delete=auto_delete_manifest,
                        )

                    if user_config.skip_photos or user_config.skip_videos:
                        photo_video_phrase = "photos" if user_config.skip_videos else "videos"
                    else:
                        photo_video_phrase = "photos and videos"
                    if len(user_config.albums) == 0:
                        album_phrase = ""
                    elif len(user_config.albums) == 1:
                        album_phrase = f" from album {','.join(user_config.albums)}"
                    else:
                        album_phrase = f" from albums {','.join(user_config.albums)}"

                    logger.debug(f"Looking up all {photo_video_phrase}{album_phrase}...")

                    albums: Iterable[PhotoAlbum] = (
                        list(map_(library_object.albums.__getitem__, user_config.albums))
                        if len(user_config.albums) > 0
                        else [library_object.all]
                    )
                    album_lengths: Callable[[Iterable[PhotoAlbum]], Iterable[int]] = partial_1_1(
                        map_, len
                    )

                    album_sizes = list(album_lengths(albums))
                    for photo_album, album_size in zip(albums, album_sizes, strict=True):
                        photos_enumerator: Iterable[PhotoAsset] = photo_album
                        # the progress starts again with each album
                        photos_count: int | None = album_size

                        # Optional: Only download the x most recent photos.
                        if user_config.recent is not None:
                            photos_count = user_config.recent
                            photos_top: Iterable[PhotoAsset] = itertools.islice(
                                photos_enumerator, user_config.recent
                            )
                        else:
                            photos_top = photos_enumerator

                        if user_config.until_found is not None:
                            photos_count = None
                            # ensure photos iterator doesn't have a known length
                            # photos_enumerator = (p for p in photos_enumerator)

                        # Skip the one-line progress bar if we're only printing the filenames,
                        # or if the progress bar is explicitly disabled,
                        # or if this is not a terminal (e.g. cron or piping output to file)
                        if skip_bar:
                            photos_bar: Iterable[PhotoAsset] = photos_top
                            # logger.set_tqdm(None)
                        else:
                            photos_bar = tqdm(
                                iterable=photos_top,
                                total=photos_count,
                                leave=False,
                                dynamic_ncols=True,
                                ascii=True,
                            )
                            # logger.set_tqdm(photos_enumerator)

                        if photos_count is not None:
                            plural_suffix = "" if photos_count == 1 else "s"
                            photos_count_str = (
                                "the first" if photos_count == 1 else str(photos_count)
                            )

                            if user_config.skip_photos or user_config.skip_videos:
                                photo_video_phrase = (
                                    "photo" if user_config.skip_videos else "video"
                                ) + plural_suffix
                            else:
                                photo_video_phrase = (
                                    "photo or video" if photos_count == 1 else "photos and videos"
                                )
                        else:
                            photos_count_str = "???"
                            if user_config.skip_photos or user_config.skip_videos:
                                photo_video_phrase = (
                                    "photos" if user_config.skip_videos else "videos"
                                )
                            else:
                                photo_video_phrase = "photos and videos"
                        logger.info(
                            ("Downloading %s %s %s to %s ..."),
                            photos_count_str,
                            ",".join([_s.value for _s in user_config.sizes]),
                            photo_video_phrase,
                            directory,
                        )

                        consecutive_files_found = Counter(0)

                        def should_break(counter: Counter) -> bool:
                            """Exit if until_found condition is reached"""
                            return (
                                user_config.until_found is not None
                                and counter.value() >= user_config.until_found
                            )

                        status_exchange.get_progress().photos_count = (
                            0 if photos_count is None else photos_count
                        )
                        photos_counter = 0
                        failed_downloads = 0
                        # the first listed asset, which iCloud returns again for positions
                        # past the end of the listing on some accounts (#1562)
                        first_record_name: str | None = None
                        # deletes during the listing move the later assets one position up
                        deleted_in_album = 0

                        now = datetime.datetime.now(get_localzone())
                        # photos_iterator = iter(photos_enumerator)

                        download_photo = partial(
                            downloader, icloud, auto_delete_manifest=auto_delete_manifest
                        )
                        if sidecars is not None:
                            download_photo = partial(
                                download_photo,
                                sidecars=sidecars,
                                planned_download_sizes=planned_download_sizes
                                if user_config.dry_run
                                else None,
                            )

                        for item in photos_bar:
                            try:
                                if should_break(consecutive_files_found):
                                    logger.info(
                                        "Found %s consecutive previously downloaded photos. Exiting",
                                        user_config.until_found,
                                    )
                                    break
                                # item = next(photos_iterator)
                                should_delete = False

                                passer_result = passer(item)
                                download_result = (
                                    download_photo(consecutive_files_found, item)
                                    if passer_result
                                    else NOT_DOWNLOADED
                                )
                                failed_downloads += download_result.failed
                                if auto_delete_manifest is not None and auto_delete_complete:
                                    try:
                                        record_id = item._asset_record["recordName"]
                                        asset_id = item.id
                                        if (
                                            not passer_result
                                            or not isinstance(record_id, str)
                                            or not record_id
                                            or not isinstance(asset_id, str)
                                            or not asset_id
                                            or record_id in auto_delete_seen
                                        ):
                                            raise ValueError(
                                                "invalid, duplicate or skipped iCloud asset"
                                            )
                                        auto_delete_seen[record_id] = asset_id
                                        auto_delete_manifest.record_active(
                                            asset_id,
                                            [
                                                path
                                                for path in download_result.expected_paths
                                                if os.path.isfile(path)
                                                and not (
                                                    sidecars is not None
                                                    and path.endswith(".xmp")
                                                    and path.removesuffix(".xmp")
                                                    in sidecars.cleanup_owners
                                                )
                                            ],
                                            failed_sidecars=sidecars.failed_writes
                                            if sidecars
                                            else (),
                                        )
                                    except (OSError, ValueError, KeyError) as error:
                                        logger.warning("Skipping auto-delete: %s", error)
                                        logger.debug("Auto-delete tracking failed", exc_info=True)
                                        auto_delete_complete = False
                                if prune_snapshot is not None and prune_complete:
                                    if passer_result and not download_result.present:
                                        prune_complete = False
                                    try:
                                        prune_snapshot.record(
                                            item.id,
                                            download_result.created_paths,
                                            verify_sidecar=sidecars.verified_writer
                                            if sidecars is not None
                                            else None,
                                        )
                                    except Exception as error:
                                        logger.warning("Skipping orphan pruning: %s", error)
                                        logger.debug("Orphan tracking failed", exc_info=True)
                                        prune_complete = False
                                if passer_result and user_config.delete_after_download:
                                    if download_result.downloaded:
                                        if not _keep_live_photo_without_video(
                                            logger, user_config, item
                                        ):
                                            should_delete = True
                                    elif (
                                        not download_result.present
                                        and not global_config.only_print_filenames
                                    ):
                                        logger.warning(
                                            "Not deleting %s from iCloud: it is not present locally",
                                            build_filename_with_policies(
                                                user_config.file_match_policy,
                                                build_filename_cleaner(
                                                    user_config.keep_unicode_in_filenames
                                                ),
                                                item,
                                            ),
                                        )

                                if (
                                    passer_result
                                    and user_config.keep_icloud_recent_days is not None
                                    and not item.has_asset_date
                                ):
                                    # the age can't be known; asset_date fell back to 1970
                                    logger.warning(
                                        "Not deleting %s from iCloud: it has no creation date",
                                        build_filename_with_policies(
                                            user_config.file_match_policy,
                                            build_filename_cleaner(
                                                user_config.keep_unicode_in_filenames
                                            ),
                                            item,
                                        ),
                                    )
                                elif (
                                    passer_result
                                    and user_config.keep_icloud_recent_days is not None
                                ):
                                    created_date = item.created.astimezone(get_localzone())
                                    age_days = (now - created_date).days
                                    logger.debug(f"Created date: {created_date}")
                                    logger.debug(
                                        f"Keep iCloud recent days: {user_config.keep_icloud_recent_days}"
                                    )
                                    logger.debug(f"Age days: {age_days}")
                                    if age_days < user_config.keep_icloud_recent_days:
                                        # Create filename cleaner for debug message
                                        filename_cleaner_for_debug = build_filename_cleaner(
                                            user_config.keep_unicode_in_filenames
                                        )
                                        debug_filename = build_filename_with_policies(
                                            user_config.file_match_policy,
                                            filename_cleaner_for_debug,
                                            item,
                                        )
                                        logger.debug(
                                            "Skipping deletion of %s as it is within the keep_icloud_recent_days period (%d days old)",
                                            debug_filename,
                                            age_days,
                                        )
                                    elif _keep_live_photo_without_video(logger, user_config, item):
                                        pass
                                    elif download_result.present:
                                        should_delete = True
                                    elif not global_config.only_print_filenames:
                                        logger.warning(
                                            "Not deleting %s from iCloud: it is not present locally",
                                            build_filename_with_policies(
                                                user_config.file_match_policy,
                                                build_filename_cleaner(
                                                    user_config.keep_unicode_in_filenames
                                                ),
                                                item,
                                            ),
                                        )

                                if should_delete and sidecars is not None:
                                    if not sidecars.can_delete(download_result.expected_paths):
                                        logger.warning(
                                            "Keeping %s in iCloud: XMP write failed or metadata conflicts",
                                            item.calculate_filename(),
                                        )
                                        should_delete = False
                                    elif item._asset_record["recordName"] in deleted_records:
                                        # A stale page can still list an already deleted record.
                                        should_delete = False
                                if should_delete:
                                    # Create filename cleaner and builder for delete operations
                                    filename_cleaner_for_delete = build_filename_cleaner(
                                        user_config.keep_unicode_in_filenames
                                    )
                                    filename_builder_for_delete = create_filename_builder(
                                        user_config.file_match_policy, filename_cleaner_for_delete
                                    )
                                    if user_config.dry_run:
                                        deleted = delete_photo_dry_run(
                                            logger,
                                            library_object,
                                            item,
                                            filename_builder_for_delete,
                                        )
                                    else:
                                        try:
                                            deleted = delete_photo(
                                                logger,
                                                library_object,
                                                item,
                                                filename_builder_for_delete,
                                            )
                                        except (RequestException, PyiCloudConnectionErrorException):
                                            if sidecars is None:
                                                raise
                                            # Apple may have applied the change before the response failed.
                                            logger.error(
                                                "Cannot confirm iCloud deletion of %s. Stopping without retrying.",
                                                item.calculate_filename(),
                                            )
                                            return 1

                                    # A dry run leaves the album offset unchanged.
                                    if deleted and not user_config.dry_run:
                                        if sidecars is not None:
                                            deleted_records.add(item._asset_record["recordName"])
                                            sidecars.protect_deleted(download_result.expected_paths)
                                        photo_album.increment_offset(-1)
                                        deleted_in_album += 1

                                photos_counter += 1
                                if photos_counter == 1:
                                    record_name = item._asset_record.get("recordName")
                                    if isinstance(record_name, str):
                                        first_record_name = record_name
                                status_exchange.get_progress().photos_counter = photos_counter

                                if status_exchange.get_progress().cancel:
                                    break

                            except StopIteration:
                                break

                        if global_config.only_print_filenames:
                            # go on with the next album; nothing is deleted below
                            status_exchange.get_progress().reset()
                            continue
                        else:
                            pass

                        # iCloud said beforehand how many assets the album holds. The listing
                        # stops at the first empty page, so an empty page halfway would otherwise
                        # end the run as if everything was downloaded (#1390)
                        listed_everything = (
                            user_config.recent is None and user_config.until_found is None
                        )
                        if status_exchange.get_progress().cancel:
                            auto_delete_complete = False
                            prune_complete = False
                            logger.info("Iteration was cancelled")
                            status_exchange.get_progress().photos_last_message = (
                                "Iteration was cancelled"
                            )
                        elif (
                            listed_everything
                            and photos_counter < album_size
                            and _listing_ended_early(
                                logger,
                                photo_album,
                                album_size - deleted_in_album,
                                first_record_name,
                            )
                        ):
                            auto_delete_complete = False
                            prune_complete = False
                            listing_incomplete = True
                            where = f"album {photo_album}" if str(photo_album) else "the library"
                            message = (
                                f"iCloud listed only {photos_counter} of {album_size} items in "
                                f"{where}; the listing ended early, so not everything was "
                                "downloaded. Run icloudpd again to download the rest"
                            )
                            logger.error(message)
                            status_exchange.get_progress().photos_last_message = message
                        else:
                            if listed_everything and photos_counter < album_size:
                                # asking again returned nothing new: iCloud counts assets
                                # that it doesn't list, so this is not an early end (#1523)
                                auto_delete_complete = False
                                prune_complete = False
                                where = (
                                    f"album {photo_album}" if str(photo_album) else "the library"
                                )
                                skipped = [
                                    option
                                    for option, used in (
                                        ("--auto-delete", user_config.auto_delete),
                                        ("--prune-orphans", user_config.prune_orphans),
                                    )
                                    if used
                                ]
                                logger.warning(
                                    "iCloud counts %d items in %s but listed %d. Asking again where "
                                    "the listing ended and at the last counted position returned "
                                    "nothing new, so the run goes on as complete, but the counts "
                                    "still don't match%s",
                                    album_size,
                                    where,
                                    photos_counter,
                                    f"; {' and '.join(skipped)} skipped for this run"
                                    if skipped
                                    else "",
                                )
                            if user_config.skip_photos or user_config.skip_videos:
                                photo_video_phrase = (
                                    "photos" if user_config.skip_videos else "videos"
                                )
                            else:
                                photo_video_phrase = "photos and videos"
                            if failed_downloads:
                                # each one was logged above, which is easy to miss in a long run
                                message = (
                                    f"Not everything was downloaded: {failed_downloads} "
                                    f"file{'' if failed_downloads == 1 else 's'} failed. Run "
                                    "icloudpd again to retry"
                                )
                                if (
                                    user_config.ignore_indexing_state
                                    and library_object.indexing_state_ignored
                                    and not library_object.indexing_check_failed_on_missing_index
                                ):
                                    # keep the incomplete-listing warning in the last line (#1387)
                                    message += (
                                        ". The listing may also be incomplete: iCloud still "
                                        "reported the library as indexing and "
                                        "--ignore-indexing-state was used; a later run without "
                                        "the option picks up what is missing"
                                    )
                                logger.error(message)
                            elif (
                                user_config.ignore_indexing_state
                                and library_object.indexing_check_failed_on_missing_index
                            ):
                                # a run without the option never gets past this check, so
                                # don't suggest one (#1361)
                                message = (
                                    f"All {photo_video_phrase} that iCloud listed have been "
                                    "downloaded. iCloud's indexing check keeps failing on a "
                                    "missing index that the listing doesn't use, so "
                                    "--ignore-indexing-state is needed on every run for this "
                                    "library"
                                )
                                # expected on every run for these accounts, and the startup
                                # warning already says the check is bypassed (#1361)
                                logger.info(message)
                            elif (
                                user_config.ignore_indexing_state
                                and library_object.indexing_state_ignored
                            ):
                                # the warning at the start is easy to miss in an unattended
                                # run; the last line must not claim a complete download (#1387)
                                message = (
                                    f"All {photo_video_phrase} that iCloud listed have been "
                                    "downloaded, but the listing may be incomplete: iCloud still "
                                    "reported the library as indexing and --ignore-indexing-state "
                                    "was used. A later run without the option picks up what is "
                                    "missing"
                                )
                                logger.warning(message)
                            else:
                                message = f"All {photo_video_phrase} have been downloaded"
                                logger.info(message)
                            status_exchange.get_progress().photos_last_message = message
                        status_exchange.get_progress().reset()

                    if (
                        sidecars is not None
                        and not user_config.dry_run
                        and (auto_delete_manifest is not None or prune_snapshot is not None)
                    ):
                        # A later, lower record name can change the bytes written earlier.
                        # Attribute the final fingerprint to every owner of that path.
                        for path, owners in sidecars.cleanup_owners.items():
                            if status_exchange.get_progress().cancel:
                                auto_delete_complete = prune_complete = False
                                break
                            if path in sidecars.failed_writes:
                                # Keep this path's previous pruning fingerprint. Auto-delete
                                # still requires a complete ownership scan.
                                auto_delete_complete = False
                                continue
                            try:
                                writer, verified = sidecars.verified_writer(path)
                                sidecar_path = path + ".xmp"
                                if auto_delete_manifest is not None and auto_delete_complete:
                                    auto_delete_manifest.record_shared_sidecar(
                                        writer, sidecar_path, owners
                                    )
                                if prune_snapshot is not None and prune_complete:
                                    prune_snapshot.record_shared_sidecar(
                                        writer, Path(sidecar_path), owners, verified
                                    )
                            except (OSError, ValueError) as error:
                                logger.warning(
                                    "Skipping cleanup: cannot track XMP sidecar: %s", error
                                )
                                auto_delete_complete = prune_complete = False

                    if prune_snapshot is not None:
                        if prune_complete:
                            try:

                                def inspect_existing(
                                    item: PhotoAsset,
                                    *,
                                    destination: str = directory,
                                    service: PyiCloudService = icloud,
                                ) -> tuple[str, ...]:
                                    return download_builder(
                                        logger=logger,
                                        folder_structure=user_config.folder_structure,
                                        directory=destination,
                                        primary_sizes=user_config.sizes,
                                        force_size=user_config.force_size,
                                        only_print_filenames=False,
                                        set_exif_datetime=user_config.set_exif_datetime,
                                        skip_live_photos=user_config.skip_live_photos,
                                        live_photo_size=user_config.live_photo_size,
                                        dry_run=True,
                                        file_match_policy=user_config.file_match_policy,
                                        xmp_sidecar=user_config.xmp_sidecar,
                                        lp_filename_generator=lp_filename_generator,
                                        filename_builder=create_filename_builder(
                                            user_config.file_match_policy,
                                            build_filename_cleaner(
                                                user_config.keep_unicode_in_filenames
                                            ),
                                        ),
                                        raw_policy=user_config.align_raw,
                                        icloud=service,
                                        counter=Counter(),
                                        photo=item,
                                        inspect_only=True,
                                    ).expected_paths

                                prune_snapshot.finish(
                                    logger,
                                    library_object,
                                    user_config.dry_run,
                                    lambda: status_exchange.get_progress().cancel,
                                    inspect_existing
                                    if user_config.prune_orphans_adopt_existing
                                    else None,
                                )
                            except Exception as error:
                                logger.warning("Skipping orphan pruning: %s", error)
                                logger.debug("Orphan-pruning finalization failed", exc_info=True)
                        else:
                            logger.warning("Skipping orphan pruning: download run did not complete")

                    if auto_delete_manifest is not None:
                        if not auto_delete_complete or len(auto_delete_seen) != photos_count:
                            logger.warning(
                                "Skipping auto-delete: active-library scan did not complete"
                            )
                        else:
                            try:
                                # Verify a fresh full listing, including hidden/shared originals,
                                # before treating any ID as absent or touching local files.
                                active_ids = library_photo_ids(
                                    library_object, expected_visible=auto_delete_seen
                                )
                                if status_exchange.get_progress().cancel:
                                    raise ValueError("auto-delete was cancelled")
                                auto_delete_manifest.active_ids = active_ids
                                auto_delete_manifest.validate_generation()
                                autodelete_photos(
                                    logger,
                                    user_config.dry_run,
                                    library_object,
                                    auto_delete_manifest,
                                    cancelled=lambda: status_exchange.get_progress().cancel,
                                    listing_ended_early=lambda album, size, first: (
                                        _listing_ended_early(logger, album, size, first)
                                    ),
                                )
                                if not user_config.dry_run:
                                    auto_delete_manifest.commit_generation()
                                    auto_delete_manifest.save()
                            except Exception as error:
                                logger.warning("Skipping auto-delete: %s", error)
                                logger.debug("Auto-delete finalization failed", exc_info=True)
        except AutoDeleteLockError as error:
            logger.warning("Skipping overlapping auto-delete run: %s", error)
            return 1
        except PyiCloudFailedLoginException as error:
            sign_in_error = apple_sign_in_error(error)
            logger.error(sign_in_error)
            service_error = apple_service_error(error)
            wrong_password = service_error is not None and service_error[1] == WRONG_PASSWORD_CODE
            ask_again = (
                wrong_password and PasswordProvider.WEBUI in global_config.password_providers
            )
            if wrong_password:
                log_sign_in_hints(logger, user_config, error, ask_again)
            if captured_responses:
                logger.debug("Sign-in requests and responses (for a bug report):")
            dump_responses(logger.debug, captured_responses)
            if update_auth_error_in_webui(status_exchange, sign_in_error):
                # it was entered in the web UI, which asks again
                error_to_show, attended = sign_in_error, not signed_in
                continue
            if ask_again and given is not None:
                provider, password = given
                if provider in STORED_PASSWORDS:
                    refused_passwords.add(password)
                # with --login-confirmation somebody has just pressed Start
                error_to_show, attended = (
                    sign_in_error,
                    not signed_in and global_config.login_confirmation == LoginConfirmation.WEBUI,
                )
                continue
            show_failed_run_in_webui(status_exchange, sign_in_error)
            return 1
        except PyiCloudFailedMFAException as error:
            logger.error(str(error))
            dump_responses(logger.debug, captured_responses)
            if update_auth_error_in_webui(status_exchange, str(error)):
                error_to_show, attended = str(error), not signed_in
                continue
            show_failed_run_in_webui(status_exchange, str(error))
            return 1
        except (
            PyiCloudServiceNotActivatedException,
            PyiCloudServiceUnavailableException,
            PyiCloudAPIResponseException,
            PyiCloudConnectionErrorException,
        ) as error:
            logger.error(error)
            dump_responses(logger.debug, captured_responses)
            if update_auth_error_in_webui(status_exchange, str(error)):
                # it happened while something from the web UI was checked: it asks again
                error_to_show, attended = str(error), not signed_in
                continue
            show_failed_run_in_webui(status_exchange, str(error))
            return 1
        except (
            ChunkedEncodingError,
            ContentDecodingError,
            StreamConsumedError,
            UnrewindableBodyError,
        ) as error:
            if not signed_in:
                logger.error("Connection to iCloud was interrupted during the sign-in: %s", error)
                if update_auth_error_in_webui(status_exchange, str(error)):
                    error_to_show, attended = str(error), True
                    continue
                show_failed_run_in_webui(
                    status_exchange,
                    f"Connection to iCloud was interrupted during the sign-in: {error}",
                )
                return 1
            logger.debug(error)
            logger.debug("Retrying...")
            # these errors we can safely retry
            continue
        except Exception:
            dump_responses(logger.debug, captured_responses)
            raise
        finally:
            if auto_delete_manifest is not None:
                try:
                    auto_delete_manifest.close()
                except OSError as error:
                    logger.warning("Cannot close auto-delete lock: %s", error)
            if prune_snapshot is not None:
                try:
                    prune_snapshot.close()
                except OSError as error:
                    logger.warning("Cannot close orphan-pruning lock: %s", error)

        # In single run mode, we don't handle watch intervals - that's done at higher level
        break

    return 1 if listing_incomplete else 0
