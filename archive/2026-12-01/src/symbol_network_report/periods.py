"""Pure period arithmetic and boundary proof; no acquisition and no finality inference."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from symbol_network_report.chain_identity import (
    MAX_HEIGHT,
    ChainCheckError,
    FinalizationObservation,
    _check_block,
    _hash,
    _height,
)
from symbol_network_report.chain_registry import Generation
from symbol_network_report.models import BlockIdentity, BlockRecord

type Preset = Literal["hour", "day", "week", "month", "quarter", "year"]

DEFAULT_TIMEZONE = "Asia/Tokyo"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MILLISECOND = timedelta(milliseconds=1)


class PeriodError(ChainCheckError):
    """Fixed reason code with the same blocked/deferred distinction as chain checks."""


def to_unix_ms(value: datetime) -> int:
    """Exact integer milliseconds; finer precision is rejected, not rounded."""
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise PeriodError("timezone_required")
    quotient, remainder = divmod(value.astimezone(UTC) - _EPOCH, _MILLISECOND)
    if remainder:
        raise PeriodError("unsupported_time_precision")
    return quotient


def from_unix_ms(value: int) -> datetime:
    return _EPOCH + value * _MILLISECOND


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError, TypeError, OSError:
        raise PeriodError("unknown_timezone") from None


def local_to_utc(value: datetime, timezone: str = DEFAULT_TIMEZONE) -> datetime:
    """Resolve an explicit wall-clock value; gaps and folds must not be guessed."""
    if not isinstance(value, datetime) or value.tzinfo is not None:
        raise PeriodError("naive_local_time_required")
    zone = _zone(timezone)
    first, second = (value.replace(tzinfo=zone, fold=fold).astimezone(UTC) for fold in (0, 1))
    if first.astimezone(zone).replace(tzinfo=None) != value.replace(fold=0):
        raise PeriodError("nonexistent_local_time")
    if first != second:
        raise PeriodError("ambiguous_local_time")
    return first


def _day_start(day: date, zone: ZoneInfo) -> datetime:
    """First instant whose local date is the requested date, including DST midnight gaps."""
    local = datetime(day.year, day.month, day.day, tzinfo=zone)
    instant = local.astimezone(UTC)
    if instant.astimezone(zone).replace(tzinfo=None) == local.replace(tzinfo=None):
        return instant
    low = int((local.replace(fold=1).astimezone(UTC) - _EPOCH).total_seconds())
    high = int((instant - _EPOCH).total_seconds())
    while low < high:
        middle = (low + high) // 2
        if (_EPOCH + timedelta(seconds=middle)).astimezone(zone).date() >= day:
            high = middle
        else:
            low = middle + 1
    return _EPOCH + timedelta(seconds=low)


def _add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


@dataclass(frozen=True, slots=True)
class DateTimePeriod:
    """UTC half-open interval with its declared calendar."""

    start: datetime
    end: datetime
    kind: str = "custom"
    timezone: str | None = None
    label: str | None = None

    def __post_init__(self) -> None:
        start, end = to_unix_ms(self.start), to_unix_ms(self.end)
        if start >= end:
            raise PeriodError("empty_or_reversed_period")
        object.__setattr__(self, "start", self.start.astimezone(UTC))
        object.__setattr__(self, "end", self.end.astimezone(UTC))

    @property
    def duration_ms(self) -> int:
        return to_unix_ms(self.end) - to_unix_ms(self.start)


@dataclass(frozen=True, slots=True)
class HeightPeriod:
    """Inclusive height range."""

    first: int
    last: int

    def __post_init__(self) -> None:
        if _height(self.first) > _height(self.last):
            raise PeriodError("empty_or_reversed_period")


def preset_period(
    kind: Preset, containing: date, timezone: str = DEFAULT_TIMEZONE, *, hour: int | None = None
) -> DateTimePeriod:
    """Calendar period containing a local date; weeks start on Sunday."""
    if type(containing) is not date:
        raise PeriodError("local_date_required")
    zone = _zone(timezone)
    if (kind == "hour") != (hour is not None):
        raise PeriodError("invalid_period_preset")
    if kind == "hour":
        if type(hour) is not int or not 0 <= hour <= 23:
            raise PeriodError("invalid_period_preset")
        start = local_to_utc(datetime(*containing.timetuple()[:3], hour), timezone)
        label = f"{containing.isoformat()}T{hour:02d}"
        return DateTimePeriod(start, start + timedelta(hours=1), kind, timezone, label)
    try:
        if kind == "day":
            first, after = containing, containing + timedelta(days=1)
        elif kind == "week":
            first = containing - timedelta(days=(containing.weekday() + 1) % 7)
            after = first + timedelta(days=7)
        elif kind in ("month", "quarter", "year"):
            span = {"month": 1, "quarter": 3, "year": 12}[kind]
            first = date(containing.year, (containing.month - 1) // span * span + 1, 1)
            after = _add_months(first, span)
        else:
            raise PeriodError("invalid_period_preset")
        start, end = _day_start(first, zone), _day_start(after, zone)
    except OverflowError, ValueError:
        raise PeriodError("invalid_period_preset") from None
    return DateTimePeriod(start, end, kind, timezone, first.isoformat())


def period_timestamps(period: DateTimePeriod, generation: Generation) -> tuple[int, int]:
    """Symbol timestamps from the epoch approved for this generation."""
    offset = generation.epoch_adjustment_seconds * 1000
    start, end = to_unix_ms(period.start) - offset, to_unix_ms(period.end) - offset
    if start < 0:
        raise PeriodError("period_precedes_chain")
    if end > MAX_HEIGHT:
        raise PeriodError("period_out_of_range")
    return start, end


@dataclass(frozen=True, slots=True, repr=False)
class BoundaryBlock:
    """One boundary block observed in MongoDB with the REST identity of the same height."""

    block: BlockRecord
    rest: BlockIdentity | None


@dataclass(frozen=True, slots=True, repr=False)
class PeriodBoundaries:
    before: BoundaryBlock | None
    first: BoundaryBlock | None
    last: BoundaryBlock | None
    after: BoundaryBlock | None


@dataclass(frozen=True, slots=True, repr=False)
class ResolvedPeriod:
    """Proven range only; completeness of every inner height is checked per chunk."""

    chain_id: bytes
    requested: DateTimePeriod | HeightPeriod
    first_height: int | None
    last_height: int | None
    before: BlockRecord | None
    after: BlockRecord | None
    denominator_ms: int | None
    finalized: FinalizationObservation

    @property
    def expected_blocks(self) -> int:
        if self.first_height is None or self.last_height is None:
            return 0
        return self.last_height - self.first_height + 1


def _linked(parent: BlockRecord, child: BlockRecord) -> None:
    if (
        parent.height + 1 != child.height
        or parent.block_hash != child.previous_block_hash
        or parent.timestamp_ms >= child.timestamp_ms
    ):
        raise PeriodError("boundary_link_mismatch")


def _proven(
    item: BoundaryBlock, generation: Generation, finalized: FinalizationObservation
) -> BlockRecord:
    network = generation.identity.network_identifier
    block = item.block
    if block.height > finalized.anchor.height:
        raise PeriodError("boundary_not_finalized", "deferred")
    identity = BlockIdentity(block.height, block.network_identifier, block.block_hash)
    _check_block(identity, network, block.height)
    if item.rest is None:
        raise PeriodError("boundary_evidence_missing", "deferred")
    if _check_block(item.rest, network, block.height) != _hash(block.block_hash):
        raise PeriodError("boundary_hash_mismatch")
    if block.height == finalized.anchor.height and block.block_hash != finalized.anchor.block_hash:
        raise PeriodError("boundary_hash_mismatch")
    if block.height == 1 and block.block_hash != generation.identity.nemesis_hash:
        raise PeriodError("nemesis_hash_mismatch")
    return block


def _same_chain(generation: Generation, finalized: FinalizationObservation) -> bytes:
    chain = generation.identity.chain_id
    if finalized.anchor.chain_id != chain:
        raise PeriodError("finalization_chain_mismatch")
    return chain


def resolve_datetime_period(
    period: DateTimePeriod,
    boundaries: PeriodBoundaries,
    generation: Generation,
    finalized: FinalizationObservation,
) -> ResolvedPeriod:
    """Prove a half-open interval, including an empty one, from finalized neighbours."""
    chain = _same_chain(generation, finalized)
    start, end = period_timestamps(period, generation)
    rows = boundaries
    if rows.after is None or rows.first is None:
        # No block at or after the end (or start) exists yet: future or lagging source.
        raise PeriodError("boundary_not_finalized", "deferred")
    after = _proven(rows.after, generation, finalized)
    first = _proven(rows.first, generation, finalized)
    before = _proven(rows.before, generation, finalized) if rows.before else None
    last = _proven(rows.last, generation, finalized) if rows.last else None
    if after.timestamp_ms < end or first.timestamp_ms < start:
        raise PeriodError("boundary_time_mismatch")
    if before is None:
        if first.height != 1:
            raise PeriodError("boundary_evidence_missing", "deferred")
    else:
        if before.timestamp_ms >= start:
            raise PeriodError("boundary_time_mismatch")
        _linked(before, first)
    if first.timestamp_ms >= end:
        # Valid zero: the same finalized adjacent pair encloses the whole interval.
        if first != after or last != before:
            raise PeriodError("empty_period_mismatch")
        return ResolvedPeriod(
            chain, period, None, None, before, after, period.duration_ms, finalized
        )
    if last is None or not start <= last.timestamp_ms < end or last.height < first.height:
        raise PeriodError("boundary_time_mismatch")
    if last.height == first.height and last != first:
        raise PeriodError("boundary_hash_mismatch")
    _linked(last, after)
    return ResolvedPeriod(
        chain, period, first.height, last.height, before, after, period.duration_ms, finalized
    )


def resolve_height_period(
    period: HeightPeriod,
    before: BoundaryBlock | None,
    last: BoundaryBlock | None,
    generation: Generation,
    finalized: FinalizationObservation,
) -> ResolvedPeriod:
    """Inclusive range; its time denominator starts at the preceding block."""
    chain = _same_chain(generation, finalized)
    if period.last > finalized.anchor.height:
        raise PeriodError("height_not_finalized", "deferred")
    if last is None or (before is None and period.first > 1):
        raise PeriodError("boundary_evidence_missing", "deferred")
    end = _proven(last, generation, finalized)
    start = _proven(before, generation, finalized) if before else None
    if end.height != period.last or (start is not None and start.height != period.first - 1):
        raise PeriodError("boundary_height_mismatch")
    denominator = None
    if start is not None:
        if start.height + 1 == end.height:
            _linked(start, end)
        denominator = end.timestamp_ms - start.timestamp_ms
        if denominator <= 0:
            raise PeriodError("boundary_time_mismatch")
    return ResolvedPeriod(
        chain, period, period.first, period.last, start, None, denominator, finalized
    )
