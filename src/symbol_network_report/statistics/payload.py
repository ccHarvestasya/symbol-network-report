"""基礎窓中間値の版付き固定スキーマ（保存設計4.2）。

スカラーはpayload（正準JSONで整数は十進文字列、有理数は分子分母、欠損はnull）、値別度数・区分別件数は
`aggregate_bins` へ分ける。読み出しは中間値の型注釈に従って型を復元する（JSONの型推測に頼らない）。
"""

import typing
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from fractions import Fraction
from types import NoneType, UnionType

from ..core.numeric import decode_rational, decode_signed
from .basic import BlockRef, BlockWindow, DifficultyWindow, FeeWindow, TransactionWindow
from .metrics import ACC_BLOCK, ACC_DIFFICULTY, ACC_FEE, ACC_TRANSACTION

ACCUMULATOR_TYPES: Mapping[str, type] = {
    ACC_BLOCK: BlockWindow,
    ACC_DIFFICULTY: DifficultyWindow,
    ACC_TRANSACTION: TransactionWindow,
    ACC_FEE: FeeWindow,
}

type Bins = dict[str, dict[str, int]]


def _is_bins(annotation: object) -> bool:
    return typing.get_origin(annotation) is Mapping


def encode_accumulator(value: object) -> tuple[dict[str, object], Bins]:
    if not is_dataclass(value) or isinstance(value, type):
        raise TypeError("accumulator dataclass required")
    hints = typing.get_type_hints(type(value))
    payload: dict[str, object] = {}
    bins: Bins = {}
    for item in fields(value):
        current = getattr(value, item.name)
        if _is_bins(hints[item.name]):
            bins[item.name] = {key: count for key, count in current.items() if count}
        elif isinstance(current, BlockRef):
            payload[item.name] = {
                "height": current.height,
                "timestamp_ms": current.timestamp_ms,
                "block_hash": current.block_hash,
            }
        else:
            payload[item.name] = current
    return payload, bins


def _decode_scalar(annotation: object, raw: object) -> object:
    options = typing.get_args(annotation) if isinstance(annotation, UnionType) else (annotation,)
    if raw is None:
        if NoneType not in options:
            raise ValueError("null not allowed")
        return None
    concrete = [option for option in options if option is not NoneType]
    if len(concrete) != 1:
        raise ValueError("unsupported field type")
    kind = concrete[0]
    if kind is int:
        return decode_signed(raw)
    if kind is Fraction:
        if type(raw) is not dict or set(raw) != {"numerator", "denominator"}:
            raise ValueError("invalid rational")
        return decode_rational(raw["numerator"], raw["denominator"])
    if kind is BlockRef:
        if type(raw) is not dict or set(raw) != {"height", "timestamp_ms", "block_hash"}:
            raise ValueError("invalid block reference")
        block_hash = raw["block_hash"]
        if type(block_hash) is not str or len(block_hash) != 64:
            raise ValueError("invalid block hash")
        return BlockRef(
            decode_signed(raw["height"]),
            decode_signed(raw["timestamp_ms"]),
            bytes.fromhex(block_hash),
        )
    raise ValueError("unsupported field type")


def decode_accumulator(accumulator_id: str, payload: object, bins: Mapping[str, Mapping[str, int]]):
    cls = ACCUMULATOR_TYPES[accumulator_id]
    if type(payload) is not dict:
        raise ValueError("payload object required")
    hints = typing.get_type_hints(cls)
    values: dict[str, object] = {}
    expected = set()
    for item in fields(cls):
        annotation = hints[item.name]
        if _is_bins(annotation):
            values[item.name] = dict(bins.get(item.name, {}))
            continue
        expected.add(item.name)
        if item.name not in payload:
            raise ValueError("payload field missing")
        values[item.name] = _decode_scalar(annotation, payload[item.name])
    if set(payload) != expected:
        raise ValueError("unexpected payload field")
    unknown = set(bins) - {item.name for item in fields(cls) if _is_bins(hints[item.name])}
    if unknown:
        raise ValueError("unexpected bin kind")
    return cls(**values)


def decode_metric_value(value_kind: str, raw: object) -> object:
    """保存した指標値を `value_kind` に従って復元する。nullはNone（未定義・算出不能）。"""
    if raw is None:
        return None
    if value_kind == "integer":
        return decode_signed(raw)
    if value_kind == "rational":
        if type(raw) is not dict or set(raw) != {"numerator", "denominator"}:
            raise ValueError("invalid rational")
        return decode_rational(raw["numerator"], raw["denominator"])
    if value_kind == "integer_map":
        if type(raw) is not dict:
            raise ValueError("invalid map")
        return {str(key): decode_signed(value) for key, value in raw.items()}
    if value_kind == "nested_integer_map":
        if type(raw) is not dict:
            raise ValueError("invalid map")
        return {str(key): decode_metric_value("integer_map", value) for key, value in raw.items()}
    raise ValueError("unknown value kind")
