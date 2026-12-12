import hashlib

import pytest

from symbol_network_report.core.identifiers import (
    ChainIdentity,
    IdentifierError,
    NetworkIdentifier,
    compute_generation_id,
    decode_hex,
    encode_hex,
    new_uuid,
    require_address,
    require_uuid,
)

NEMESIS = bytes(range(32))
SEED = bytes(range(32, 64))


def test_network_identifiers_match_protocol_values():
    """MainnetとTestnetの識別子が0x68/0x98であること。"""
    assert NetworkIdentifier.MAINNET == 0x68
    assert NetworkIdentifier.TESTNET == 0x98
    assert NetworkIdentifier.from_name("testnet") is NetworkIdentifier.TESTNET
    assert NetworkIdentifier.from_value(0x68).config_name == "mainnet"


@pytest.mark.parametrize("value", ["Mainnet", "private", 0x68, None])
def test_unknown_network_name_rejected(value):
    """未知・大文字違いのnetwork名を拒否すること。"""
    with pytest.raises(IdentifierError):
        NetworkIdentifier.from_name(value)


def test_unknown_network_value_rejected():
    """0x68/0x98以外とboolを拒否すること。"""
    for value in (0x90, True, "104"):
        with pytest.raises(IdentifierError):
            NetworkIdentifier.from_value(value)


def test_generation_id_is_sha256_of_network_and_nemesis():
    """世代IDがSHA-256(network 1byte || nemesis hash)であること。"""
    expected = hashlib.sha256(b"\x68" + NEMESIS).digest()
    assert compute_generation_id(NetworkIdentifier.MAINNET, NEMESIS) == expected


def test_generation_id_separates_networks():
    """同じnemesis hashでもnetworkが異なれば別の世代IDになること。"""
    assert compute_generation_id(NetworkIdentifier.MAINNET, NEMESIS) != compute_generation_id(
        NetworkIdentifier.TESTNET, NEMESIS
    )


def test_generation_id_rejects_plain_int_network_and_bad_hash():
    """network列挙以外と32バイト以外のhashを拒否すること。"""
    with pytest.raises(IdentifierError):
        compute_generation_id(0x68, NEMESIS)  # type: ignore[arg-type]
    for value in (NEMESIS[:31], bytearray(NEMESIS), NEMESIS.hex()):
        with pytest.raises(IdentifierError):
            compute_generation_id(NetworkIdentifier.MAINNET, value)  # type: ignore[arg-type]


def test_chain_identity_excludes_seed_and_checks_consistency():
    """seedは世代IDに含まれず、不一致の世代IDを持つ識別情報は作れないこと。"""
    identity = ChainIdentity.create(NetworkIdentifier.TESTNET, NEMESIS, SEED)
    other_seed = ChainIdentity.create(NetworkIdentifier.TESTNET, NEMESIS, bytes(32))
    assert identity.generation_id == other_seed.generation_id
    with pytest.raises(IdentifierError):
        ChainIdentity(NetworkIdentifier.MAINNET, NEMESIS, SEED, identity.generation_id)


def test_hex_codec_is_lowercase_fixed_length():
    """固定長バイナリは小文字16進で往復し、大文字・長さ違いを拒否すること。"""
    assert decode_hex(encode_hex(NEMESIS, 32), 32) == NEMESIS
    for text in (NEMESIS.hex().upper(), NEMESIS.hex()[:-2], "0x" + NEMESIS.hex()[2:]):
        with pytest.raises(IdentifierError):
            decode_hex(text, 32)


def test_address_requires_24_bytes():
    """アドレスは24バイトのbytesだけを受け付けること。"""
    assert require_address(bytes(24)) == bytes(24)
    with pytest.raises(IdentifierError):
        require_address(bytes(32))


def test_uuid_generation_and_validation():
    """生成したUUIDが正準形で、大文字や非v4を拒否すること。"""
    value = new_uuid()
    assert require_uuid(value) == value
    for text in (value.upper(), "00000000-0000-1000-8000-000000000000", value + "0"):
        with pytest.raises(IdentifierError):
            require_uuid(text)
