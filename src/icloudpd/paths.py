"""Path functions"""

import os


def remove_unicode_chars(value: str) -> str:
    """Removes unicode chars from the string"""
    result = value.encode("utf-8").decode("ascii", "ignore")
    return result


# Names Windows reserves for devices, with any extension (CON.jpg is as
# unusable there as CON), plus the console streams
WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)


def clean_filename(filename: str) -> str:
    """Replaces invalid chars in filenames with '_'

    Also makes the name usable on Windows: reserved device names get a
    trailing underscore, and trailing dots and spaces (which Windows
    silently strips, so the file on disk would not match the name
    icloudpd looks for on the next run) are removed.
    """
    invalid = '<>:"/\\|?*\0'
    result = filename

    for char in invalid:
        result = result.replace(char, "_")

    result = result.rstrip(". ")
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
