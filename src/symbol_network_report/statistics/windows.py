"""集計窓の境界（統計設計2.2）。内部時刻はUTC epoch ms、期間は半開区間 [start, end)。

15分基礎窓は W=900000ms 整列、30分標準窓は1800000ms整列で2個の基礎窓を合成する。時刻が境界と
一致するデータは次の窓へ帰属する。実行周期と窓の幅は独立。
"""

from collections.abc import Iterator

from ..core.numeric import require_int

BASE_WINDOW_MS = 900_000
STANDARD_WINDOW_MS = 1_800_000


def base_window_start(timestamp_ms: int) -> int:
    return require_int(timestamp_ms) // BASE_WINDOW_MS * BASE_WINDOW_MS


def standard_window_start(timestamp_ms: int) -> int:
    return require_int(timestamp_ms) // STANDARD_WINDOW_MS * STANDARD_WINDOW_MS


def base_windows_between(first_ms: int, last_ms: int) -> Iterator[int]:
    """first_ms..last_ms（両端含む時刻）を含むすべての基礎窓の開始時刻。"""
    if last_ms < first_ms:
        return
    start = base_window_start(first_ms)
    while start <= last_ms:
        yield start
        start += BASE_WINDOW_MS


def halves(standard_start_ms: int) -> tuple[int, int]:
    """30分窓を構成する2個の基礎窓の開始時刻。"""
    if standard_start_ms % STANDARD_WINDOW_MS:
        raise ValueError("not aligned to the standard window")
    return standard_start_ms, standard_start_ms + BASE_WINDOW_MS
