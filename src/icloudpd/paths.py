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

    Reserved device names get a trailing underscore, and trailing dots and
    spaces (which Windows silently strips, so the file on disk would not
    match the name icloudpd looks for on the next run) are removed. This
    must run on the final name, after the unicode cleaner and the
    file-match policy: removing unicode can leave a reserved name behind
    (CON\u00e9.jpg becomes CON.jpg), while a name-id7 suffix already makes
    a reserved stem usable (CON_QVpTNGN.jpg) and must not gain another
    underscore. On other platforms names that already work, such as an
    existing CON.jpg or photo., keep their name.
    """
    if is_windows is None:
        is_windows = sys.platform == "win32"
    if not is_windows:
        return filename
    result = filename.rstrip(". ")
    stem, dot, rest = result.partition(".")
    if stem.rstrip(". ").upper() in WINDOWS_RESERVED_NAMES:
        result = f"{stem.rstrip('. ')}_"
        if dot:
            result = f"{result}.{rest}"
    return result or "_"


def local_download_path(filename: str, download_dir: str) -> str:
    """Returns the full download path, including size"""
    download_path = os.path.join(download_dir, filename)
    return download_path
