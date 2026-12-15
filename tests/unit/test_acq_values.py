"""BSON・JSON・設定文字列の型変換とアドレス処理（P02-06/P02-07、取得設計5.4/7.1）。"""

import hashlib

import pytest
from bson import Binary, Int64, ObjectId

from symbol_network_report.acquisition import bson_values as bv
from symbol_network_report.acquisition import json_values as jv
from symbol_network_report.acquisition.addresses import (
    _ripemd160_fallback,
    alias_namespace_id,
    derive_address,
    is_mosaic_alias,
    is_valid_address,
    ripemd160,
)
from symbol_network_report.acquisition.fields import FieldError, Fields
from symbol_network_report.core.identifiers import NetworkIdentifier


def code_of(convert, value) -> str:
    with pytest.raises(FieldError) as error:
        convert(value)
    return error.value.code


def test_bson_integer_widths_are_distinguished():
    assert bv.u64(Int64(-1)) == 2**64 - 1
    assert bv.u32(-1) == 2**32 - 1
    assert code_of(bv.u64, 5) == "invalid_type"  # int32はlongとして受け付けない
    assert code_of(bv.u32, Int64(5)) == "invalid_type"
    assert code_of(bv.u32, True) == "invalid_type"
    assert code_of(bv.u64, 1.0) == "invalid_type"
    assert code_of(bv.u64, "5") == "invalid_type"
    assert code_of(bv.int32, 2**31) == "invalid_range"


def test_heights_and_counts_are_not_unsigned_restored():
    assert bv.height(Int64(2**63 - 1)) == 2**63 - 1
    assert code_of(bv.height, Int64(-1)) == "invalid_range"
    assert code_of(bv.height, Int64(0)) == "invalid_range"
    assert code_of(bv.timestamp, Int64(-5)) == "invalid_range"
    assert code_of(bv.nonnegative_i32, -1) == "invalid_range"
    assert code_of(bv.positive_i32, 0) == "invalid_range"


def test_binary_subtypes_and_lengths():
    assert bv.hash32(b"\x01" * 32) == b"\x01" * 32
    assert bv.hash32(Binary(b"\x01" * 32, 0)) == b"\x01" * 32
    assert code_of(bv.hash32, Binary(b"\x01" * 32, 4)) == "invalid_binary"
    assert code_of(bv.hash32, b"\x01" * 31) == "invalid_binary"
    assert code_of(bv.address24, bytearray(24)) == "invalid_binary"
    assert code_of(bv.object_id, "5f" * 12) == "invalid_type"
    assert isinstance(bv.object_id(ObjectId()), ObjectId)


def test_fields_record_missing_null_and_invalid():
    fields = Fields({"block": {"height": None, "size": "x"}, "meta": 3})
    assert fields.get("block.height", bv.height) is None
    assert fields.get("block.size", bv.positive_i32) is None
    assert fields.get("block.type", bv.u16_code) is None
    assert fields.get("meta.hash", bv.hash32) is None
    assert [(i.field, i.code) for i in fields.issues] == [
        ("block.height", "field_null"),
        ("block.size", "invalid_type"),
        ("block.type", "field_missing"),
        ("meta.hash", "invalid_structure"),
    ]
    with pytest.raises(ValueError):
        Fields({}).note("unregistered.path", "field_missing")


def test_rest_numbers_are_strict():
    assert jv.rest_height("123") == 123
    assert jv.rest_height(123) == 123
    for value in ("0123", "+1", " 1", "1e3", "1.0", "", "１"):
        assert code_of(jv.rest_height, value) == "invalid_type"
    assert code_of(jv.rest_height, "0") == "invalid_range"
    assert code_of(jv.rest_height, True) == "invalid_type"
    assert code_of(jv.rest_u64, str(2**64)) == "invalid_range"
    assert code_of(jv.u32, 1.0) == "invalid_type"
    assert jv.hex32("ab" * 32) == jv.hex32("AB" * 32)
    assert code_of(jv.hex32, "ab" * 31) == "invalid_binary"


def test_setting_strings():
    decimal = jv.setting_decimal(1)
    assert decimal("6'000") == 6000
    assert decimal("6000") == 6000
    for value in ("6'00", "60'00", "'600", "6 000", "-1", "1.5", "0"):
        with pytest.raises(FieldError):
            decimal(value)
    hexa = jv.setting_hex(1)
    assert hexa("0x72C0'212E'67A0'8BCE") == 0x72C0212E67A08BCE
    assert hexa("0x6BED913FA20223F8") == 0x6BED913FA20223F8
    for value in ("72C0", "0x72C0'212", "0x", "0x1'2345'6789'ABCD'EF01"):
        with pytest.raises(FieldError):
            hexa(value)
    seconds = jv.setting_seconds()
    assert seconds("1615853185s") == 1615853185
    assert seconds("0s") == 0
    for value in ("30", "30ms", "1m", "30 s", ""):
        with pytest.raises(FieldError):
            seconds(value)
    assert jv.setting_bool("true") is True and jv.setting_bool(False) is False
    for value in ("True", "1", 1, None):
        with pytest.raises(FieldError):
            jv.setting_bool(value)


def test_ripemd160_matches_reference_vectors():
    vectors = {
        b"": "9c1185a5c5e9fc54612808977ee8f548b2258d31",
        b"abc": "8eb208f7e05d987a9b044a8e98c6b087f15a0bfc",
        b"a" * 1000: "aa69deee9a8922e92f8105e007f76110f381e9cf",
    }
    for data, digest in vectors.items():
        assert _ripemd160_fallback(data).hex() == digest
        assert ripemd160(data).hex() == digest


def test_address_derivation_checksum_and_alias():
    network = NetworkIdentifier.TESTNET
    key = hashlib.sha256(b"key").digest()
    address = derive_address(key, network)
    assert len(address) == 24 and address[0] == 0x98
    assert is_valid_address(address, network)
    assert not is_valid_address(address, NetworkIdentifier.MAINNET)
    broken = address[:-1] + bytes([address[-1] ^ 1])
    assert not is_valid_address(broken, network)
    alias = bytes([0x99]) + (0xE74B99BA41F4AFEE).to_bytes(8, "little") + bytes(15)
    assert alias_namespace_id(alias, network) == 0xE74B99BA41F4AFEE
    assert alias_namespace_id(alias[:-1] + b"\x01", network) is None
    assert alias_namespace_id(address, network) is None
    assert is_mosaic_alias(0xE74B99BA41F4AFEE) and not is_mosaic_alias(0x72C0212E67A08BCE)
