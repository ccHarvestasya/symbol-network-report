"""中間集計・統計結果の系列・期間・改訂・採用head（P03-03/09、保存設計4）。

採用済み改訂は不変。候補の内容digest（値・品質・意味のある入力根拠・度数）が現行headと同じなら
改訂を増やさない。確定系列では、完全な採用値を不完全な候補で置換しない（一時的な取得失敗による
格下げを防ぐ）。ただし根拠の矛盾を確認した候補（mismatch）は採用し、旧値を正常と示し続けない。
暫定系列は現在の固定境界での最新の見え方であり、候補で置換する。採否は `plan_aggregate` が書込み
トランザクションの外で決め、`apply_aggregate` が採用先の不変を照合して保存する。
"""

import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import NamedTuple

from ..core.canonical import canonical_json, domain_digest
from ..core.quality import Acquisition, Completeness, Finality
from .codec import dump_json, load_json
from .errors import AdoptionConflict

PERIOD_KINDS = frozenset({"base15m", "fixed30m", "day", "week", "month", "custom"})
SERIES_KINDS = frozenset({"base", "metric", "comparison"})


def ensure_accumulator_definition(
    connection: sqlite3.Connection,
    accumulator_id: str,
    version: int,
    codec_version: int,
    contract: Mapping[str, object],
) -> None:
    text = dump_json(dict(contract))
    row = connection.execute(
        "SELECT codec_version, contract_json FROM accumulator_definitions "
        "WHERE accumulator_id = ? AND definition_version = ?",
        (accumulator_id, version),
    ).fetchone()
    if row is None:
        connection.execute(
            "INSERT INTO accumulator_definitions (accumulator_id, definition_version, codec_version, "
            "contract_json) VALUES (?, ?, ?, ?)",
            (accumulator_id, version, codec_version, text),
        )
    elif row != (codec_version, text):
        raise ValueError("accumulator definition changed without a new version")


def ensure_metric_definition(
    connection: sqlite3.Connection,
    metric_id: str,
    version: int,
    digest: bytes,
    unit_kind: str,
    value_kind: str,
    composition_kind: str,
    contract: Mapping[str, object],
) -> None:
    row = connection.execute(
        "SELECT definition_digest FROM metric_definitions WHERE metric_id = ? "
        "AND definition_version = ?",
        (metric_id, version),
    ).fetchone()
    if row is None:
        connection.execute(
            "INSERT INTO metric_definitions (metric_id, definition_version, definition_digest, "
            "unit_kind, value_kind, composition_kind, contract_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                metric_id,
                version,
                digest,
                unit_kind,
                value_kind,
                composition_kind,
                dump_json(dict(contract)),
            ),
        )
    elif row[0] != digest:
        raise ValueError("metric definition changed without a new version")


@dataclass(frozen=True, slots=True)
class SeriesKey:
    generation_id: bytes
    kind: str
    definition_key: str
    definition_version: int
    finality: Finality
    dimensions: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in SERIES_KINDS:
            raise ValueError("unknown series kind")
        if self.finality not in (Finality.FINALIZED, Finality.PROVISIONAL):
            raise ValueError("series finality must be finalized or provisional")

    def canonical(self) -> dict[str, object]:
        return {
            "generation_id": self.generation_id,
            "kind": self.kind,
            "definition_key": self.definition_key,
            "definition_version": self.definition_version,
            "finality": self.finality.value,
            "dimensions": dict(self.dimensions),
        }

    @property
    def digest(self) -> bytes:
        return domain_digest("aggregate_series", self.canonical())


def ensure_series(connection: sqlite3.Connection, key: SeriesKey) -> int:
    digest = key.digest
    row = connection.execute(
        "SELECT series_id, generation_id, kind, definition_key, definition_version, finality, "
        "dimensions_json FROM aggregate_series WHERE series_key = ?",
        (digest,),
    ).fetchone()
    expected = (
        key.generation_id,
        key.kind,
        key.definition_key,
        key.definition_version,
        key.finality.value,
        dump_json(dict(key.dimensions)),
    )
    if row is not None:
        if tuple(row[1:]) != expected:
            raise ValueError("series key digest collision")
        return row[0]
    cursor = connection.execute(
        "INSERT INTO aggregate_series (generation_id, kind, definition_key, definition_version, "
        "finality, dimensions_json, series_key) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (*expected, digest),
    )
    return cursor.lastrowid  # type: ignore[return-value]


def find_series(connection: sqlite3.Connection, key: SeriesKey) -> int | None:
    row = connection.execute(
        "SELECT series_id FROM aggregate_series WHERE series_key = ?", (key.digest,)
    ).fetchone()
    return None if row is None else row[0]


def _period_digest(series_key: bytes, start_ms: int, end_ms: int, period_kind: str) -> bytes:
    return domain_digest(
        "aggregate_period",
        {
            "series_key": series_key,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "period_kind": period_kind,
            "comparison": {},
        },
    )


def ensure_period(
    connection: sqlite3.Connection,
    series_id: int,
    key: SeriesKey,
    start_ms: int,
    end_ms: int,
    period_kind: str,
) -> int:
    if period_kind not in PERIOD_KINDS or end_ms <= start_ms:
        raise ValueError("invalid period")
    digest = _period_digest(key.digest, start_ms, end_ms, period_kind)
    row = connection.execute(
        "SELECT period_id, series_id, start_ms, end_ms, period_kind FROM aggregate_periods "
        "WHERE period_key = ?",
        (digest,),
    ).fetchone()
    if row is not None:
        if tuple(row[1:]) != (series_id, start_ms, end_ms, period_kind):
            raise ValueError("period key digest collision")
        return row[0]
    cursor = connection.execute(
        "INSERT INTO aggregate_periods (series_id, start_ms, end_ms, period_kind, "
        "comparison_key_json, period_key) VALUES (?, ?, ?, ?, ?, ?)",
        (series_id, start_ms, end_ms, period_kind, dump_json({}), digest),
    )
    return cursor.lastrowid  # type: ignore[return-value]


def find_period(
    connection: sqlite3.Connection, key: SeriesKey, start_ms: int, end_ms: int, period_kind: str
) -> int | None:
    row = connection.execute(
        "SELECT period_id FROM aggregate_periods WHERE period_key = ?",
        (_period_digest(key.digest, start_ms, end_ms, period_kind),),
    ).fetchone()
    return None if row is None else row[0]


@dataclass(frozen=True, slots=True)
class AggregateInput:
    """入力根拠。明細は安定論理キー、中間値は系列・期間の論理キーと改訂で記録する。"""

    input_kind: str
    stable_key: Mapping[str, object]
    input_revision: int | None
    input_digest: bytes | None
    range: Mapping[str, object]

    def canonical(self) -> dict[str, object]:
        return {
            "input_kind": self.input_kind,
            "stable_key": dict(self.stable_key),
            "input_revision": self.input_revision,
            "input_digest": self.input_digest,
            "range": dict(self.range),
        }


def _canonical_bins(bins: Mapping[str, Mapping[str, int]]) -> dict[str, dict[str, int]]:
    """度数の正準形。子表には0件の度数を保存しないため、0件と空の区分を除いて同一視する。"""
    result: dict[str, dict[str, int]] = {}
    for kind, items in sorted(bins.items()):
        present = {key: count for key, count in sorted(items.items()) if count}
        if present:
            result[kind] = present
    return result


@dataclass(frozen=True, slots=True)
class AggregateCandidate:
    acquisition: Acquisition
    completeness: Completeness
    value: object
    coverage: Mapping[str, object]
    evidence: Mapping[str, object]
    inputs: Sequence[AggregateInput]
    bins: Mapping[str, Mapping[str, int]] = field(default_factory=dict)

    @property
    def input_digest(self) -> bytes:
        return domain_digest("aggregate_input", [item.canonical() for item in self.inputs])

    def content(self) -> dict[str, object]:
        """改訂の同一性に使う内容。evidence（採用時の境界・実行等）は含めない。"""
        return {
            "acquisition": self.acquisition.value,
            "completeness": self.completeness.value,
            "value": self.value,
            "coverage": dict(self.coverage),
            "input_digest": self.input_digest,
            "bins": _canonical_bins(self.bins),
        }

    @property
    def content_digest(self) -> bytes:
        return domain_digest("aggregate_content", self.content())


class AdoptOutcome(StrEnum):
    ADOPTED = "adopted"
    UNCHANGED = "unchanged"
    KEPT = "kept"
    """確定系列で完全な採用値を不完全な候補から保護した。"""


@dataclass(frozen=True, slots=True)
class AggregateHead:
    aggregate_revision_id: int
    revision: int
    acquisition: Acquisition
    completeness: Completeness
    value: object
    coverage: Mapping[str, object]
    evidence: Mapping[str, object]
    content_digest: bytes
    bins: Mapping[str, Mapping[str, int]]


def read_head(connection: sqlite3.Connection, period_id: int) -> AggregateHead | None:
    row = connection.execute(
        "SELECT r.aggregate_revision_id, r.revision, r.acquisition, r.completeness, r.value_json, "
        "r.coverage_json, r.evidence_json, r.content_digest FROM aggregate_heads h "
        "JOIN aggregate_revisions r ON r.aggregate_revision_id = h.aggregate_revision_id "
        "WHERE h.period_id = ?",
        (period_id,),
    ).fetchone()
    if row is None:
        return None
    bins: dict[str, dict[str, int]] = {}
    for kind, key, count in connection.execute(
        "SELECT bin_kind, bin_key, count FROM aggregate_bins WHERE aggregate_revision_id = ? "
        "ORDER BY bin_kind, bin_key",
        (row[0],),
    ):
        bins.setdefault(kind, {})[key] = int(count)
    coverage = load_json(row[5])
    evidence = load_json(row[6])
    assert isinstance(coverage, dict) and isinstance(evidence, dict)
    return AggregateHead(
        aggregate_revision_id=row[0],
        revision=row[1],
        acquisition=Acquisition(row[2]),
        completeness=Completeness(row[3]),
        value=None if row[4] is None else load_json(row[4]),
        coverage=coverage,
        evidence=evidence,
        content_digest=row[7],
        bins=bins,
    )


def _same_content(head: AggregateHead, candidate: AggregateCandidate) -> bool:
    if head.content_digest != candidate.content_digest:
        return False
    # digest一致時は保持内容と照合する（衝突を正常な同一性と扱わない）。
    stored = {
        "acquisition": head.acquisition.value,
        "completeness": head.completeness.value,
        "value": head.value,
        "coverage": head.coverage,
        "bins": _canonical_bins(head.bins),
    }
    expected = candidate.content()
    expected.pop("input_digest")
    if canonical_json(stored) != canonical_json(expected):
        raise ValueError("aggregate content digest collision")
    return True


@dataclass(frozen=True, slots=True)
class AggregatePlan:
    """期間1件の採用計画。`head_revision_id` は計画時の採用先で、書込み開始後の照合に使う。"""

    key: SeriesKey
    start_ms: int
    end_ms: int
    period_kind: str
    candidate: AggregateCandidate
    outcome: AdoptOutcome
    head_revision_id: int | None
    revision: int
    """採用後に採用先となる改訂番号。"""


def plan_aggregate(
    connection: sqlite3.Connection,
    key: SeriesKey,
    start_ms: int,
    end_ms: int,
    period_kind: str,
    candidate: AggregateCandidate,
) -> AggregatePlan:
    """候補を現行headと比較し、採用計画を作る（読取りだけ）。"""
    period_id = find_period(connection, key, start_ms, end_ms, period_kind)
    head = None if period_id is None else read_head(connection, period_id)
    outcome = AdoptOutcome.ADOPTED
    revision = 1
    if head is not None:
        if _same_content(head, candidate):
            outcome = AdoptOutcome.UNCHANGED
        elif (
            key.finality is Finality.FINALIZED
            and head.completeness is Completeness.COMPLETE
            and candidate.completeness not in (Completeness.COMPLETE, Completeness.MISMATCH)
        ):
            outcome = AdoptOutcome.KEPT
        revision = head.revision
    if period_id is not None and outcome is AdoptOutcome.ADOPTED:
        revision = connection.execute(
            "SELECT coalesce(max(revision), 0) + 1 FROM aggregate_revisions WHERE period_id = ?",
            (period_id,),
        ).fetchone()[0]
    return AggregatePlan(
        key=key,
        start_ms=start_ms,
        end_ms=end_ms,
        period_kind=period_kind,
        candidate=candidate,
        outcome=outcome,
        head_revision_id=None if head is None else head.aggregate_revision_id,
        revision=revision,
    )


def apply_aggregate(
    connection: sqlite3.Connection, plan: AggregatePlan, run_id: str, now_ms: int
) -> AdoptOutcome:
    """計画時のheadが現在も採用先であることを照合し、改訂とheadを保存する。"""
    if not connection.in_transaction:
        raise RuntimeError("write transaction required")
    key, candidate = plan.key, plan.candidate
    period_id = find_period(connection, key, plan.start_ms, plan.end_ms, plan.period_kind)
    row = (
        None
        if period_id is None
        else connection.execute(
            "SELECT aggregate_revision_id FROM aggregate_heads WHERE period_id = ?", (period_id,)
        ).fetchone()
    )
    if (None if row is None else row[0]) != plan.head_revision_id:
        raise AdoptionConflict("input_changed")
    if plan.outcome is not AdoptOutcome.ADOPTED:
        return plan.outcome
    series_id = ensure_series(connection, key)
    period_id = ensure_period(
        connection, series_id, key, plan.start_ms, plan.end_ms, plan.period_kind
    )
    cursor = connection.execute(
        "INSERT INTO aggregate_revisions (period_id, revision, run_id, adopted_at_ms, state, "
        "acquisition, completeness, value_json, coverage_json, evidence_json, input_digest, "
        "content_digest) VALUES (?, ?, ?, ?, 'adopted', ?, ?, ?, ?, ?, ?, ?)",
        (
            period_id,
            plan.revision,
            run_id,
            now_ms,
            candidate.acquisition.value,
            candidate.completeness.value,
            dump_json(candidate.value),
            dump_json(dict(candidate.coverage)),
            dump_json(dict(candidate.evidence)),
            candidate.input_digest,
            candidate.content_digest,
        ),
    )
    revision_id = cursor.lastrowid
    for index, item in enumerate(candidate.inputs):
        connection.execute(
            "INSERT INTO aggregate_inputs (aggregate_revision_id, input_index, input_kind, "
            "stable_key_json, input_revision, input_digest, range_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                revision_id,
                index,
                item.input_kind,
                dump_json(dict(item.stable_key)),
                item.input_revision,
                item.input_digest,
                dump_json(dict(item.range)),
            ),
        )
    for kind, items in _canonical_bins(candidate.bins).items():
        for key, count in items.items():
            connection.execute(
                "INSERT INTO aggregate_bins (aggregate_revision_id, bin_kind, bin_key, count) "
                "VALUES (?, ?, ?, ?)",
                (revision_id, kind, key, str(count)),
            )
    connection.execute(
        "INSERT INTO aggregate_heads (period_id, aggregate_revision_id) VALUES (?, ?) "
        "ON CONFLICT (period_id) DO UPDATE SET aggregate_revision_id = excluded.aggregate_revision_id",
        (period_id, revision_id),
    )
    return AdoptOutcome.ADOPTED


def period_starts(
    connection: sqlite3.Connection, key: SeriesKey, start_ms: int | None, end_ms: int | None
) -> list[int]:
    """開始時刻が範囲内（両端を含む、Noneは無制限）で、採用先を持つ期間の開始時刻。"""
    query = (
        "SELECT p.start_ms FROM aggregate_series s JOIN aggregate_periods p "
        "ON p.series_id = s.series_id JOIN aggregate_heads h ON h.period_id = p.period_id "
        "WHERE s.series_key = ?"
    )
    params: list[object] = [key.digest]
    for condition, value in ((" AND p.start_ms >= ?", start_ms), (" AND p.start_ms <= ?", end_ms)):
        if value is not None:
            query += condition
            params.append(value)
    return [row[0] for row in connection.execute(query + " ORDER BY p.start_ms", params)]


def mismatched_periods(
    connection: sqlite3.Connection, key: SeriesKey
) -> Iterator[tuple[int, Mapping[str, object]]]:
    """採用先が不一致の期間の開始時刻とcoverage。"""
    for start_ms, coverage_json in connection.execute(
        "SELECT p.start_ms, r.coverage_json FROM aggregate_series s "
        "JOIN aggregate_periods p ON p.series_id = s.series_id "
        "JOIN aggregate_heads h ON h.period_id = p.period_id "
        "JOIN aggregate_revisions r ON r.aggregate_revision_id = h.aggregate_revision_id "
        "WHERE s.series_key = ? AND r.completeness = 'mismatch' ORDER BY p.start_ms",
        (key.digest,),
    ):
        coverage = load_json(coverage_json)
        assert isinstance(coverage, dict)
        yield start_ms, coverage


# ---- 暫定系列の固定境界 -----------------------------------------------------------------------


class SeriesBoundary(NamedTuple):
    """現行の暫定系列を構成した固定境界 (F, P) と、その実行。"""

    heights: tuple[int, int]
    run_id: str


def load_series_boundary(
    connection: sqlite3.Connection, generation_id: bytes
) -> SeriesBoundary | None:
    """現行の暫定系列の固定境界。暫定系列がまだなければNone。"""
    row = connection.execute(
        "SELECT finalized_height, provisional_ceiling, run_id FROM provisional_series_boundaries "
        "WHERE generation_id = ?",
        (generation_id,),
    ).fetchone()
    return None if row is None else SeriesBoundary((row[0], row[1]), row[2])


def save_series_boundary(
    connection: sqlite3.Connection,
    generation_id: bytes,
    boundary: tuple[int, int],
    run_id: str,
    now_ms: int,
) -> None:
    """境界の変化で影響する窓の再計算・待ち登録と同じトランザクションで更新する。"""
    if not connection.in_transaction:
        raise RuntimeError("write transaction required")
    connection.execute(
        "INSERT INTO provisional_series_boundaries (generation_id, finalized_height, "
        "provisional_ceiling, run_id, updated_at_ms) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (generation_id) DO UPDATE SET finalized_height = excluded.finalized_height, "
        "provisional_ceiling = excluded.provisional_ceiling, run_id = excluded.run_id, "
        "updated_at_ms = excluded.updated_at_ms",
        (generation_id, *boundary, run_id, now_ms),
    )


def revision_count(connection: sqlite3.Connection, period_id: int) -> int:
    return connection.execute(
        "SELECT count(*) FROM aggregate_revisions WHERE period_id = ?", (period_id,)
    ).fetchone()[0]
