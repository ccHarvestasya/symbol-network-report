"""BSON値の厳密な型変換（取得設計4.2/7.1）。

BSON int64はPyMongoの `Int64`、int32は厳密な `int` として区別し、元の符号付き幅を検査する。
符号なし対象（U64/U32）に限り負の値を `v + 2**bits` へ復元し、高さ・時刻・件数には適用しない。
浮動小数・数値文字列・boolを整数として受け付けない。generic binaryは `bytes` とsubtype 0の
`Binary` のみ許可する。
"""

from collections.abc import Callable

from bson import Binary, Int64, ObjectId

from ..core.numeric import I64_MAX, U8_MAX, U16_MAX, restore_unsigned
from .fields import FieldError

I32_MIN = -(2**31)
I32_MAX = 2**31 - 1


# ---- 値の変換 ---------------------------------------------------------------------------------


def int64(value: object) -> int:
    if type(value) is not Int64:
        raise FieldError("invalid_type")
    return int(value)


def int32(value: object) -> int:
    if type(value) is not int:
        raise FieldError("invalid_type")
    if not I32_MIN <= value <= I32_MAX:
        raise FieldError("invalid_range")
    return value


def u64(value: object) -> int:
    """BSON longの符号なし64bit復元（金額・ID・Difficulty等）。"""
    return restore_unsigned(int64(value), 64)


def u32(value: object) -> int:
    """BSON intの符号なし32bit復元（feeMultiplier・epoch/point・Receipt Source・nonce）。"""
    return restore_unsigned(int32(value), 32)


def height(value: object) -> int:
    """BSON longの正の高さ（1..2^63-1）。符号なし復元を行わない。"""
    number = int64(value)
    if not 1 <= number <= I64_MAX:
        raise FieldError("invalid_range")
    return number


def timestamp(value: object) -> int:
    """BSON longのSymbol時刻（0..2^63-1）。"""
    number = int64(value)
    if number < 0:
        raise FieldError("invalid_range")
    return number


def nonnegative_i32(value: object) -> int:
    number = int32(value)
    if number < 0:
        raise FieldError("invalid_range")
    return number


def positive_i32(value: object) -> int:
    number = int32(value)
    if number < 1:
        raise FieldError("invalid_range")
    return number


def u8_code(value: object) -> int:
    number = int32(value)
    if not 0 <= number <= U8_MAX:
        raise FieldError("invalid_range")
    return number


def u16_code(value: object) -> int:
    number = int32(value)
    if not 0 <= number <= U16_MAX:
        raise FieldError("invalid_range")
    return number


def positive_u8(value: object) -> int:
    number = u8_code(value)
    if number < 1:
        raise FieldError("invalid_range")
    return number


def binary(value: object) -> bytes:
    """generic binary（subtype 0）を任意長の `bytes` として返す。"""
    if type(value) is Binary:
        if value.subtype != 0:
            raise FieldError("invalid_binary")
        return bytes(value)
    if type(value) is not bytes:
        raise FieldError("invalid_binary")
    return value


def fixed_binary(length: int) -> Callable[[object], bytes]:
    def convert(value: object) -> bytes:
        data = binary(value)
        if len(data) != length:
            raise FieldError("invalid_binary")
        return data

    return convert


hash32 = fixed_binary(32)
key32 = fixed_binary(32)
address24 = fixed_binary(24)


def object_id(value: object) -> ObjectId:
    if type(value) is not ObjectId:
        raise FieldError("invalid_type")
    return value


def choice(values: frozenset[int]) -> Callable[[object], int]:
    def convert(value: object) -> int:
        number = int32(value)
        if number not in values:
            raise FieldError("invalid_range")
        return number

    return convert
