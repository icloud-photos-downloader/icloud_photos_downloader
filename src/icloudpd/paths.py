"""Path functions"""

import os
import sys


def remove_unicode_chars(value: str) -> str:
    """Removes unicode chars from the string"""
    result = value.encode("utf-8").decode("ascii", "ignore")
    return result


def clean_filename(filename: str) -> str:
    """Replaces invalid chars in filenames with '_'"""
    invalid = '<>:"/\\|?*\0'
    result = filename

    for char in invalid:
        result = result.replace(char, "_")

    return result


# Names Windows reserves for devices, with any extension (CON.jpg is as
# unusable there as CON), plus the console streams
WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)


def clean_windows_filename(filename: str, *, is_windows: bool | None = None) -> str:
    """Make a final filename usable on Windows, leaving other platforms alone.

    A reserved device name stem gets a trailing underscore. This must run
    on the name that is actually saved, after the version and live-photo
    suffixes are added: CON-medium.JPG and CON_HEVC.MOV are already valid
    on Windows and must not change, while a stem that is itself reserved
    (CON.HEIC, or CON.jpg left behind by the unicode cleaner) still gets
    its underscore. A name-id7 suffix likewise already makes a reserved
    stem usable (CON_QVpTNGN.jpg). On other platforms names that already
    work, such as an existing CON.jpg, keep their name.
    """
    if is_windows is None:
        is_windows = sys.platform == "win32"
    if not is_windows:
        return filename
    stem, dot, rest = filename.partition(".")
    if stem.upper() in WINDOWS_RESERVED_NAMES:
        return f"{stem}_" + (f".{rest}" if dot else "")
    return filename


def local_download_path(filename: str, download_dir: str) -> str:
    """Returns the full download path, including size"""
    download_path = os.path.join(download_dir, filename)
    return download_path
