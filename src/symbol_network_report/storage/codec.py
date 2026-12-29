"""保存用の値変換（保存設計2.2/4.4）。

J列は正準JSON（`core.canonical`）で書き、整数は正準十進文字列、bytesは小文字16進、有理数は分子分母になる。
読み出し時は列ごとの固定スキーマで型を復元する（JSONの型推測に頼らない）。U64・任意精度の数量列は
`core.numeric` のcodecを通す。`None` はNULLであり0・空文字と相互変換しない。
"""

import json
from fractions import Fraction

from ..core.canonical import canonical_json
from ..core.numeric import (
    decode_rational,
    decode_signed,
    decode_unsigned,
    encode_signed,
    encode_unsigned,
)


def dump_json(value: object) -> str:
    return canonical_json(value).decode("utf-8")


def load_json(text: str) -> object:
    return json.loads(text)


def u64_text(value: int | None) -> str | None:
    return None if value is None else encode_unsigned(value)


def u64_value(text: str | None) -> int | None:
    return None if text is None else decode_unsigned(text)


def big_text(value: int | None) -> str | None:
    """任意精度の非負合計（上限なし）。"""
    return None if value is None else encode_unsigned(value, maximum=None)


def big_value(text: str | None) -> int | None:
    return None if text is None else decode_unsigned(text, maximum=None)


def signed_text(value: int | None) -> str | None:
    return None if value is None else encode_signed(value)


def signed_value(text: str | None) -> int | None:
    return None if text is None else decode_signed(text)


def int_field(value: object) -> int | None:
    """正準JSONに書いた整数（十進文字列）を戻す。nullはNone。"""
    if value is None:
        return None
    return decode_signed(value)


def rational_field(value: object) -> Fraction | None:
    if value is None:
        return None
    if type(value) is not dict or set(value) != {"numerator", "denominator"}:
        raise ValueError("invalid rational field")
    return decode_rational(value["numerator"], value["denominator"])


def bytes_field(value: object, length: int) -> bytes | None:
    if value is None:
        return None
    if type(value) is not str or len(value) != length * 2:
        raise ValueError("invalid bytes field")
    return bytes.fromhex(value)
