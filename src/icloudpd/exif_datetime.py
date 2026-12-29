"""Get/set EXIF dates from photos"""

import datetime
import logging
import struct
import typing

import piexif
from piexif._exceptions import InvalidImageDataError

# Writing the three date tags adds about 70-200 bytes to a JPEG; anything larger is not ours
MAX_DATE_TAGS_SIZE = 1024

EXIF_DATE_FORMAT = "%Y:%m:%d %H:%M:%S"

# Time zones are whole quarter hours apart, from UTC-12:00 to UTC+14:00
TIME_ZONE_STEP = datetime.timedelta(minutes=15)
MAX_TIME_ZONE_DIFFERENCE = datetime.timedelta(hours=26)


def is_same_date_in_other_time_zone(found: str, date: str) -> bool:
    """True when two EXIF dates can be the same moment, written in two time zones.

    EXIF dates have no time zone, so only the difference between them can tell."""
    try:
        difference = abs(
            datetime.datetime.strptime(found, EXIF_DATE_FORMAT)
            - datetime.datetime.strptime(date, EXIF_DATE_FORMAT)
        )
    except ValueError:
        return False
    return difference <= MAX_TIME_ZONE_DIFFERENCE and not difference % TIME_ZONE_STEP


def has_own_exif_date(
    logger: logging.Logger, path: str, date: str, local_size: int, icloud_size: int
) -> bool:
    """True when path looks like the iCloud file after --set-exif-datetime wrote date into it.

    Writing the date makes the local JPEG a little larger than the one in iCloud, so the
    name-size check would take it for a different photo and download it again (#380).
    The date is written in the local time zone, which can be another one by now (#1568)."""
    if not path.lower().endswith((".jpg", ".jpeg")):
        return False
    if not 0 < local_size - icloud_size <= MAX_DATE_TAGS_SIZE:
        return False
    found: str | bytes | None = get_photo_exif(logger, path)
    if isinstance(found, bytes):
        found = found.decode("ascii", errors="replace")
    if found is None:
        return False
    return found == date or is_same_date_in_other_time_zone(found, date)


def get_photo_exif(logger: logging.Logger, path: str) -> str | None:
    """Get EXIF date for a photo, return nothing if there is an error"""
    # piexif raises struct.error on a truncated or malformed EXIF block (hMatoba/Piexif#129)
    try:
        exif_dict: piexif.ExifIFD = piexif.load(path)
        return typing.cast(str | None, exif_dict.get("Exif").get(36867))
    except (ValueError, InvalidImageDataError, struct.error):
        logger.debug("Error fetching EXIF data for %s", path)
        return None


def set_photo_exif(logger: logging.Logger, path: str, date: str) -> None:
    """Set EXIF date on a photo, do nothing if there is an error"""
    try:
        exif_dict = piexif.load(path)
        # DateTime belongs in the main IFD ("0th"); piexif drops "1st" (the thumbnail IFD)
        # when there is no thumbnail, so the date never reached the file there
        exif_dict.get("0th")[306] = date
        exif_dict.get("Exif")[36867] = date
        exif_dict.get("Exif")[36868] = date
        exif_bytes = piexif.dump(exif_dict)
        piexif.insert(exif_bytes, path)
    except (ValueError, InvalidImageDataError, struct.error):
        logger.debug("Error setting EXIF data for %s", path)
        return
