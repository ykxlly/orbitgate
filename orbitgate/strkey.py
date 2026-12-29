"""Dependency-free validation of Stellar account IDs (StrKey, ed25519 public keys).

Why this module exists: OrbitGate checks every payment destination before a
proposal reaches the approval queue. A typo in an address (or a secret key
pasted by mistake) must be rejected locally, without pulling in the full
Stellar SDK just to answer a yes/no question. Only the standard library is
used here.

A Stellar account ID ("G...") is encoded as:

    base32 (RFC 4648 alphabet, no padding) of 35 raw bytes:
        1 byte   version (0x30 for ed25519 public keys, so it starts with 'G')
        32 bytes ed25519 public key
        2 bytes  CRC16-XModem checksum of version+payload, little-endian

35 bytes is 280 bits, which is exactly 56 base32 characters, so no padding
is ever needed. Any input that does not fit that shape returns False.
"""

from __future__ import annotations

import base64
import binascii

_ACCOUNT_ID_LENGTH = 56
_RAW_LENGTH = 35
_VERSION_BYTE_ACCOUNT_ID = 0x30  # encodes to a leading 'G'
_BASE32_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")


def _crc16_xmodem(data: bytes) -> int:
    """CRC-16/XMODEM: polynomial 0x1021, initial value 0, no reflection."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def is_valid_account_id(address: str) -> bool:
    """Return True only if ``address`` is a well-formed Stellar account ID.

    Never raises: non-string input, wrong length, lowercase or otherwise
    non-alphabet characters, a wrong version byte (e.g. secret keys starting
    with 'S'), and checksum mismatches all return False.
    """
    if not isinstance(address, str):
        return False
    if len(address) != _ACCOUNT_ID_LENGTH:
        return False
    if not _BASE32_ALPHABET.issuperset(address):
        return False

    try:
        raw = base64.b32decode(address)
    except (ValueError, binascii.Error):
        return False
    if len(raw) != _RAW_LENGTH:
        return False

    version, body, checksum = raw[0], raw[:-2], raw[-2:]
    if version != _VERSION_BYTE_ACCOUNT_ID:
        return False
    expected = _crc16_xmodem(body)
    return checksum == expected.to_bytes(2, "little")
