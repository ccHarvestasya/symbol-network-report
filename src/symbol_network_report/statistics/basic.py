"""基本統計の基礎窓中間値（P03-03〜07、統計設計2.2〜2.4/3）。

入力は保存済みの採用headから作った `BlockFact`/`TxFact` で、DB接続・取得通信を持たない。基礎窓ごとに
M01（ブロック）・M02（Difficulty）・M03（取引・容量）・M09（手数料）の中間値を作り、非重複の窓を
正確に合成できる形（件数・総和・最小最大・値別度数・先頭末尾の根拠）で返す。平均・比率・中央値は
合成後に正確な有理数で計算する（`metrics` モジュール）。欠損は0にせず有効母数と分けて数える。
"""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction

from ..acquisition.blocks import BLOCK_NEMESIS
from ..core.quality import Completeness, Finality

CAPACITY_VALID = "valid"
CAPACITY_NOT_APPLICABLE = "not_applicable"
CAPACITY_UNVERIFIED = "unverified"
CAPACITY_MISMATCH = "mismatch"
CAPACITY_STATES = frozenset(
    {CAPACITY_VALID, CAPACITY_NOT_APPLICABLE, CAPACITY_UNVERIFIED, CAPACITY_MISMATCH}
)

TOP_LEVEL = "top_level"
EMBEDDED = "embedded"
MISSING_KEY = "missing"

FEE_RECONCILIATION = "fee_reconciliation"
"""矛盾の項目名: 再取得した内容で、ブロック手数料と取引別実支払の照合が成立しない。"""


@dataclass(frozen=True, slots=True)
class BlockFact:
    """採用headのブロック1件（統計入力）。`None` は値不明。"""

    height: int
    block_hash: bytes
    finality: Finality
    block_revision_id: int
    revision: int
    timestamp_utc_ms: int | None
    previous_block_hash: bytes | None
    block_type: int | None
    size: int | None
    difficulty: int | None
    fee_multiplier: int | None
    total_fee: int | None
    top_level_count: int | None
    total_transaction_count: int | None
    tx_counts_verified: bool | None
    tx_stored: bool
    tx_fee_verified: bool | None
    capacity_status: str
    capacity_used: int | None
    capacity_limit: int | None
    conflicts: frozenset[str] = frozenset()
    """採用値と矛盾する取得結果を確認した項目（訂正待ち）。値は採用済みのもの。"""

    def __post_init__(self) -> None:
        if self.capacity_status not in CAPACITY_STATES:
            raise ValueError("unknown capacity status")


@dataclass(frozen=True, slots=True)
class TxFact:
    """保存済み取引明細1件。`actual_fee` はトップレベルの size×multiplier（不明はNone）。"""

    height: int
    placement: str
    transaction_type: int | None
    actual_fee: int | None


@dataclass(frozen=True, slots=True)
class WindowInput:
    """基礎窓1個の入力。`blocks` は時刻が窓内の採用head（高さ順）。

    `previous`/`following` は窓の直前・直後の高さのhead（空の窓では時刻境界の前後）。`span_unassigned`
    は窓の高さ範囲内でUTC時刻が不明なheadの数。`order_evidence` は、高さ順では窓の範囲内なのに時刻が窓の外に
    あるなど、時刻順が高さ順と矛盾することを示す窓外のhead（高さ順、矛盾を示すのに足りるものだけ）。
    """

    start_ms: int
    end_ms: int
    blocks: tuple[BlockFact, ...]
    previous: BlockFact | None
    following: BlockFact | None
    span_unassigned: int = 0
    order_evidence: tuple[BlockFact, ...] = ()
    transactions: Mapping[int, tuple[TxFact, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BlockRef:
    height: int
    timestamp_ms: int
    block_hash: bytes


@dataclass(frozen=True, slots=True)
class WindowQuality:
    """窓の時刻境界・入力範囲の品質（統計設計2.2/2.7）。"""

    completeness: Completeness
    codes: tuple[str, ...]
    first_height: int | None
    last_height: int | None
    finalized_heights: tuple[int, int] | None
    provisional_heights: tuple[int, int] | None
    previous: BlockRef | None
    following: BlockRef | None

    @property
    def heights(self) -> tuple[int, int] | None:
        if self.first_height is None or self.last_height is None:
            return None
        return self.first_height, self.last_height


_SEVERITY = {
    Completeness.COMPLETE: 0,
    Completeness.PARTIAL: 1,
    Completeness.UNVERIFIED: 2,
    Completeness.GAP: 3,
    Completeness.MISMATCH: 4,
    Completeness.NOT_COMPUTABLE: 5,
}


def worst(states: Iterable[Completeness]) -> Completeness:
    result = Completeness.COMPLETE
    for state in states:
        if _SEVERITY[state] > _SEVERITY[result]:
            result = state
    return result


def _ref(block: BlockFact | None) -> BlockRef | None:
    if block is None or block.timestamp_utc_ms is None:
        return None
    return BlockRef(block.height, block.timestamp_utc_ms, block.block_hash)


def _height_range(blocks: Iterable[BlockFact]) -> tuple[int, int] | None:
    heights = [b.height for b in blocks]
    return (min(heights), max(heights)) if heights else None


_BOUNDARY_FIELDS = frozenset({"timestamp_ms", "previous_block_hash"})


def window_quality(window: WindowInput) -> WindowQuality:
    """時刻境界の前後の隣接高・時刻・ハッシュ連結から窓の完全性を決める（取得設計4.5と同じ規則）。

    直後の高のheadがない場合は、さらに窓へ入るブロックがあり得るため `awaiting_finalization`（部分）。
    欠損高・時刻不明は `gap`、時刻順・連結の矛盾は `mismatch`。高さが連続しない場合も、既知のheadの時刻順が
    高さ順と矛盾すれば、欠損ではなく矛盾とする。
    """
    codes: list[str] = []
    blocks = window.blocks
    start, end = window.start_ms, window.end_ms
    previous, following = window.previous, window.following
    if blocks:
        first, last = blocks[0], blocks[-1]
        if last.height - first.height + 1 != len(blocks):
            codes.append("block_missing")
        for earlier, later in zip(blocks, blocks[1:], strict=False):
            if (
                later.timestamp_utc_ms is not None
                and earlier.timestamp_utc_ms is not None
                and later.timestamp_utc_ms <= earlier.timestamp_utc_ms
            ):
                codes.append("timestamp_order_mismatch")
            if later.height != earlier.height + 1:
                continue
            if later.previous_block_hash is None:
                codes.append("coverage_unverified")
            elif later.previous_block_hash != earlier.block_hash:
                codes.append("block_link_mismatch")
        if first.height != 1:
            codes.extend(_bracket(previous, first, before=True, start=start, end=end))
        codes.extend(_bracket(following, last, before=False, start=start, end=end))
    elif following is None:
        codes.append("awaiting_finalization" if previous is not None else "block_missing")
    elif previous is None:
        if following.height != 1:
            codes.append("block_missing")
        elif following.timestamp_utc_ms is None:
            codes.append("time_unassigned")
        elif following.timestamp_utc_ms < end:
            codes.append("timestamp_order_mismatch")
    else:
        if following.height != previous.height + 1:
            codes.append("block_missing")
        elif previous.timestamp_utc_ms is None or following.timestamp_utc_ms is None:
            codes.append("time_unassigned")
        elif not (previous.timestamp_utc_ms < start and following.timestamp_utc_ms >= end):
            codes.append("timestamp_order_mismatch")
        elif following.previous_block_hash is None:
            codes.append("coverage_unverified")
        elif following.previous_block_hash != previous.block_hash:
            codes.append("block_link_mismatch")
    if _order_contradicted(window):
        codes.append("timestamp_order_mismatch")
    if window.span_unassigned:
        codes.append("time_unassigned")
    if any(
        block is not None and block.conflicts & _BOUNDARY_FIELDS
        for block in (previous, *blocks, following)
    ):
        codes.append("adopted_value_conflict")
    unique = tuple(dict.fromkeys(codes))
    found = set(unique)
    if found & {"block_link_mismatch", "timestamp_order_mismatch", "adopted_value_conflict"}:
        completeness = Completeness.MISMATCH
    elif found & {"block_missing", "time_unassigned"}:
        completeness = Completeness.GAP
    elif "coverage_unverified" in found:
        completeness = Completeness.UNVERIFIED
    elif "awaiting_finalization" in found:
        completeness = Completeness.PARTIAL
    else:
        completeness = Completeness.COMPLETE
    finalized = [b for b in blocks if b.finality is Finality.FINALIZED]
    provisional = [b for b in blocks if b.finality is Finality.PROVISIONAL]
    return WindowQuality(
        completeness=completeness,
        codes=unique,
        first_height=blocks[0].height if blocks else None,
        last_height=blocks[-1].height if blocks else None,
        finalized_heights=_height_range(finalized),
        provisional_heights=_height_range(provisional),
        previous=_ref(previous),
        following=_ref(following),
    )


def _order_contradicted(window: WindowInput) -> bool:
    """窓の時刻境界の前後にあるheadの高さが、時刻順と逆転しているか。"""
    if window.order_evidence:
        return True
    previous, following = window.previous, window.following
    return (
        not window.blocks
        and previous is not None
        and following is not None
        and previous.height >= following.height
    )


def halves_contradicted(
    parts: Iterable[tuple[Completeness, tuple[int, int] | None]],
) -> bool:
    """時刻順に続く窓の高さ（品質、最低・最高。空の窓はNone）が、時刻順と矛盾するか。

    窓ごとには確認できても、合わせた期間では高さが逆転している、または完全な窓同士の高さが続いていない場合
    （間の高の時刻は期間の外にある）。欠損のある窓の間が空いているだけなら矛盾としない。
    """
    filled = [(state, heights) for state, heights in parts if heights is not None]
    return any(
        later[0] <= earlier[1]
        or (
            later[0] != earlier[1] + 1
            and state is Completeness.COMPLETE
            and next_state is Completeness.COMPLETE
        )
        for (state, earlier), (next_state, later) in zip(filled, filled[1:], strict=False)
    )


def _bracket(
    neighbour: BlockFact | None, edge: BlockFact, *, before: bool, start: int, end: int
) -> list[str]:
    if neighbour is None:
        return ["block_missing"] if before else ["awaiting_finalization"]
    expected = edge.height - 1 if before else edge.height + 1
    if neighbour.height != expected:
        return ["block_missing"]
    if neighbour.timestamp_utc_ms is None:
        return ["time_unassigned"]
    if before and neighbour.timestamp_utc_ms >= start:
        return ["timestamp_order_mismatch"]
    if not before and neighbour.timestamp_utc_ms < end:
        return ["timestamp_order_mismatch"]
    earlier, later = (neighbour, edge) if before else (edge, neighbour)
    if later.previous_block_hash is None:
        return ["coverage_unverified"]
    if later.previous_block_hash != earlier.block_hash:
        return ["block_link_mismatch"]
    return []


# ---- M01 ブロック統計 -------------------------------------------------------------------------


def _min(a: int | None, b: int | None) -> int | None:
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)


def _max(a: int | None, b: int | None) -> int | None:
    if a is None:
        return b
    if b is None:
        return a
    return max(a, b)


def _add_bins(a: Mapping[str, int], b: Mapping[str, int]) -> dict[str, int]:
    result = Counter(a)
    result.update(b)
    return {key: count for key, count in sorted(result.items()) if count}


def count_conflicts(blocks: Iterable[BlockFact]) -> dict[str, int]:
    """採用値との矛盾がある項目ごとのブロック数（依存する指標だけを不一致にするため）。"""
    return dict(sorted(Counter(name for block in blocks for name in block.conflicts).items()))


def _first(a: BlockRef | None, b: BlockRef | None) -> BlockRef | None:
    if a is None:
        return b
    if b is None:
        return a
    return a if a.height <= b.height else b


def _last(a: BlockRef | None, b: BlockRef | None) -> BlockRef | None:
    if a is None:
        return b
    if b is None:
        return a
    return a if a.height >= b.height else b


def type_key(value: int | None) -> str:
    return MISSING_KEY if value is None else str(value)


@dataclass(frozen=True, slots=True)
class BlockWindow:
    """M01の中間値。母数は別々（全ブロック・種別有効・空判定・サイズ・間隔）。"""

    block_count: int = 0
    type_missing_count: int = 0
    empty_count: int = 0
    empty_valid_count: int = 0
    size_valid_count: int = 0
    size_sum: int = 0
    size_min: int | None = None
    size_max: int | None = None
    interval_valid_count: int = 0
    interval_invalid_count: int = 0
    interval_not_applicable_count: int = 0
    interval_sum: int = 0
    interval_min: int | None = None
    interval_max: int | None = None
    first: BlockRef | None = None
    last: BlockRef | None = None
    by_type: Mapping[str, int] = field(default_factory=dict)
    intervals: Mapping[str, int] = field(default_factory=dict)
    conflicts: Mapping[str, int] = field(default_factory=dict)

    def merge(self, other: BlockWindow) -> BlockWindow:
        return BlockWindow(
            block_count=self.block_count + other.block_count,
            type_missing_count=self.type_missing_count + other.type_missing_count,
            empty_count=self.empty_count + other.empty_count,
            empty_valid_count=self.empty_valid_count + other.empty_valid_count,
            size_valid_count=self.size_valid_count + other.size_valid_count,
            size_sum=self.size_sum + other.size_sum,
            size_min=_min(self.size_min, other.size_min),
            size_max=_max(self.size_max, other.size_max),
            interval_valid_count=self.interval_valid_count + other.interval_valid_count,
            interval_invalid_count=self.interval_invalid_count + other.interval_invalid_count,
            interval_not_applicable_count=self.interval_not_applicable_count
            + other.interval_not_applicable_count,
            interval_sum=self.interval_sum + other.interval_sum,
            interval_min=_min(self.interval_min, other.interval_min),
            interval_max=_max(self.interval_max, other.interval_max),
            first=_first(self.first, other.first),
            last=_last(self.last, other.last),
            by_type=_add_bins(self.by_type, other.by_type),
            intervals=_add_bins(self.intervals, other.intervals),
            conflicts=_add_bins(self.conflicts, other.conflicts),
        )


def empty_judgement_known(block: BlockFact) -> bool:
    """空判定はブロックメタデータ由来。取引照合で矛盾が判明した高だけ不明にする。"""
    return block.top_level_count is not None and block.tx_counts_verified is not False


def block_interval(block: BlockFact, previous: BlockFact | None) -> int | None | str:
    """生成間隔（ms）。Nemesis/高1は適用外 `"not_applicable"`、根拠不足・非正はNone。"""
    if block.height == 1 or block.block_type == BLOCK_NEMESIS:
        return "not_applicable"
    if (
        previous is None
        or previous.height != block.height - 1
        or block.timestamp_utc_ms is None
        or previous.timestamp_utc_ms is None
        or block.previous_block_hash != previous.block_hash
    ):
        return None
    interval = block.timestamp_utc_ms - previous.timestamp_utc_ms
    return interval if interval > 0 else None


def accumulate_blocks(window: WindowInput) -> BlockWindow:
    by_type: Counter[str] = Counter()
    intervals: Counter[str] = Counter()
    empty = empty_valid = 0
    sizes: list[int] = []
    interval_values: list[int] = []
    invalid = not_applicable = type_missing = 0
    neighbours = {b.height: b for b in window.blocks}
    if window.previous is not None:
        neighbours.setdefault(window.previous.height, window.previous)
    for block in window.blocks:
        if block.block_type is None:
            type_missing += 1
        else:
            by_type[str(block.block_type)] += 1
        if empty_judgement_known(block):
            empty_valid += 1
            if block.top_level_count == 0:
                empty += 1
        if block.size is not None:
            sizes.append(block.size)
        interval = block_interval(block, neighbours.get(block.height - 1))
        if interval == "not_applicable":
            not_applicable += 1
        elif interval is None:
            invalid += 1
        else:
            assert type(interval) is int
            interval_values.append(interval)
            intervals[str(interval)] += 1
    return BlockWindow(
        block_count=len(window.blocks),
        type_missing_count=type_missing,
        empty_count=empty,
        empty_valid_count=empty_valid,
        size_valid_count=len(sizes),
        size_sum=sum(sizes),
        size_min=min(sizes, default=None),
        size_max=max(sizes, default=None),
        interval_valid_count=len(interval_values),
        interval_invalid_count=invalid,
        interval_not_applicable_count=not_applicable,
        interval_sum=sum(interval_values),
        interval_min=min(interval_values, default=None),
        interval_max=max(interval_values, default=None),
        first=_ref(window.blocks[0]) if window.blocks else None,
        last=_ref(window.blocks[-1]) if window.blocks else None,
        by_type=dict(sorted(by_type.items())),
        intervals=dict(sorted(intervals.items(), key=lambda item: int(item[0]))),
        conflicts=count_conflicts(window.blocks),
    )


# ---- M02 Difficulty ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DifficultyWindow:
    """M02の中間値。`last_height` は窓内の最終高、`last_value` はその値（欠損ならNone）。"""

    block_count: int = 0
    valid_count: int = 0
    total: int = 0
    minimum: int | None = None
    maximum: int | None = None
    last_height: int | None = None
    last_value: int | None = None
    conflicts: Mapping[str, int] = field(default_factory=dict)

    def merge(self, other: DifficultyWindow) -> DifficultyWindow:
        later = other if (other.last_height or 0) >= (self.last_height or 0) else self
        if self.last_height is None:
            later = other
        elif other.last_height is None:
            later = self
        return DifficultyWindow(
            block_count=self.block_count + other.block_count,
            valid_count=self.valid_count + other.valid_count,
            total=self.total + other.total,
            minimum=_min(self.minimum, other.minimum),
            maximum=_max(self.maximum, other.maximum),
            last_height=later.last_height,
            last_value=later.last_value,
            conflicts=_add_bins(self.conflicts, other.conflicts),
        )


def accumulate_difficulty(window: WindowInput) -> DifficultyWindow:
    values = [b.difficulty for b in window.blocks if b.difficulty is not None]
    last = window.blocks[-1] if window.blocks else None
    return DifficultyWindow(
        block_count=len(window.blocks),
        valid_count=len(values),
        total=sum(values),
        minimum=min(values, default=None),
        maximum=max(values, default=None),
        last_height=None if last is None else last.height,
        last_value=None if last is None else last.difficulty,
        conflicts=count_conflicts(window.blocks),
    )


# ---- M03 取引・容量使用率 -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TransactionWindow:
    """M03の中間値。件数はブロックメタデータ、種別別は保存済み明細（明細ブロック数を併記）。

    件数の母数は、値を使える `counts_valid_count`、うち取引と照合できた `counts_verified_count`、
    照合で矛盾した `counts_mismatch_count` に分ける（残りは件数フィールドの欠損）。容量の対象
    `capacity_eligible_count` は適用外（Nemesis）以外のすべてで、種別不明のブロックを含む。
    """

    block_count: int = 0
    counts_valid_count: int = 0
    counts_verified_count: int = 0
    counts_mismatch_count: int = 0
    top_level_total: int = 0
    total_total: int = 0
    detail_block_count: int = 0
    capacity_eligible_count: int = 0
    capacity_valid_count: int = 0
    capacity_unverified_count: int = 0
    capacity_mismatch_count: int = 0
    capacity_not_applicable_count: int = 0
    capacity_used_total: int = 0
    capacity_limit_total: int = 0
    capacity_full_count: int = 0
    capacity_min_ratio: Fraction | None = None
    capacity_min_height: int | None = None
    capacity_max_ratio: Fraction | None = None
    capacity_max_height: int | None = None
    by_type: Mapping[str, int] = field(default_factory=dict)
    conflicts: Mapping[str, int] = field(default_factory=dict)

    def merge(self, other: TransactionWindow) -> TransactionWindow:
        low = _pick_ratio(
            (self.capacity_min_ratio, self.capacity_min_height),
            (other.capacity_min_ratio, other.capacity_min_height),
            prefer_low=True,
        )
        high = _pick_ratio(
            (self.capacity_max_ratio, self.capacity_max_height),
            (other.capacity_max_ratio, other.capacity_max_height),
            prefer_low=False,
        )
        return TransactionWindow(
            block_count=self.block_count + other.block_count,
            counts_valid_count=self.counts_valid_count + other.counts_valid_count,
            counts_verified_count=self.counts_verified_count + other.counts_verified_count,
            counts_mismatch_count=self.counts_mismatch_count + other.counts_mismatch_count,
            top_level_total=self.top_level_total + other.top_level_total,
            total_total=self.total_total + other.total_total,
            detail_block_count=self.detail_block_count + other.detail_block_count,
            capacity_eligible_count=self.capacity_eligible_count + other.capacity_eligible_count,
            capacity_valid_count=self.capacity_valid_count + other.capacity_valid_count,
            capacity_unverified_count=self.capacity_unverified_count
            + other.capacity_unverified_count,
            capacity_mismatch_count=self.capacity_mismatch_count + other.capacity_mismatch_count,
            capacity_not_applicable_count=self.capacity_not_applicable_count
            + other.capacity_not_applicable_count,
            capacity_used_total=self.capacity_used_total + other.capacity_used_total,
            capacity_limit_total=self.capacity_limit_total + other.capacity_limit_total,
            capacity_full_count=self.capacity_full_count + other.capacity_full_count,
            capacity_min_ratio=low[0],
            capacity_min_height=low[1],
            capacity_max_ratio=high[0],
            capacity_max_height=high[1],
            by_type=_add_bins(self.by_type, other.by_type),
            conflicts=_add_bins(self.conflicts, other.conflicts),
        )


def _pick_ratio(
    a: tuple[Fraction | None, int | None],
    b: tuple[Fraction | None, int | None],
    *,
    prefer_low: bool,
) -> tuple[Fraction | None, int | None]:
    if a[0] is None:
        return b
    if b[0] is None:
        return a
    if a[0] == b[0]:
        return a if (a[1] or 0) <= (b[1] or 0) else b  # 同値は低い高さを根拠にする
    if prefer_low:
        return a if a[0] < b[0] else b
    return a if a[0] > b[0] else b


def transaction_counts_known(block: BlockFact) -> bool:
    return (
        block.top_level_count is not None
        and block.total_transaction_count is not None
        and block.tx_counts_verified is not False
    )


def accumulate_transactions(window: WindowInput) -> TransactionWindow:
    by_type: Counter[str] = Counter()
    counts_valid = verified = counts_mismatch = top_total = total_total = detail = 0
    eligible = valid = unverified = mismatch = not_applicable = full = 0
    used_total = limit_total = 0
    low: tuple[Fraction | None, int | None] = (None, None)
    high: tuple[Fraction | None, int | None] = (None, None)
    for block in window.blocks:
        if transaction_counts_known(block):
            counts_valid += 1
            top_total += block.top_level_count  # type: ignore[operator]
            total_total += block.total_transaction_count  # type: ignore[operator]
        if block.tx_counts_verified is True:
            verified += 1
        elif block.tx_counts_verified is False:
            counts_mismatch += 1
        if block.tx_stored:
            detail += 1
            for tx in window.transactions.get(block.height, ()):
                by_type[f"{tx.placement}:{type_key(tx.transaction_type)}"] += 1
        if block.capacity_status != CAPACITY_NOT_APPLICABLE:
            eligible += 1
        if block.capacity_status == CAPACITY_VALID:
            assert block.capacity_used is not None and block.capacity_limit is not None
            valid += 1
            used_total += block.capacity_used
            limit_total += block.capacity_limit
            ratio = Fraction(block.capacity_used, block.capacity_limit)
            if block.capacity_used == block.capacity_limit:
                full += 1
            low = _pick_ratio(low, (ratio, block.height), prefer_low=True)
            high = _pick_ratio(high, (ratio, block.height), prefer_low=False)
        elif block.capacity_status == CAPACITY_NOT_APPLICABLE:
            not_applicable += 1
        elif block.capacity_status == CAPACITY_MISMATCH:
            mismatch += 1
        else:
            unverified += 1
    return TransactionWindow(
        block_count=len(window.blocks),
        counts_valid_count=counts_valid,
        counts_verified_count=verified,
        counts_mismatch_count=counts_mismatch,
        top_level_total=top_total,
        total_total=total_total,
        detail_block_count=detail,
        capacity_eligible_count=eligible,
        capacity_valid_count=valid,
        capacity_unverified_count=unverified,
        capacity_mismatch_count=mismatch,
        capacity_not_applicable_count=not_applicable,
        capacity_used_total=used_total,
        capacity_limit_total=limit_total,
        capacity_full_count=full,
        capacity_min_ratio=low[0],
        capacity_min_height=low[1],
        capacity_max_ratio=high[0],
        capacity_max_height=high[1],
        by_type=dict(sorted(by_type.items())),
        conflicts=count_conflicts(window.blocks),
    )


# ---- M09 手数料 -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FeeWindow:
    """M09の中間値。ブロック手数料（meta.totalFee）と取引別実支払（size×multiplier）を分ける。

    非空分布の母数は、非空と判定できた `nonempty_count`、うちmultiplierが有効な
    `nonempty_valid_count`、空判定が不明な `nonempty_unknown_count` に分ける。
    """

    block_count: int = 0
    fee_valid_count: int = 0
    fee_total: int = 0
    multiplier_valid_count: int = 0
    nonempty_count: int = 0
    nonempty_valid_count: int = 0
    nonempty_unknown_count: int = 0
    detail_block_count: int = 0
    paid_count: int = 0
    paid_total: int = 0
    paid_missing_count: int = 0
    fee_mismatch_block_count: int = 0
    fee_unverified_block_count: int = 0
    paid_total_by_type: Mapping[str, int] = field(default_factory=dict)
    multipliers_all: Mapping[str, int] = field(default_factory=dict)
    multipliers_nonempty: Mapping[str, int] = field(default_factory=dict)
    paid_count_by_type: Mapping[str, int] = field(default_factory=dict)
    conflicts: Mapping[str, int] = field(default_factory=dict)

    def merge(self, other: FeeWindow) -> FeeWindow:
        return FeeWindow(
            block_count=self.block_count + other.block_count,
            fee_valid_count=self.fee_valid_count + other.fee_valid_count,
            fee_total=self.fee_total + other.fee_total,
            multiplier_valid_count=self.multiplier_valid_count + other.multiplier_valid_count,
            nonempty_count=self.nonempty_count + other.nonempty_count,
            nonempty_valid_count=self.nonempty_valid_count + other.nonempty_valid_count,
            nonempty_unknown_count=self.nonempty_unknown_count + other.nonempty_unknown_count,
            detail_block_count=self.detail_block_count + other.detail_block_count,
            paid_count=self.paid_count + other.paid_count,
            paid_total=self.paid_total + other.paid_total,
            paid_missing_count=self.paid_missing_count + other.paid_missing_count,
            fee_mismatch_block_count=self.fee_mismatch_block_count + other.fee_mismatch_block_count,
            fee_unverified_block_count=self.fee_unverified_block_count
            + other.fee_unverified_block_count,
            paid_total_by_type=_add_bins(self.paid_total_by_type, other.paid_total_by_type),
            multipliers_all=_add_bins(self.multipliers_all, other.multipliers_all),
            multipliers_nonempty=_add_bins(self.multipliers_nonempty, other.multipliers_nonempty),
            paid_count_by_type=_add_bins(self.paid_count_by_type, other.paid_count_by_type),
            conflicts=_add_bins(self.conflicts, other.conflicts),
        )


def accumulate_fees(window: WindowInput) -> FeeWindow:
    fees: list[int] = []
    multipliers_all: Counter[str] = Counter()
    multipliers_nonempty: Counter[str] = Counter()
    paid_by_type: Counter[str] = Counter()
    paid_count_by_type: Counter[str] = Counter()
    nonempty = nonempty_unknown = detail = paid_count = paid_total = paid_missing = 0
    mismatch = unverified = 0
    for block in window.blocks:
        if block.total_fee is not None:
            fees.append(block.total_fee)
        if block.fee_multiplier is not None:
            multipliers_all[str(block.fee_multiplier)] += 1
        if not empty_judgement_known(block):
            nonempty_unknown += 1
        elif block.top_level_count:
            nonempty += 1
            if block.fee_multiplier is not None:
                multipliers_nonempty[str(block.fee_multiplier)] += 1
        if block.tx_stored:
            detail += 1
            if block.tx_fee_verified is False:
                mismatch += 1
            elif block.tx_fee_verified is None:
                unverified += 1
            for tx in window.transactions.get(block.height, ()):
                if tx.placement != TOP_LEVEL:
                    continue
                if tx.actual_fee is None:
                    paid_missing += 1
                    continue
                key = type_key(tx.transaction_type)
                paid_count += 1
                paid_total += tx.actual_fee
                paid_by_type[key] += tx.actual_fee
                paid_count_by_type[key] += 1
    return FeeWindow(
        block_count=len(window.blocks),
        fee_valid_count=len(fees),
        fee_total=sum(fees),
        multiplier_valid_count=sum(multipliers_all.values()),
        nonempty_count=nonempty,
        nonempty_valid_count=sum(multipliers_nonempty.values()),
        nonempty_unknown_count=nonempty_unknown,
        detail_block_count=detail,
        paid_count=paid_count,
        paid_total=paid_total,
        paid_missing_count=paid_missing,
        fee_mismatch_block_count=mismatch,
        fee_unverified_block_count=unverified,
        paid_total_by_type=dict(sorted(paid_by_type.items())),
        multipliers_all=dict(sorted(multipliers_all.items(), key=lambda item: int(item[0]))),
        multipliers_nonempty=dict(
            sorted(multipliers_nonempty.items(), key=lambda item: int(item[0]))
        ),
        paid_count_by_type=dict(sorted(paid_count_by_type.items())),
        conflicts=count_conflicts(window.blocks),
    )


# ---- 窓全体 -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BaseWindow:
    """基礎窓1個の中間値と時刻境界の品質。"""

    start_ms: int
    end_ms: int
    quality: WindowQuality
    blocks: BlockWindow
    difficulty: DifficultyWindow
    transactions: TransactionWindow
    fees: FeeWindow


def accumulate_window(window: WindowInput) -> BaseWindow:
    if window.end_ms <= window.start_ms:
        raise ValueError("invalid window")
    for block in window.blocks:
        ts = block.timestamp_utc_ms
        if ts is None or not window.start_ms <= ts < window.end_ms:
            raise ValueError("block outside window")
    return BaseWindow(
        start_ms=window.start_ms,
        end_ms=window.end_ms,
        quality=window_quality(window),
        blocks=accumulate_blocks(window),
        difficulty=accumulate_difficulty(window),
        transactions=accumulate_transactions(window),
        fees=accumulate_fees(window),
    )
