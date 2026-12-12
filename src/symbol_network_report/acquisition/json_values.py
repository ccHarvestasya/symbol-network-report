"""REST・Nodewatch・ネットワーク設定文字列の厳密な型変換（取得設計6.2/6.3/7.1）。

符号・空白・指数・小数・区切り誤り・未知単位を暗黙補正しない。boolを整数として受け付けない。
"""

import re
from collections.abc import Callable

from ..core.numeric import HEIGHT_MAX, I64_MAX, U32_MAX, U64_MAX
from .fields import FieldError

_CANONICAL_DECIMAL = re.compile(r"0|[1-9][0-9]{0,19}")
_HEX64 = re.compile(r"[0-9A-Fa-f]{64}")
_SETTING_DECIMAL = re.compile(r"[0-9]{1,20}|[0-9]{1,3}(?:'[0-9]{3})+")
_SETTING_HEX = re.compile(r"0x(?:[0-9A-Fa-f]{1,16}|[0-9A-Fa-f]{1,4}(?:'[0-9A-Fa-f]{4})+)")
_VERSION_TEXT = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}")
MAX_TEXT_LENGTH = 2048


def json_int(minimum: int, maximum: int) -> Callable[[object], int]:
    """厳密なJSON整数（bool・float・文字列を拒否）。"""

    def convert(value: object) -> int:
        if type(value) is not int:
            raise FieldError("invalid_type")
        if not minimum <= value <= maximum:
            raise FieldError("invalid_range")
        return value

    return convert


u8 = json_int(0, 255)
u32 = json_int(0, U32_MAX)


def _decimal_or_int(value: object) -> int:
    if type(value) is int:
        return value
    if type(value) is str:
        if not value.isascii() or not _CANONICAL_DECIMAL.fullmatch(value):
            raise FieldError("invalid_type")
        return int(value)
    raise FieldError("invalid_type")


def rest_unsigned(minimum: int, maximum: int) -> Callable[[object], int]:
    """JSON整数または正準ASCII十進文字列（1〜20桁）。"""

    def convert(value: object) -> int:
        number = _decimal_or_int(value)
        if not minimum <= number <= maximum:
            raise FieldError("invalid_range")
        return number

    return convert


rest_height = rest_unsigned(1, HEIGHT_MAX)
rest_timestamp = rest_unsigned(0, I64_MAX)
rest_u64 = rest_unsigned(0, U64_MAX)


def hex32(value: object) -> bytes:
    """64桁16進文字列（大文字・小文字可）を32バイトへ。"""
    if type(value) is not str:
        raise FieldError("invalid_type")
    if not value.isascii() or not _HEX64.fullmatch(value):
        raise FieldError("invalid_binary")
    return bytes.fromhex(value)


def mosaic_id_hex(value: object) -> int:
    """REST mosaic.id（16桁16進）をU64へ。"""
    if type(value) is not str:
        raise FieldError("invalid_type")
    if not value.isascii() or not re.fullmatch(r"[0-9A-Fa-f]{16}", value):
        raise FieldError("invalid_range")
    return int(value, 16)


def json_bool(value: object) -> bool:
    if type(value) is not bool:
        raise FieldError("invalid_type")
    return value


def version_text(value: object) -> str:
    """版文字列。上限長・制御文字なし・限定文字。"""
    if type(value) is not str:
        raise FieldError("invalid_type")
    if not _VERSION_TEXT.fullmatch(value):
        raise FieldError("invalid_range")
    return value


def safe_text(value: object) -> str:
    """データとして扱う文字列。最大2048文字、制御文字なし、空欄不可。"""
    if type(value) is not str:
        raise FieldError("invalid_type")
    if not value or len(value) > MAX_TEXT_LENGTH or not value.isprintable():
        raise FieldError("invalid_range")
    return value


# ---- ネットワーク設定文字列 -------------------------------------------------------------------


def setting_decimal(minimum: int = 0, maximum: int = U64_MAX) -> Callable[[object], int]:
    """十進（1〜20桁、または1〜3桁＋3桁区切りのアポストロフィで合計20桁以内）。"""

    def convert(value: object) -> int:
        if type(value) is not str:
            raise FieldError("invalid_type")
        if not value.isascii() or not _SETTING_DECIMAL.fullmatch(value):
            raise FieldError("invalid_range")
        digits = value.replace("'", "")
        if len(digits) > 20:
            raise FieldError("invalid_range")
        number = int(digits)
        if not minimum <= number <= maximum:
            raise FieldError("invalid_range")
        return number

    return convert


def setting_hex(minimum: int = 0, maximum: int = U64_MAX) -> Callable[[object], int]:
    """16進（0x＋1〜16桁、または1〜4桁＋4桁区切りのアポストロフィで合計16桁以内）。"""

    def convert(value: object) -> int:
        if type(value) is not str:
            raise FieldError("invalid_type")
        if not value.isascii() or not _SETTING_HEX.fullmatch(value):
            raise FieldError("invalid_range")
        digits = value[2:].replace("'", "")
        if len(digits) > 16:
            raise FieldError("invalid_range")
        number = int(digits, 16)
        if not minimum <= number <= maximum:
            raise FieldError("invalid_range")
        return number

    return convert


def setting_seconds(minimum: int = 0, maximum: int = I64_MAX) -> Callable[[object], int]:
    """秒表現（十進＋接尾辞s）。他の単位は受け付けない。"""
    decimal = setting_decimal(minimum, maximum)

    def convert(value: object) -> int:
        if type(value) is not str:
            raise FieldError("invalid_type")
        if not value.endswith("s") or value.endswith("ms"):
            raise FieldError("invalid_range")
        return decimal(value[:-1])

    return convert


def setting_bool(value: object) -> bool:
    """JSON boolまたは文字列 `true`/`false`（厳密一致）。"""
    if type(value) is bool:
        return value
    if value == "true":
        return True
    if value == "false":
        return False
    if type(value) is not str:
        raise FieldError("invalid_type")
    raise FieldError("invalid_range")
