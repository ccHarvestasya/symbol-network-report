"""Calendar, half-open boundary, and finality checks on synthetic evidence."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from symbol_network_report.chain_identity import (
    ChainCheckError,
    ChainIdentity,
    FinalizationObservation,
    FinalizedAnchor,
)
from symbol_network_report.chain_registry import Generation
from symbol_network_report.models import NORMAL_BLOCK, TESTNET, BlockIdentity, BlockRecord
from symbol_network_report.periods import (
    BoundaryBlock,
    DateTimePeriod,
    HeightPeriod,
    PeriodBoundaries,
    PeriodError,
    from_unix_ms,
    local_to_utc,
    period_timestamps,
    preset_period,
    resolve_datetime_period,
    resolve_height_period,
    to_unix_ms,
)

NOW = datetime(2026, 11, 29, tzinfo=UTC)
EPOCH = 1667250467
IDENTITY = ChainIdentity(TESTNET, b"s" * 32, (1).to_bytes(32, "big"))
GENERATION = Generation(IDENTITY, 1, EPOCH, NOW, NOW, "ticket-1")


def finalized(height: int = 100) -> FinalizationObservation:
    anchor = FinalizedAnchor(IDENTITY.chain_id, height, height.to_bytes(32, "big"))
    return FinalizationObservation(TESTNET, anchor, height + 20, 1, 1, NOW)


def block(height: int, timestamp: int | None = None) -> BlockRecord:
    return BlockRecord(
        height=height,
        timestamp_ms=height * 1000 if timestamp is None else timestamp,
        block_hash=height.to_bytes(32, "big"),
        previous_block_hash=(height - 1).to_bytes(32, "big"),
        network_identifier=TESTNET,
        block_type=NORMAL_BLOCK,
        version=1,
        difficulty=1,
        signer_public_key=b"k" * 32,
        beneficiary_address=b"a" * 24,
        transaction_count=0,
        total_transaction_count=0,
        fee_multiplier=0,
        total_fee=0,
        size=376,
        importance=None,
    )


def edge(height: int, timestamp: int | None = None) -> BoundaryBlock:
    row = block(height, timestamp)
    return BoundaryBlock(row, BlockIdentity(height, TESTNET, row.block_hash))


def period(start: int, end: int) -> DateTimePeriod:
    """Period expressed in Symbol timestamps."""
    offset = EPOCH * 1000
    return DateTimePeriod(from_unix_ms(start + offset), from_unix_ms(end + offset))


def edges(before: int, first: int, last: int, after: int) -> PeriodBoundaries:
    return PeriodBoundaries(edge(before), edge(first), edge(last), edge(after))


def test_phase0_week_vector() -> None:
    week = preset_period("week", date(2026, 11, 18))
    assert week.start == datetime(2026, 11, 14, 15, tzinfo=UTC)
    assert week.end == datetime(2026, 11, 21, 15, tzinfo=UTC)
    assert week.label == "2026-11-15"
    assert period_timestamps(week, GENERATION) == (127417933000, 128022733000)
    main = replace(GENERATION, epoch_adjustment_seconds=1615853185)
    assert period_timestamps(week, main) == (178815215000, 179420015000)


@pytest.mark.parametrize("day", [15, 16, 21])
def test_sunday_to_saturday_belong_to_one_week(day: int) -> None:
    assert preset_period("week", date(2026, 11, day)).label == "2026-11-15"


def test_next_sunday_starts_next_week() -> None:
    assert preset_period("week", date(2026, 11, 22)).label == "2026-11-22"


@pytest.mark.parametrize(
    ("kind", "first", "after"),
    [
        ("day", date(2024, 2, 29), date(2024, 3, 1)),
        ("month", date(2024, 2, 1), date(2024, 3, 1)),
        ("quarter", date(2024, 1, 1), date(2024, 4, 1)),
        ("year", date(2024, 1, 1), date(2025, 1, 1)),
    ],
)
def test_calendar_presets(kind: str, first: date, after: date) -> None:
    result = preset_period(kind, date(2024, 2, 29))
    tokyo = timezone(timedelta(hours=9))
    assert result.start == datetime(first.year, first.month, first.day, tzinfo=tokyo)
    assert result.end == datetime(after.year, after.month, after.day, tzinfo=tokyo)


def test_december_rolls_over() -> None:
    assert preset_period("month", date(2026, 12, 31)).end == datetime(2026, 12, 31, 15, tzinfo=UTC)
    assert preset_period("quarter", date(2026, 12, 1)).label == "2026-10-01"


@pytest.mark.parametrize(("day", "hours"), [((2026, 3, 8), 23), ((2026, 11, 1), 25)])
def test_dst_days_use_elapsed_time(day: tuple, hours: int) -> None:
    result = preset_period("day", date(*day), "America/New_York")
    assert result.duration_ms == hours * 3_600_000


def test_midnight_gap_starts_at_transition() -> None:
    # Midnight does not exist on this local date; the day starts at 01:00.
    result = preset_period("day", date(2018, 11, 4), "America/Sao_Paulo")
    assert result.start == datetime(2018, 11, 4, 3, tzinfo=UTC)
    assert result.duration_ms == 23 * 3_600_000


def test_wall_clock_gap_and_fold_are_rejected() -> None:
    zone = "America/New_York"
    with pytest.raises(PeriodError, match="nonexistent"):
        local_to_utc(datetime(2026, 3, 8, 2, 30), zone)
    with pytest.raises(PeriodError, match="ambiguous"):
        local_to_utc(datetime(2026, 11, 1, 1, 30), zone)
    assert local_to_utc(datetime(2026, 1, 1)) == datetime(2025, 12, 31, 15, tzinfo=UTC)
    with pytest.raises(PeriodError, match="naive"):
        local_to_utc(NOW)


def test_hour_preset() -> None:
    result = preset_period("hour", date(2026, 11, 15), hour=23)
    assert result.duration_ms == 3_600_000
    assert result.start == datetime(2026, 11, 15, 14, tzinfo=UTC)


@pytest.mark.parametrize(
    ("kind", "kwargs"), [("hour", {}), ("hour", {"hour": 24}), ("day", {"hour": 1}), ("decade", {})]
)
def test_invalid_preset(kind: str, kwargs: dict) -> None:
    with pytest.raises(PeriodError, match="invalid_period_preset"):
        preset_period(kind, date(2026, 1, 1), **kwargs)


def test_invalid_calendar_inputs() -> None:
    with pytest.raises(PeriodError, match="unknown_timezone"):
        preset_period("day", date(2026, 1, 1), "../etc/passwd")
    with pytest.raises(PeriodError, match="local_date"):
        preset_period("day", NOW)
    with pytest.raises(PeriodError, match="invalid_period_preset"):
        preset_period("day", date.max)


def test_time_precision_and_order() -> None:
    assert to_unix_ms(datetime(1970, 1, 1, 0, 0, 0, 1000, tzinfo=UTC)) == 1
    with pytest.raises(PeriodError, match="precision"):
        to_unix_ms(datetime(2026, 1, 1, 0, 0, 0, 1, tzinfo=UTC))
    with pytest.raises(PeriodError, match="timezone_required"):
        DateTimePeriod(datetime(2026, 1, 1), NOW)
    with pytest.raises(PeriodError, match="reversed"):
        DateTimePeriod(NOW, NOW)


def test_period_before_chain() -> None:
    with pytest.raises(PeriodError, match="precedes_chain"):
        period_timestamps(period(-1, 10), GENERATION)


def test_half_open_boundaries() -> None:
    result = resolve_datetime_period(
        period(10_000, 20_000), edges(9, 10, 19, 20), GENERATION, finalized()
    )
    assert (result.first_height, result.last_height, result.expected_blocks) == (10, 19, 10)
    assert result.denominator_ms == 10_000


def test_verified_empty_period() -> None:
    result = resolve_datetime_period(
        period(9_001, 10_000), edges(9, 10, 9, 10), GENERATION, finalized()
    )
    assert result.expected_blocks == 0
    assert result.first_height is None
    assert result.denominator_ms == 999


def test_period_starting_at_genesis() -> None:
    rows = PeriodBoundaries(None, edge(1, 0), edge(1, 0), edge(2))
    result = resolve_datetime_period(period(0, 1_000), rows, GENERATION, finalized())
    assert (result.first_height, result.last_height, result.before) == (1, 1, None)


@pytest.mark.parametrize("cap", [19, 5])
def test_unfinalized_end_is_deferred(cap: int) -> None:
    with pytest.raises(PeriodError, match="boundary_not_finalized") as exc:
        resolve_datetime_period(
            period(10_000, 20_000), edges(9, 10, 19, 20), GENERATION, finalized(cap)
        )
    assert exc.value.disposition == "deferred"


@pytest.mark.parametrize("name", ["first", "after"])
def test_missing_following_block_is_deferred(name: str) -> None:
    rows = replace(edges(9, 10, 19, 20), **{name: None})
    with pytest.raises(PeriodError) as exc:
        resolve_datetime_period(period(10_000, 20_000), rows, GENERATION, finalized())
    assert exc.value.disposition == "deferred"


def test_missing_predecessor_is_not_treated_as_genesis() -> None:
    rows = replace(edges(9, 10, 19, 20), before=None)
    with pytest.raises(PeriodError, match="evidence_missing") as exc:
        resolve_datetime_period(period(10_000, 20_000), rows, GENERATION, finalized())
    assert exc.value.disposition == "deferred"


@pytest.mark.parametrize(
    ("rows", "code"),
    [
        (edges(8, 10, 19, 20), "link"),
        (edges(9, 10, 18, 20), "link"),
        (edges(9, 10, 19, 19), "time_mismatch"),
        (edges(10, 10, 19, 20), "time_mismatch"),
        (replace(edges(9, 10, 19, 20), last=None), "time_mismatch"),
        (replace(edges(9, 10, 19, 20), first=edge(10, 9_000)), "time_mismatch"),
    ],
)
def test_inconsistent_boundaries_block(rows: PeriodBoundaries, code: str) -> None:
    with pytest.raises(PeriodError, match=code) as exc:
        resolve_datetime_period(period(10_000, 20_000), rows, GENERATION, finalized())
    assert exc.value.disposition == "blocked"


def test_empty_period_requires_one_adjacent_pair() -> None:
    with pytest.raises(PeriodError, match="empty_period_mismatch"):
        resolve_datetime_period(period(9_001, 10_000), edges(9, 10, 9, 11), GENERATION, finalized())


def test_rest_conflict_blocks_and_missing_defers() -> None:
    rows = edges(9, 10, 19, 20)
    bad = replace(rows.first, rest=BlockIdentity(10, TESTNET, b"x" * 32))
    with pytest.raises(PeriodError, match="hash_mismatch"):
        resolve_datetime_period(
            period(10_000, 20_000), replace(rows, first=bad), GENERATION, finalized()
        )
    missing = replace(rows.first, rest=None)
    with pytest.raises(PeriodError, match="evidence_missing") as exc:
        resolve_datetime_period(
            period(10_000, 20_000), replace(rows, first=missing), GENERATION, finalized()
        )
    assert exc.value.disposition == "deferred"


def test_other_generation_rejected() -> None:
    other = replace(GENERATION, identity=replace(IDENTITY, nemesis_hash=b"z" * 32))
    with pytest.raises(PeriodError, match="finalization_chain_mismatch"):
        resolve_datetime_period(period(10_000, 20_000), edges(9, 10, 19, 20), other, finalized())


def test_nemesis_must_match_generation() -> None:
    other = block(1, 0)
    wrong = BoundaryBlock(
        replace(other, block_hash=b"w" * 32), BlockIdentity(1, TESTNET, b"w" * 32)
    )
    rows = PeriodBoundaries(None, wrong, wrong, edge(2))
    with pytest.raises(ChainCheckError, match="nemesis"):
        resolve_datetime_period(period(0, 1_000), rows, GENERATION, finalized())


def test_height_period() -> None:
    result = resolve_height_period(
        HeightPeriod(10, 20), edge(9), edge(20), GENERATION, finalized(20)
    )
    assert (result.expected_blocks, result.denominator_ms) == (11, 11_000)
    single = resolve_height_period(
        HeightPeriod(20, 20), edge(19), edge(20), GENERATION, finalized(20)
    )
    assert (single.expected_blocks, single.denominator_ms) == (1, 1_000)


def test_height_period_from_genesis_has_no_denominator() -> None:
    result = resolve_height_period(HeightPeriod(1, 5), None, edge(5), GENERATION, finalized())
    assert result.denominator_ms is None


def test_height_period_guards() -> None:
    with pytest.raises(PeriodError, match="height_not_finalized") as exc:
        resolve_height_period(HeightPeriod(1, 21), None, edge(21), GENERATION, finalized(20))
    assert exc.value.disposition == "deferred"
    with pytest.raises(PeriodError, match="evidence_missing"):
        resolve_height_period(HeightPeriod(10, 20), None, edge(20), GENERATION, finalized())
    with pytest.raises(PeriodError, match="boundary_height_mismatch"):
        resolve_height_period(HeightPeriod(10, 20), edge(8), edge(20), GENERATION, finalized())
    with pytest.raises(PeriodError, match="time_mismatch"):
        resolve_height_period(
            HeightPeriod(10, 20), edge(9), edge(20, 9_000), GENERATION, finalized()
        )
    for bad in ((2, 1), (0, 1), (True, 2), (1, 1 << 63)):
        with pytest.raises(ChainCheckError):
            HeightPeriod(*bad)
