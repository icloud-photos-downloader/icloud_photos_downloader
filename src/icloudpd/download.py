"""Handles file downloads with retries and error handling"""

import base64
import datetime
import logging
import os
import re
import time
from functools import partial
from typing import Callable

from requests import Response
from requests.exceptions import ChunkedEncodingError
from requests.exceptions import ConnectionError as RequestsConnectionError
from tzlocal import get_localzone

# Import the constants object so that we can mock WAIT_SECONDS in tests
from icloudpd import constants
from pyicloud_ipd.asset_version import AssetVersion, calculate_version_filename
from pyicloud_ipd.base import PyiCloudService
from pyicloud_ipd.exceptions import (
    PyiCloudAPIResponseException,
    PyiCloudConnectionErrorException,
)
from pyicloud_ipd.services.photos import PhotoAsset
from pyicloud_ipd.version_size import VersionSize


def update_mtime(created: datetime.datetime, download_path: str) -> None:
    """Set the modification time of the downloaded file to the photo creation date"""
    if created:
        created_date = None
        try:
            created_date = created.astimezone(get_localzone())
        except (ValueError, OSError):
            # We already show the timezone conversion error in base.py,
            # when generating the download directory.
            # So just return silently without touching the mtime.
            return
        set_utime(download_path, created_date)


def set_utime(download_path: str, created_date: datetime.datetime) -> None:
    """Set date & time of the file"""
    try:
        ctime = time.mktime(created_date.timetuple())
    except OverflowError:
        ctime = time.mktime(datetime.datetime(1970, 1, 1, 0, 0, 0).timetuple())
    os.utime(download_path, (ctime, ctime))


def mkdirs_for_path(logger: logging.Logger, download_path: str) -> bool:
    """Creates hierarchy of folders for file path if it needed"""
    try:
        # get back the directory for the file to be downloaded and create it if
        # not there already
        download_dir = os.path.dirname(download_path)
        os.makedirs(name=download_dir, exist_ok=True)
        return True
    except OSError:
        logger.error(
            "Could not create folder %s",
            download_dir,
        )
        return False


def mkdirs_for_path_dry_run(logger: logging.Logger, download_path: str) -> bool:
    """DRY Run for Creating hierarchy of folders for file path"""
    download_dir = os.path.dirname(download_path)
    if not os.path.exists(download_dir):
        logger.debug(
            "[DRY RUN] Would create folder hierarchy %s",
            download_dir,
        )
    return True


def content_range_total(response: Response) -> int | None:
    """Size of the whole file from the Content-Range of a partial response (bytes 0-99/250)"""
    match = re.fullmatch(r"bytes \d+-\d+/(\d+)", str(response.headers.get("Content-Range", "")))
    return int(match.group(1)) if match else None


def content_range_start(response: Response) -> int | None:
    """Offset of the first byte in the response body: the Content-Range start, 0 for a 200 without
    one, None when it can't be told (an unreadable Content-Range, or another status without one)"""
    content_range = response.headers.get("Content-Range")
    if content_range is None:
        return 0 if response.status_code == 200 else None
    match = re.fullmatch(r"bytes (\d+)-\d+/\d+", str(content_range))
    return int(match.group(1)) if match else None


class DownloadSizeMismatchError(Exception):
    """The downloaded file doesn't have the size iCloud reports for it (#116, #1493)"""

    def __init__(self, size: int, expected_size: int, remove_error: OSError | None) -> None:
        super().__init__(f"{size} bytes instead of {expected_size}")
        self.size = size
        self.expected_size = expected_size
        self.remove_error = remove_error


def download_response_to_path(
    response: Response,
    temp_download_path: str,
    append_mode: bool,
    download_path: str,
    created_date: datetime.datetime,
    expected_size: int | None = None,
) -> bool:
    """Saves response content into file with desired created date.

    Returns False when the response held only part of the file: the partial file is kept,
    so the rest can be requested from where it stopped.

    Raises DownloadSizeMismatchError when the finished file doesn't have the expected size:
    the file is removed instead of saved, so later runs don't skip a broken file."""
    with open(temp_download_path, ("ab" if append_mode else "wb")) as file_obj:
        for chunk in response.iter_content(chunk_size=128 * 1024):
            if chunk:
                file_obj.write(chunk)
    total_size = content_range_total(response)
    downloaded_size = os.path.getsize(temp_download_path)
    if total_size is not None and downloaded_size < total_size:
        return False
    if expected_size and downloaded_size != expected_size:
        try:
            os.remove(temp_download_path)
            remove_error = None
        except OSError as error:
            remove_error = error
        raise DownloadSizeMismatchError(downloaded_size, expected_size, remove_error)
    os.rename(temp_download_path, download_path)
    update_mtime(created_date, download_path)
    return True


def download_response_to_path_dry_run(
    logger: logging.Logger,
    _response: Response,
    _temp_download_path: str,
    _append_mode: bool,
    download_path: str,
    _created_date: datetime.datetime,
    _expected_size: int | None = None,
) -> bool:
    """Pretends to save response content into a file with desired created date"""
    logger.info(
        "[DRY RUN] Would download %s",
        download_path,
    )
    return True


def download_media(
    logger: logging.Logger,
    dry_run: bool,
    icloud: PyiCloudService,
    photo: PhotoAsset,
    download_path: str,
    version: AssetVersion,
    size: VersionSize,
    filename_builder: Callable[[PhotoAsset], str],
    temp_suffix: str = ".part",
) -> bool:
    """Download the photo to path, with retries and error handling"""

    mkdirs_local = mkdirs_for_path_dry_run if dry_run else mkdirs_for_path
    if not mkdirs_local(logger, download_path):
        return False

    checksum = base64.b64decode(version.checksum)
    checksum32 = base64.b32encode(checksum).decode()
    download_dir = os.path.dirname(download_path)
    temp_download_path = os.path.join(download_dir, checksum32) + temp_suffix

    download_local = (
        partial(download_response_to_path_dry_run, logger) if dry_run else download_response_to_path
    )

    retries = 0
    started_over = False
    while True:
        try:
            append_mode = os.path.exists(temp_download_path)
            current_size = os.path.getsize(temp_download_path) if append_mode else 0
            if version.size and current_size == version.size:
                # Killed after the last byte arrived but before the rename. Resuming
                # would ask for the bytes past the end of the file, which iCloud
                # answers 416, so the file would never be saved
                if dry_run:
                    logger.info("[DRY RUN] Would download %s", download_path)
                    return True
                os.rename(temp_download_path, download_path)
                update_mtime(photo.created, download_path)
                return True
            if version.size and current_size > version.size:
                # Longer than the file itself, so not a prefix of it and not resumable
                # either (416 on every run); discard it and download from the start
                logger.warning(
                    "Partial file %s is longer than %s (%d instead of %d bytes); "
                    "discarding it and downloading again",
                    temp_download_path,
                    download_path,
                    current_size,
                    version.size,
                )
                if not dry_run:
                    os.remove(temp_download_path)
                append_mode = False
                current_size = 0
            if append_mode:
                logger.debug(f"Resuming downloading of {download_path} from {current_size}")

            photo_response = photo.download(icloud.photos.session, version.url, current_size)
            try:
                logger.debug(
                    "Response for %s: status %s, Content-Range %s, Content-Length %s",
                    download_path,
                    photo_response.status_code,
                    photo_response.headers.get("Content-Range"),
                    photo_response.headers.get("Content-Length"),
                )
                if photo_response.ok:
                    # A resume asks for bytes=N-, but iCloud's CDN sometimes ignores that and sends the
                    # whole file; appending it to the partial file would corrupt it, so start over
                    body_start = content_range_start(photo_response)
                    if append_mode and body_start != current_size:
                        # Start over only once per call: a CDN that keeps ignoring the range on a
                        # connection that keeps dropping would otherwise download forever
                        if body_start != 0 or started_over:
                            logger.error(
                                "Got %s from byte %s instead of %d; it will be retried on the next run",
                                download_path,
                                "unknown" if body_start is None else body_start,
                                current_size,
                            )
                            break
                        logger.debug(
                            "Server ignored the range for %s; starting over", download_path
                        )
                        append_mode = False
                        current_size = 0
                        started_over = True
                    if download_local(
                        photo_response,
                        temp_download_path,
                        append_mode,
                        download_path,
                        photo.created,
                        version.size,
                    ):
                        return True
                    # The response ended before the size in its Content-Range (iCloud sends one on
                    # every download); ask for the rest while that brings more data, otherwise keep
                    # the partial file for the next run
                    downloaded_size = os.path.getsize(temp_download_path)
                    total_size = content_range_total(photo_response)
                    if downloaded_size > current_size:
                        logger.debug(
                            "Got %d of %d bytes of %s, requesting the rest",
                            downloaded_size,
                            total_size,
                            download_path,
                        )
                        continue
                    logger.error(
                        "Could not download all of %s (%d of %d bytes); it will be resumed on the next run",
                        download_path,
                        downloaded_size,
                        total_size,
                    )
                    break
                else:
                    # Use the standard original filename generator for error logging
                    from icloudpd.base import lp_filename_original as simple_lp_filename_generator

                    # Get the proper filename using filename_builder
                    base_filename = filename_builder(photo)
                    version_filename = calculate_version_filename(
                        base_filename, version, size, simple_lp_filename_generator, photo.item_type
                    )
                    logger.error(
                        "Could not find URL to download %s for size %s",
                        version_filename,
                        size.value,
                    )
                    break
            finally:
                # Release the connection on every way out, also when the body was left unread
                photo_response.close()

        except PyiCloudAPIResponseException as ex:
            if "Invalid global session" in str(ex):
                logger.error("Session error, re-authenticating...")
                if retries > 0:
                    # If the first re-authentication attempt failed,
                    # start waiting a few seconds before retrying in case
                    # there are some issues with the Apple servers
                    time.sleep(constants.WAIT_SECONDS)

                icloud.authenticate()
            else:
                # short circuiting 0 retries
                if retries == constants.MAX_RETRIES:
                    break
                # you end up here when p.e. throttling by Apple happens
                wait_time = (retries + 1) * constants.WAIT_SECONDS
                # Get the proper filename for error messages
                error_filename = filename_builder(photo)
                logger.error(
                    "Error downloading %s, retrying after %s seconds...", error_filename, wait_time
                )
                time.sleep(wait_time)

        except PyiCloudConnectionErrorException as error:
            # The request itself couldn't reach iCloud (#1347). Skip this file instead of
            # ending the whole run; a partial file stays and is resumed on the next run
            logger.error("Could not connect to iCloud to download %s: %s", download_path, error)
            break

        except (ChunkedEncodingError, RequestsConnectionError) as error:
            # The connection dropped (#1311). Since urllib3 2 a body shorter than its
            # Content-Length raises here instead of being saved cut off. Resume from the
            # partial file while that brings more data
            downloaded_size = (
                os.path.getsize(temp_download_path) if os.path.exists(temp_download_path) else 0
            )
            if downloaded_size > current_size:
                logger.debug(
                    "Connection lost after %d bytes of %s, resuming: %s",
                    downloaded_size,
                    download_path,
                    error,
                )
                continue
            logger.error("Connection lost while downloading %s: %s", download_path, error)
            break

        except DownloadSizeMismatchError as error:
            # Saving it would make later runs skip a broken file as already downloaded
            logger.error(
                "%s has %d bytes, but iCloud says it has %d; it wasn't saved and will be "
                "downloaded again on the next run",
                download_path,
                error.size,
                error.expected_size,
            )
            if error.remove_error is not None:
                # left in place it would be resumed past its end on every run
                logger.error(
                    "Could not remove %s, please remove it by hand: %s",
                    temp_download_path,
                    error.remove_error,
                )
            break

        except OSError as error:
            logger.error(
                "IOError while writing file to %s: %s. Skipping this file...",
                download_path,
                error,
            )
            break
        retries = retries + 1
        if retries >= constants.MAX_RETRIES:
            break
    if retries >= constants.MAX_RETRIES:
        # Get the proper filename for error messages
        error_filename = filename_builder(photo)
        logger.error(
            "Could not download %s. Please try again later.",
            error_filename,
        )

    return False
