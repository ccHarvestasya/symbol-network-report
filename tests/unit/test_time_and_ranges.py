from datetime import UTC, datetime, timedelta, timezone

import pytest

from symbol_network_report.core.numeric import HEIGHT_MAX, NumericCodecError
from symbol_network_report.core.ranges import HeightRange, normalize_ranges
from symbol_network_report.core.timeutil import (
    format_rfc3339_ms,
    symbol_timestamp_to_utc_ms,
    utc_ms_from_datetime,
)


def test_utc_ms_is_integer_and_timezone_aware():
    """aware時刻を整数ミリ秒へ変換し、naive時刻を拒否すること。"""
    moment = datetime(2026, 12, 11, 9, 0, 0, 123999, tzinfo=timezone(timedelta(hours=9)))
    assert utc_ms_from_datetime(moment) == 1_796_947_200_123
    with pytest.raises(NumericCodecError):
        utc_ms_from_datetime(datetime(2026, 1, 1))


def test_symbol_timestamp_conversion_uses_integer_arithmetic():
    """epoch秒×1000＋Symbol時刻で正規化UTCミリ秒を求めること。"""
    assert symbol_timestamp_to_utc_ms(1_615_853_185, 123) == 1_615_853_185_123
    with pytest.raises(NumericCodecError):
        symbol_timestamp_to_utc_ms(1_615_853_185, -1)
    with pytest.raises(NumericCodecError):
        symbol_timestamp_to_utc_ms(True, 1)


def test_rfc3339_format_has_three_digit_milliseconds():
    """UTC RFC3339をミリ秒3桁とZで表すこと。"""
    assert format_rfc3339_ms(5) == "1970-01-01T00:00:00.005Z"
    ms = utc_ms_from_datetime(datetime(2026, 12, 11, 0, 0, tzinfo=UTC))
    assert format_rfc3339_ms(ms) == "2026-12-11T00:00:00.000Z"


def test_height_range_half_open_conversion_beyond_int64():
    """上端+1が64bitを超えても半開区間との変換を任意精度で行うこと。"""
    full = HeightRange(1, HEIGHT_MAX)
    assert full.to_half_open() == (1, HEIGHT_MAX + 1)
    assert HeightRange.from_half_open(1, HEIGHT_MAX + 1) == full
    assert HeightRange(5, 5).count == 1


@pytest.mark.parametrize(("start", "end"), [(0, 1), (3, 2), (1, HEIGHT_MAX + 1), (True, 2)])
def test_height_range_rejects_invalid_bounds(start, end):
    """0・逆転・範囲外・boolの高さを拒否すること。"""
    with pytest.raises(NumericCodecError):
        HeightRange(start, end)


def test_from_half_open_rejects_empty_range():
    """空の半開区間を拒否すること。"""
    with pytest.raises(NumericCodecError):
        HeightRange.from_half_open(5, 5)


def test_normalize_ranges_merges_overlap_and_adjacency():
    """重複・隣接区間を結合し、離れた区間は分けたまま昇順にすること。"""
    ranges = [HeightRange(10, 12), HeightRange(1, 3), HeightRange(4, 5), HeightRange(11, 20)]
    assert normalize_ranges(ranges) == (HeightRange(1, 5), HeightRange(10, 20))
    assert normalize_ranges([]) == ()
    with pytest.raises(NumericCodecError):
        normalize_ranges([(1, 2)])  # type: ignore[list-item]
