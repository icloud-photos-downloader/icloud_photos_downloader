"""Helpers for diagnostic files that users may share in bug reports.

The photo error dump exists so that a maintainer can see the shape of a
record iCloud returned. The raw records also contain signed download
URLs, which grant anyone holding them access to the photo until they
expire, so values that look like credentials or links are replaced
before anything is written to disk. Field names, types and the rest of
the record are kept, which is what debugging a missing or renamed field
actually needs.
"""

import contextlib
import json
import os
import re
from typing import Any, Mapping
from urllib.parse import urlsplit

REDACTED = "<redacted>"

# Keys whose values are credentials or bearer links rather than data
# about the photo. Matched case-insensitively as a substring of the key,
# so e.g. "downloadURL" and "dsWebAuthToken" are covered. Substring
# matching can over-redact an unrelated field that merely contains one
# of these words, which is the safer direction for a file users are
# asked to share.
_SENSITIVE_KEY = re.compile(
    r"(download_?url|url|token|signature|cookie|password|secret|authorization)",
    re.IGNORECASE,
)

# Exact keys (lowercased) whose values are sensitive but whose names are
# too generic for substring matching: "wrappingKey" is the asset's
# encryption key, but matching "key" would hide unrelated fields. The
# location keys carry the photo's GPS location ("locationEnc" and
# "locationV2Enc" as plain base64, the other two as coordinates), but
# matching "location" would also hide e.g. "locationName".
_SENSITIVE_EXACT_KEYS = frozenset(
    {
        "wrappingkey",
        "locationenc",
        "locationv2enc",
        "locationlatitude",
        "locationlongitude",
    }
)

_URL = re.compile(r"^https?://", re.IGNORECASE)

    

def _redact_url(value: str) -> str:
    """Keep the scheme and host of a URL, drop the path and query.

    Signed iCloud download links carry their signature in the query
    string (and identifying material in the path), while the host alone
    still tells a maintainer which endpoint produced the record.
    """
    parts = urlsplit(value)
    if not parts.netloc:
        return REDACTED
    return f"{parts.scheme}://{parts.netloc}/{REDACTED}"


def redact_sensitive(value: Any) -> Any:
    """Return a copy of ``value`` with credential-like values redacted.

    A value is redacted when its key names a credential or link (see
    ``_SENSITIVE_KEY``) or when the value itself is an http(s) URL,
    wherever it appears. Everything else is copied unchanged, and the
    input is never mutated.
    """
    if isinstance(value, Mapping):
        return {
            key: REDACTED
            if isinstance(key, str)
            and (_SENSITIVE_KEY.search(key) or key.lower() in _SENSITIVE_EXACT_KEYS)
            else redact_sensitive(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_sensitive(item) for item in value]
    if isinstance(value, str) and _URL.match(value):
        return _redact_url(value)
    return value


def write_photo_error_dump(
    path: str,
    master_record: Mapping[str, Any],
    asset_record: Mapping[str, Any],
) -> None:
    """Write the redacted photo records to ``path`` for a bug report.

    The file is created with owner-only permissions (0600) where the
    platform supports them, since even a redacted record describes the
    user's library. An existing file is truncated and, on POSIX, its
    permissions are tightened to match.
    """
    payload = {
        "master_record": redact_sensitive(master_record),
        "asset_record": redact_sensitive(asset_record),
    }
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if os.name == "posix":
            # Tightening permissions can fail where the file can still
            # be written, e.g. on an SMB/NAS share or when an earlier
            # run as another user left the file behind. The 0o600 in
            # os.open already covers a new file, and a permissions
            # failure must not stop the run.
            with contextlib.suppress(OSError):
                os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf8") as outfile:
            fd = -1  # ownership moved to the file object
            json.dump(payload, outfile)
    finally:
        if fd >= 0:
            os.close(fd)
