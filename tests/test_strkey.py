import base64

import pytest

from orbitgate.strkey import _crc16_xmodem, is_valid_account_id

# Public testnet addresses.
VALID_ADDRESSES = [
    "GDEVGM4UTF7V2VLR2YWTKM2DCBLFZOU446OY6WQUG6HZW5LH7XIR2DVS",
    "GDVT6ILR42GT3SA4QCZ37LRIZI4NFFF27I3JP22XT3JPIRZDRSP2PSAC",
]

VALID = VALID_ADDRESSES[0]


def _mutate_last_char(address: str) -> str:
    replacement = "A" if address[-1] != "A" else "B"
    return address[:-1] + replacement


def _secret_key_shaped(payload: bytes = bytes(range(32))) -> str:
    """Build a correctly checksummed secret-seed StrKey (version 0x90, 'S...')."""
    body = bytes([18 << 3]) + payload
    raw = body + _crc16_xmodem(body).to_bytes(2, "little")
    encoded = base64.b32encode(raw).decode("ascii")
    assert len(encoded) == 56 and encoded.startswith("S")
    return encoded


@pytest.mark.parametrize("address", VALID_ADDRESSES)
def test_valid_addresses_are_accepted(address):
    assert is_valid_account_id(address) is True


def test_checksum_mutation_is_rejected():
    assert is_valid_account_id(_mutate_last_char(VALID)) is False


def test_lowercase_version_is_rejected():
    assert is_valid_account_id("g" + VALID[1:]) is False


def test_fully_lowercase_is_rejected():
    assert is_valid_account_id(VALID.lower()) is False


def test_55_chars_is_rejected():
    assert is_valid_account_id(VALID[:-1]) is False


def test_57_chars_is_rejected():
    assert is_valid_account_id(VALID + "A") is False


def test_empty_string_is_rejected():
    assert is_valid_account_id("") is False


@pytest.mark.parametrize("bad_char", ["1", "0"])
def test_chars_outside_base32_alphabet_are_rejected(bad_char):
    address = VALID[:10] + bad_char + VALID[11:]
    assert len(address) == 56
    assert is_valid_account_id(address) is False


def test_secret_key_shaped_string_is_rejected():
    secret = _secret_key_shaped()
    assert is_valid_account_id(secret) is False


def test_secret_key_shape_fails_only_on_version():
    # The helper's string is a correctly checksummed secret seed, so the
    # version byte is the only thing that should make it invalid.
    secret = _secret_key_shaped()
    raw = base64.b32decode(secret)
    assert raw[-2:] == _crc16_xmodem(raw[:-2]).to_bytes(2, "little")
    assert raw[0] != 0x30


@pytest.mark.parametrize(
    "value", [None, 123, b"GDEVGM4UTF7V2VLR2YWTKM2DCBLFZOU446OY6WQUG6HZW5LH7XIR2DVS", ["G"]]
)
def test_non_str_input_returns_false_without_raising(value):
    assert is_valid_account_id(value) is False


def test_crc16_xmodem_known_vector():
    # Standard CRC-16/XMODEM check value for "123456789".
    assert _crc16_xmodem(b"123456789") == 0x31C3


def test_cross_check_with_stellar_sdk():
    stellar_sdk = pytest.importorskip("stellar_sdk")
    for address in VALID_ADDRESSES:
        assert stellar_sdk.StrKey.is_valid_ed25519_public_key(address) is True
        assert is_valid_account_id(address) is True
