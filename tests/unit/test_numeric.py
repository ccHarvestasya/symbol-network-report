from decimal import Decimal
from fractions import Fraction

import pytest

from symbol_network_report.core.numeric import (
    I64_MAX,
    U64_MAX,
    NumericCodecError,
    decode_bool,
    decode_decimal_approx,
    decode_rational,
    decode_signed,
    decode_unsigned,
    encode_bool,
    encode_decimal_approx,
    encode_rational,
    encode_signed,
    encode_unsigned,
    require_height,
    require_i64,
    require_u64,
    restore_unsigned,
)


def test_u64_round_trip_preserves_extremes():
    """U64の0と最大値が正準十進文字列を経由しても失われないこと。"""
    for value in (0, 1, I64_MAX, I64_MAX + 1, U64_MAX):
        assert decode_unsigned(encode_unsigned(value)) == value


def test_u64_rejects_overflow():
    """U64の範囲を超える値は符号化・復号とも拒否されること。"""
    with pytest.raises(NumericCodecError):
        encode_unsigned(U64_MAX + 1)
    with pytest.raises(NumericCodecError):
        decode_unsigned(str(U64_MAX + 1))


def test_arbitrary_precision_sum_beyond_u64():
    """`maximum=None` の任意精度合計は64bitを超えても正確に往復すること。"""
    total = U64_MAX * 1000 + 7
    assert decode_unsigned(encode_unsigned(total, maximum=None), maximum=None) == total


@pytest.mark.parametrize(
    "text",
    ["", "01", "+1", " 1", "1 ", "1.0", "1e3", "-1", "١", "１", "0x10", "1_000", "-0"],
)
def test_unsigned_decode_rejects_non_canonical_text(text):
    """先頭0・符号・空白・小数・指数・非ASCII数字・区切りを暗黙補正せず拒否すること。"""
    with pytest.raises(NumericCodecError):
        decode_unsigned(text)


@pytest.mark.parametrize("text", ["-0", "--1", "-01", "+5", "- 1"])
def test_signed_decode_rejects_non_canonical_text(text):
    """符号付き十進でも `-0`・先頭0・プラス符号を拒否すること。"""
    with pytest.raises(NumericCodecError):
        decode_signed(text)


def test_signed_round_trip():
    """負値を含む任意精度の符号付き差分が往復すること。"""
    for value in (0, -1, 1, -(2**70), 2**70):
        assert decode_signed(encode_signed(value)) == value


@pytest.mark.parametrize("value", [True, False, 1.0, "1", None, Decimal(1)])
def test_integer_encoders_reject_non_int(value):
    """boolや浮動小数・文字列を整数として受け付けないこと。"""
    with pytest.raises(NumericCodecError):
        encode_unsigned(value)
    with pytest.raises(NumericCodecError):
        require_u64(value)


def test_decode_rejects_non_string_input():
    """SQLiteから整数型で返った値をTEXT数値として暗黙変換しないこと。"""
    with pytest.raises(NumericCodecError):
        decode_unsigned(5)


def test_range_helpers():
    """高さ・I64の範囲境界を検査すること。"""
    assert require_height(1) == 1
    assert require_i64(-(2**63)) == -(2**63)
    with pytest.raises(NumericCodecError):
        require_height(0)
    with pytest.raises(NumericCodecError):
        require_i64(2**63)


@pytest.mark.parametrize(
    ("signed", "bits", "expected"),
    [
        (-1, 64, U64_MAX),
        (-(2**63), 64, 2**63),
        (I64_MAX, 64, I64_MAX),
        (0, 64, 0),
        (-1, 32, 2**32 - 1),
        (5, 32, 5),
    ],
)
def test_restore_unsigned_from_signed_pattern(signed, bits, expected):
    """BSONの符号付き表現から符号なし値をビットパターンどおりに復元すること。"""
    assert restore_unsigned(signed, bits) == expected


def test_restore_unsigned_rejects_values_outside_signed_width():
    """元の符号付き幅を超える値は復元せず拒否すること。"""
    with pytest.raises(NumericCodecError):
        restore_unsigned(2**63, 64)
    with pytest.raises(NumericCodecError):
        restore_unsigned(-(2**31) - 1, 32)


def test_rational_codec_is_canonical():
    """有理数は既約・分母正で表し、0は0/1となること。"""
    assert encode_rational(Fraction(2, 4)) == {"numerator": "1", "denominator": "2"}
    assert encode_rational(Fraction(0, 5)) == {"numerator": "0", "denominator": "1"}
    assert encode_rational(Fraction(-3, 6)) == {"numerator": "-1", "denominator": "2"}
    assert decode_rational("-1", "2") == Fraction(-1, 2)


@pytest.mark.parametrize(("num", "den"), [("2", "4"), ("1", "0"), ("1", "-2"), ("0", "5")])
def test_rational_decode_rejects_non_canonical_pairs(num, den):
    """非既約・分母0・負の分母・0/5を拒否すること。"""
    with pytest.raises(NumericCodecError):
        decode_rational(num, den)


def test_decimal_approx_rounds_half_even_to_50_digits():
    """近似値は有効50桁・偶数丸めで、指数表記や末尾0を含まないこと。"""
    value = Decimal("1." + "0" * 48 + "25")  # 51桁目で丸め、偶数側へ
    assert encode_decimal_approx(value) == "1." + "0" * 48 + "2"
    assert encode_decimal_approx(Decimal("1E+5")) == "100000"
    assert encode_decimal_approx(Decimal("2.500")) == "2.5"
    assert encode_decimal_approx(Decimal("-0.000")) == "0"
    assert decode_decimal_approx("-12.5") == Decimal("-12.5")


@pytest.mark.parametrize("text", ["1.50", "1e5", "-0", ".5", "01.5", "1." + "1" * 60])
def test_decimal_approx_decode_rejects_non_canonical(text):
    """末尾0・指数・`-0`・50桁超などの非正準な近似値を拒否すること。"""
    with pytest.raises(NumericCodecError):
        decode_decimal_approx(text)


def test_decimal_approx_rejects_non_finite():
    """非有限値は近似値として符号化しないこと。"""
    for value in (Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(NumericCodecError):
            encode_decimal_approx(value)


def test_bool_codec_distinguishes_false_from_unknown():
    """false(0)と未確認(NULL)を区別し、0/1以外を拒否すること。"""
    assert encode_bool(False) == 0
    assert encode_bool(None) is None
    assert decode_bool(0) is False
    assert decode_bool(None) is None
    with pytest.raises(NumericCodecError):
        encode_bool(0)
    with pytest.raises(NumericCodecError):
        decode_bool(2)
    with pytest.raises(NumericCodecError):
        decode_bool(True)
