import base64
import hashlib
import json
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest import TestCase, mock

import srp._pysrp as pysrp

import pyicloud_ipd.base as pyicloud_base
from pyicloud_ipd.base import PyiCloudService


def _sha256(*parts: bytes) -> bytes:
    h = hashlib.sha256()
    for part in parts:
        h.update(part)
    return h.digest()


def _int_from_bytes(data: bytes) -> int:
    return int.from_bytes(data, "big")


def _int_to_bytes(value: int, length: int | None = None) -> bytes:
    if length is None:
        length = max(1, (value.bit_length() + 7) // 8)
    return value.to_bytes(length, "big")


def _expected_srp_proofs(
    username: str,
    input_text: str,
    protocol: str,
    salt: bytes,
    iterations: int,
    a_bytes: bytes,
    server_b_priv: int,
) -> tuple[bytes, bytes, bytes]:
    """Compute server public B and expected (M1, M2) per Apple's RFC 5054 SRP-6a flow."""
    n_val, g_val = pysrp.get_ng(pysrp.NG_2048, None, None)
    n_len = len(_int_to_bytes(n_val))

    initial_hash = hashlib.sha256(input_text.encode())
    kdf_input = initial_hash.hexdigest().encode() if protocol == "s2k_fo" else initial_hash.digest()
    derived_bytes = hashlib.pbkdf2_hmac("sha256", kdf_input, salt, iterations, 32)

    # RFC 5054 with no_username_in_x: x = H(salt | H(":" | derived_bytes)) using raw salt bytes
    x_val = _int_from_bytes(_sha256(salt, _sha256(b":" + derived_bytes)))
    v_val = pow(g_val, x_val, n_val)
    k_val = _int_from_bytes(_sha256(_int_to_bytes(n_val, n_len), _int_to_bytes(g_val, n_len)))

    b_pub = (k_val * v_val + pow(g_val, server_b_priv, n_val)) % n_val
    b_bytes = _int_to_bytes(b_pub, n_len)

    a_pub = _int_from_bytes(a_bytes)
    u_val = _int_from_bytes(_sha256(_int_to_bytes(a_pub, n_len), _int_to_bytes(b_pub, n_len)))
    s_val = pow(a_pub * pow(v_val, u_val, n_val), server_b_priv, n_val)
    k_session = _sha256(_int_to_bytes(s_val))

    hn_xor_hg = bytes(
        x ^ y
        for x, y in zip(
            _sha256(_int_to_bytes(n_val)), _sha256(_int_to_bytes(g_val, n_len)), strict=True
        )
    )
    m1 = _sha256(
        hn_xor_hg,
        _sha256(username.encode()),
        salt,
        _int_to_bytes(a_pub),
        _int_to_bytes(b_pub),
        k_session,
    )
    m2 = _sha256(_int_to_bytes(a_pub), m1, k_session)
    return b_bytes, m1, m2


class SrpLeadingZeroSaltTestCase(TestCase):
    """SRP sign-in must preserve leading 0x00 bytes in the salt (#1583)."""

    def test_uses_pure_python_srp_backend(self) -> None:
        # srp._ctsrp converts salt through an OpenSSL BIGNUM, dropping leading 0x00 bytes.
        self.assertIs(pyicloud_base.srp, pysrp)  # type: ignore[attr-defined]

    def test_authenticate_srp_preserves_leading_zero_salt_bytes(self) -> None:
        username = "jdoe@example.com"
        input_text = "correct-horse-battery-staple"
        iterations = 1000
        server_b_priv = 0x123456789ABCDEF0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF0

        cases = [
            ("s2k", b"\x07" + b"\x11" * 15),
            ("s2k", b"\x00" + b"\x11" * 15),
            ("s2k", b"\x00\x00" + b"\x22" * 14),
            ("s2k_fo", b"\x00" + b"\x33" * 15),
        ]

        for protocol, salt in cases:
            with self.subTest(protocol=protocol, salt_prefix=salt[:2].hex()):
                expected: dict[str, bytes] = {}
                received: dict[str, bytes] = {}

                def fake_post(
                    url: str,
                    *,
                    _protocol: str = protocol,
                    _salt: bytes = salt,
                    _expected: dict[str, bytes] = expected,
                    _received: dict[str, bytes] = received,
                    **kwargs: Any,
                ) -> mock.Mock:
                    payload = json.loads(kwargs["data"])
                    if url.endswith("/signin/init"):
                        a_bytes = base64.b64decode(payload["a"])
                        b_bytes, exp_m1, exp_m2 = _expected_srp_proofs(
                            username=username,
                            input_text=input_text,
                            protocol=_protocol,
                            salt=_salt,
                            iterations=iterations,
                            a_bytes=a_bytes,
                            server_b_priv=server_b_priv,
                        )
                        _expected["m1"] = exp_m1
                        _expected["m2"] = exp_m2
                        body = json.dumps(
                            {
                                "iteration": iterations,
                                "salt": base64.b64encode(_salt).decode(),
                                "protocol": _protocol,
                                "b": base64.b64encode(b_bytes).decode(),
                                "c": "challenge-token",
                            }
                        )
                        response = mock.Mock(status_code=200, ok=True, text=body)
                        response.json.side_effect = lambda: json.loads(body)
                        return response

                    if url.endswith("/signin/complete"):
                        _received["m1"] = base64.b64decode(payload["m1"])
                        _received["m2"] = base64.b64decode(payload["m2"])
                        if (
                            _received["m1"] == _expected["m1"]
                            and _received["m2"] == _expected["m2"]
                        ):
                            return mock.Mock(status_code=200, ok=True, text="{}")
                        err = json.dumps(
                            {
                                "serviceErrors": [
                                    {
                                        "code": "-20101",
                                        "message": "Check the account information you entered and try again.",
                                    }
                                ]
                            }
                        )
                        return mock.Mock(status_code=401, ok=False, text=err)

                    raise AssertionError(f"Unexpected URL: {url}")

                service = SimpleNamespace(
                    apple_id=username,
                    AUTH_ENDPOINT="https://idmsa.apple.com/appleauth/auth",
                    AUTH_ROOT_ENDPOINT="https://idmsa.apple.com",
                    response_observer=None,
                    use_rules=lambda rules: nullcontext(rules),
                    _get_auth_headers=lambda overrides=None: dict(overrides or {}),
                    session=mock.Mock(**{"post.side_effect": fake_post}),
                    session_data={},
                )

                PyiCloudService._authenticate_srp(service, input_text)  # type: ignore[arg-type]
                self.assertEqual(received["m1"], expected["m1"])
                self.assertEqual(received["m2"], expected["m2"])
