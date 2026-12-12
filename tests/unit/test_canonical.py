import hashlib
import unicodedata
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

import pytest

from symbol_network_report.core.canonical import (
    CanonicalContent,
    CanonicalEncodingError,
    DigestCollisionError,
    canonical_json,
    domain_digest,
)


def test_canonical_json_orders_keys_and_has_no_whitespace():
    """キーをコードポイント順に並べ、空白を入れないこと。"""
    assert canonical_json({"b": 1, "a": [True, None], "é": "x"}) == (
        '{"a":[true,null],"b":"1","é":"x"}'.encode()
    )


def test_canonical_json_typed_encodings():
    """整数は十進文字列、bytesは小文字hex、有理数は分子分母になること。"""
    assert canonical_json([2**64, b"\xab\x01", Fraction(1, 3)]) == (
        b'["18446744073709551616","ab01",{"denominator":"3","numerator":"1"}]'
    )


@pytest.mark.parametrize(
    "value", [1.5, float("nan"), Decimal("1"), {1: "a"}, {b"k": 1}, {1, 2}, bytearray(b"a")]
)
def test_canonical_json_rejects_ambiguous_values(value):
    """浮動小数・Decimal・非文字列キー・集合・bytearrayを拒否すること。"""
    with pytest.raises(CanonicalEncodingError):
        canonical_json(value)


def test_canonical_json_does_not_normalize_unicode():
    """意味を変え得るUnicode正規化を行わず、NFCとNFDを区別すること。"""
    text = "が"
    assert canonical_json(unicodedata.normalize("NFC", text)) != canonical_json(
        unicodedata.normalize("NFD", text)
    )


def test_digest_separates_domain_and_codec_version():
    """同じ値でも領域やcodec版が異なればdigestが異なること。"""
    value = {"k": 1}
    assert domain_digest("config", value) != domain_digest("schema", value)
    assert domain_digest("config", value, 1) != domain_digest("config", value, 2)
    assert domain_digest("config", value) != hashlib.sha256(canonical_json(value)).digest()


def test_digest_is_deterministic_for_equal_content():
    """キーの挿入順が違っても同じ内容なら同じdigestになること。"""
    assert domain_digest("config", {"a": 1, "b": 2}) == domain_digest("config", {"b": 2, "a": 1})


def test_unknown_domain_rejected():
    """未登録の領域識別子ではdigestを作らないこと。"""
    with pytest.raises(CanonicalEncodingError):
        domain_digest("unregistered", 1)


def test_digest_collision_is_not_treated_as_identity():
    """digestが一致して正準内容が異なる場合は同一視せず例外にすること。"""
    first = CanonicalContent.create("config", {"a": 1})
    forged = replace(first, canonical=b'{"a":"2"}')
    assert first.same_identity(CanonicalContent.create("config", {"a": 1}))
    assert not first.same_identity(CanonicalContent.create("config", {"a": 2}))
    with pytest.raises(DigestCollisionError):
        first.same_identity(forged)
