"""Masking that applies to every recorded sign-in request, whichever rules the request sets itself"""

import re
from typing import Any, List, Mapping
from urllib.parse import quote

from foundation.core import constant
from foundation.json import Rule, re_compile_ignorecase
from foundation.string import obfuscate

# A checksum of something short or guessable (a code, a phone number) can be reversed, so
# nothing of it is kept
_HIDDEN = "OBFUSCATED"
_hide = constant(_HIDDEN)

ALWAYS_MASKED_RULES: List[Rule] = [
    (re_compile_ignorecase(r"\.content\.(.*\.)?securityCode\.code$"), _hide),
    (re_compile_ignorecase(r"\.content\.(.*\.)?verificationCode$"), _hide),
    (re_compile_ignorecase(r"\.content\.(.*\.)?password$"), _hide),
    (re_compile_ignorecase(r"\.content\.(.*\.)?appleIdAliases\."), _hide),
    (re_compile_ignorecase(r"\.content\.(.*\.)?(dsid|deviceName|keyNames\..*)$"), _hide),
    (re_compile_ignorecase(r"^(request|response)\.cookies\.(?!(dslang|site)$)."), obfuscate),
    (re_compile_ignorecase(r"\.content\.(.*\.)?[^.]*tokens?(\.|$)"), obfuscate),
    (
        re_compile_ignorecase(
            r"\.content\.(.*\.)?(keyHandles\..*|allowedCredentials\..*|challenge|credentialID"
            r"|userHandle|signatureData|authenticatorData|clientData)$"
        ),
        obfuscate,
    ),
]

# The @ can be escaped: %40 (or %2540) in a URL, &#64; in HTML, a @ escape in JSON inside
# HTML. The lookbehind keeps a long text without an address from being searched from every
# character.
_EMAIL = re.compile(
    r"(?<![\w.+%-])[\w.+%-]+(?:@|%(?:25)*40|&#64;|\\u0040)[\w-]+(?:\.[\w-]+)+", re.IGNORECASE
)
_URL_SECRETS = re.compile(r"([?&](?:dsid|clientId|[\w-]*token)=)[^&#\s\"']+", re.IGNORECASE)


def _apple_id_pattern(apple_id: str) -> str:
    digits = re.sub(r"[\s+()-]", "", apple_id)
    if digits.isdigit() and len(digits) >= 7:
        # a phone number, with or without its +
        return rf"(?:\+|%(?:25)*2B)?{digits}(?!\d)"
    spellings = "|".join(re.escape(spelling) for spelling in (apple_id, quote(apple_id, safe="")))
    return rf"(?<!\w)(?:{spellings})(?!\w)"


def mask_identity(value: Any, apple_id: str) -> Any:
    """Masks the Apple ID, e-mail addresses, and account IDs and tokens in URLs, wherever they
    are in the text"""
    apple_id_pattern = re.compile(_apple_id_pattern(apple_id), re.IGNORECASE) if apple_id else None

    def mask(item: Any) -> Any:
        if isinstance(item, str):
            masked = apple_id_pattern.sub(_HIDDEN, item) if apple_id_pattern else item
            masked = _EMAIL.sub(_HIDDEN, masked)
            return _URL_SECRETS.sub(rf"\g<1>{_HIDDEN}", masked)
        if isinstance(item, Mapping):
            return {key: mask(part) for key, part in item.items()}
        if isinstance(item, (list, tuple)):
            return [mask(part) for part in item]
        return item

    return mask(value)
