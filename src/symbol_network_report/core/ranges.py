"""高さ範囲の正規化と両端含む区間・半開区間の変換（取得設計7.5、保存設計9）。

取得層・保存層は両端を含む区間、管理CLI・外部表現は半開区間を用いる。上端+1は任意精度の `int` で求める。
"""

from collections.abc import Iterable
from dataclasses import dataclass

from .numeric import HEIGHT_MAX, HEIGHT_MIN, NumericCodecError, require_int


@dataclass(frozen=True, slots=True, order=True)
class HeightRange:
    """両端を含む正の高さ区間。"""

    start: int
    end: int

    def __post_init__(self) -> None:
        require_int(self.start, HEIGHT_MIN, HEIGHT_MAX)
        require_int(self.end, HEIGHT_MIN, HEIGHT_MAX)
        if self.start > self.end:
            raise NumericCodecError("empty_height_range")

    @property
    def count(self) -> int:
        return self.end - self.start + 1

    def to_half_open(self) -> tuple[int, int]:
        """`[start, end + 1)` を返す。`end + 1` はINTEGER範囲を超え得るため保存時は十進文字列で扱う。"""
        return self.start, self.end + 1

    @classmethod
    def from_half_open(cls, start: object, end_exclusive: object) -> HeightRange:
        """半開区間 `[start, end_exclusive)` を両端含む区間へ変換する。空区間は拒否する。"""
        start_value = require_int(start, HEIGHT_MIN, HEIGHT_MAX)
        end_value = require_int(end_exclusive, HEIGHT_MIN, HEIGHT_MAX + 1)
        if end_value <= start_value:
            raise NumericCodecError("empty_height_range")
        return cls(start_value, end_value - 1)


def normalize_ranges(ranges: Iterable[HeightRange]) -> tuple[HeightRange, ...]:
    """重複・隣接する区間を結合し、昇順の非重複リストにする。"""
    items = list(ranges)
    if any(type(item) is not HeightRange for item in items):
        raise NumericCodecError("height_range_required")
    merged: list[HeightRange] = []
    for current in sorted(items):
        if merged and current.start <= merged[-1].end + 1:
            last = merged[-1]
            merged[-1] = HeightRange(last.start, max(last.end, current.end))
        else:
            merged.append(current)
    return tuple(merged)
