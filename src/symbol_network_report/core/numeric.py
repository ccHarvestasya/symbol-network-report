"""精度を失わない整数・有理数・十進近似値のcodec（取得設計7.1、保存設計2.2、参照設計3.3）。

数値の集計・比較はPythonの `int`・`Fraction`・`Decimal` で行い、`float` やSQLの数値変換を介さない。
"""

import re
from decimal import ROUND_HALF_EVEN, Context, Decimal, InvalidOperation
from fractions import Fraction

U8_MAX = 2**8 - 1
U16_MAX = 2**16 - 1
U32_MAX = 2**32 - 1
U64_MAX = 2**64 - 1
I64_MIN = -(2**63)
I64_MAX = 2**63 - 1

# 正の高さ・Symbol時刻・UTCミリ秒の範囲（取得設計7.1）。
HEIGHT_MIN = 1
HEIGHT_MAX = I64_MAX

DECIMAL_APPROX_PRECISION = 50
DECIMAL_APPROX_ROUNDING = ROUND_HALF_EVEN

_UNSIGNED_TEXT = re.compile(r"0|[1-9][0-9]*")
_SIGNED_TEXT = re.compile(r"0|-?[1-9][0-9]*")
_DECIMAL_TEXT = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]*[1-9])?")
# Pythonの整数文字列変換上限（4300桁）より十分小さい長さで打ち切る。
_MAX_INTEGER_TEXT_LENGTH = 4000


class NumericCodecError(ValueError):
    """型・範囲・正準形に違反した数値。メッセージに入力値を含めない。"""


def require_int(value: object, minimum: int | None = None, maximum: int | None = None) -> int:
    """`bool` を除く厳密な `int` で、指定範囲（両端含む）に収まることを確認する。"""
    if type(value) is not int:
        raise NumericCodecError("integer_required")
    if minimum is not None and value < minimum:
        raise NumericCodecError("integer_out_of_range")
    if maximum is not None and value > maximum:
        raise NumericCodecError("integer_out_of_range")
    return value


def require_u64(value: object) -> int:
    return require_int(value, 0, U64_MAX)


def require_i64(value: object) -> int:
    return require_int(value, I64_MIN, I64_MAX)


def require_height(value: object) -> int:
    return require_int(value, HEIGHT_MIN, HEIGHT_MAX)


def restore_unsigned(value: object, bits: int) -> int:
    """符号付き `bits` 幅のビットパターンから符号なし整数を復元する。

    BSON int64/int32で保存された符号なし項目専用。高さ・時刻・件数には使わない（取得設計7.1）。
    """
    if bits not in (8, 16, 32, 64):
        raise ValueError("unsupported bit width")
    signed = require_int(value, -(2 ** (bits - 1)), 2 ** (bits - 1) - 1)
    return signed + 2**bits if signed < 0 else signed


def encode_unsigned(value: object, maximum: int | None = U64_MAX) -> str:
    """非負整数を正準十進文字列へ変換する。`maximum=None` は任意精度の合計値に使う。"""
    return str(require_int(value, 0, maximum))


def decode_unsigned(text: object, maximum: int | None = U64_MAX) -> int:
    """正準十進文字列を非負整数へ戻す。先頭0・符号・空白・非ASCII数字は拒否する。"""
    value = _decode_integer_text(text, _UNSIGNED_TEXT)
    if maximum is not None and value > maximum:
        raise NumericCodecError("integer_out_of_range")
    return value


def encode_signed(value: object) -> str:
    """任意精度の符号付き整数を正準十進文字列へ変換する（`-0` は生じない）。"""
    return str(require_int(value))


def decode_signed(text: object) -> int:
    """正準十進文字列（負は先頭 `-`、`-0` 禁止）を符号付き整数へ戻す。"""
    return _decode_integer_text(text, _SIGNED_TEXT)


def _decode_integer_text(text: object, pattern: re.Pattern[str]) -> int:
    if type(text) is not str:
        raise NumericCodecError("decimal_text_required")
    if len(text) > _MAX_INTEGER_TEXT_LENGTH or not pattern.fullmatch(text):
        raise NumericCodecError("non_canonical_decimal_text")
    return int(text)


def encode_rational(value: object) -> dict[str, str]:
    """有理数を既約・分母正の `{numerator, denominator}` 十進文字列へ変換する（0は0/1）。"""
    if type(value) is not Fraction:
        raise NumericCodecError("fraction_required")
    return {"numerator": str(value.numerator), "denominator": str(value.denominator)}


def decode_rational(numerator: object, denominator: object) -> Fraction:
    """既約・分母正の十進文字列の組を `Fraction` へ戻す。非正準な組は拒否する。"""
    num = decode_signed(numerator)
    den = decode_unsigned(denominator, maximum=None)
    if den == 0:
        raise NumericCodecError("zero_denominator")
    value = Fraction(num, den)
    if value.numerator != num or value.denominator != den:
        raise NumericCodecError("non_canonical_rational")
    return value


def encode_decimal_approx(value: object) -> str:
    """非有理数の近似値を有効50桁・偶数丸めの正準十進文字列へ変換する（参照設計3.3）。

    指数表記・末尾0・`-0` を含まない固定小数点表記とする。
    """
    if type(value) is not Decimal:
        raise NumericCodecError("decimal_required")
    if not value.is_finite():
        raise NumericCodecError("non_finite_decimal")
    context = Context(prec=DECIMAL_APPROX_PRECISION, rounding=DECIMAL_APPROX_ROUNDING)
    rounded = context.plus(value)
    text = format(rounded, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("-0", ""):
        text = "0"
    return text


def decode_decimal_approx(text: object) -> Decimal:
    """正準十進近似文字列を `Decimal` へ戻す。有効50桁を超える表現は拒否する。"""
    if type(text) is not str or len(text) > _MAX_INTEGER_TEXT_LENGTH:
        raise NumericCodecError("decimal_text_required")
    if not _DECIMAL_TEXT.fullmatch(text) or text == "-0":
        raise NumericCodecError("non_canonical_decimal_text")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise NumericCodecError("non_canonical_decimal_text") from None
    if encode_decimal_approx(value) != text:
        raise NumericCodecError("non_canonical_decimal_text")
    return value


def encode_bool(value: object) -> int | None:
    """真偽値をSQLiteの0/1へ変換する。未確認の `None` はNULLのまま保持する。"""
    if value is None:
        return None
    if type(value) is not bool:
        raise NumericCodecError("bool_required")
    return int(value)


def decode_bool(value: object) -> bool | None:
    """SQLiteの0/1/NULLを真偽値へ戻す。0/1以外は拒否する。"""
    if value is None:
        return None
    if type(value) is not int or value not in (0, 1):
        raise NumericCodecError("non_canonical_bool")
    return value == 1
