"""Exact mergeable states compared with an independent calculation over raw documents."""

import json
import random
from collections import Counter
from fractions import Fraction
from statistics import pvariance

import pytest

from sim_chain import SimChain
from symbol_network_report.intermediate import (
    HOUR_MS,
    HourState,
    Moments,
    StateError,
    decode_state,
    encode_state,
    summarize_chunk,
)
from symbol_network_report.metrics import (
    METRICS,
    Metric,
    MetricError,
    catalog,
    compute_metrics,
    definitions_digest,
    validate_registry,
)
from test_chunks import verify


def combine(chain: SimChain, edges: list[int]) -> dict[int, HourState]:
    """Sequential merge of chunks ending at the given heights."""
    states: dict[int, HourState] = {}
    low = edges[0] + 1
    for high in edges[1:]:
        for hour, state in summarize_chunk(verify(chain, low, high), chain.epoch).items():
            states.setdefault(hour, HourState()).merge(state)
        low = high + 1
    return states


def total(states: dict[int, HourState]) -> HourState:
    result = HourState()
    for _hour, state in sorted(states.items()):
        result.merge(state)
    return result


def encoded(states: dict[int, HourState]) -> dict[int, str]:
    return {hour: encode_state(state) for hour, state in states.items()}


def test_independent_reference_calculation() -> None:
    chain = SimChain()
    values = compute_metrics(total(combine(chain, [1, 50])))
    blocks = [row["block"] for row in chain.blocks[1:50]]
    before = [row["block"] for row in chain.blocks[:49]]
    intervals = [b["timestamp"] - a["timestamp"] for a, b in zip(before, blocks, strict=True)]
    rows = [row for row in chain.transactions if 2 <= row["meta"]["height"] <= 50]
    children = [row for row in rows if "aggregateId" in row["meta"]]
    top = [row for row in rows if "aggregateId" not in row["meta"]]
    parents = [row for row in top if row["transaction"]["type"] in (0x4141, 0x4241)]
    assert values["block.count"] == 49
    assert values["block.interval.sum"] == sum(intervals)
    assert values["block.interval.min"] == min(intervals)
    assert values["block.interval.max"] == max(intervals)
    assert values["block.interval.mean"] == Fraction(sum(intervals), 49)
    assert values["block.interval.variance"] == pvariance([Fraction(i) for i in intervals])
    difficulty = [int(b["difficulty"]) % (1 << 64) for b in blocks]
    assert values["difficulty.sum"] == sum(difficulty)
    assert values["difficulty.max"] == max(difficulty) > 1 << 63
    assert (values["difficulty.first"], values["difficulty.last"]) == (
        difficulty[0],
        difficulty[-1],
    )
    prior = [int(b["difficulty"]) % (1 << 64) for b in before]
    weighted = sum(d * ms for d, ms in zip(prior, intervals, strict=True))
    assert values["difficulty.time_weighted_mean"] == Fraction(weighted, sum(intervals))
    assert values["transaction.top_level.count"] == len(top)
    assert values["transaction.aggregate.count"] == len(parents)
    assert values["transaction.embedded.count"] == len(children)
    assert values["transaction.operation.count"] == len(top) - len(parents) + len(children)
    assert values["transaction.entity.count"] == len(rows)
    assert values["transaction.unknown_type.count"] == sum(
        row["transaction"]["type"] == 0x7F7F for row in rows
    )
    multiplier = {b["height"]: b["feeMultiplier"] for b in blocks}
    fee = sum(row["transaction"]["size"] * multiplier[row["meta"]["height"]] for row in top)
    assert values["fee.total"] == fee
    used = {row["meta"]["height"] for row in top}
    assert values["block_usage.nonempty.count"] == len(used)
    assert values["block_usage.empty.ratio"] + values["block_usage.nonempty.ratio"] == 1
    assert values["block.size.sum"] == sum(b["size"] for b in blocks)


def test_hour_attribution_and_weight_split() -> None:
    chain = SimChain()
    states = combine(chain, [1, 50])
    offset = chain.epoch * 1000
    expected = Counter(
        (row["block"]["timestamp"] + offset) // HOUR_MS * HOUR_MS for row in chain.blocks[1:50]
    )
    assert {hour: s.blocks for hour, s in states.items() if s.blocks} == expected
    hours = sorted(states)
    # Every hour strictly inside the covered time is completely weighted.
    assert all(states[hour].weighted_ms == HOUR_MS for hour in hours[1:-1])
    assert sum(s.weighted_ms for s in states.values()) == (
        chain.blocks[49]["block"]["timestamp"] - chain.blocks[0]["block"]["timestamp"]
    )


def test_long_gap_keeps_verified_empty_hours() -> None:
    chain = SimChain(tip=60, step_ms=5 * HOUR_MS)
    states = combine(chain, [1, 10])
    empty = [state for state in states.values() if not state.blocks]
    assert len(empty) > 20
    for state in empty:
        values = compute_metrics(decode_state(encode_state(state)))
        assert values["block.count"] == 0
        assert values["block.interval.mean"] is None
        assert values["block_usage.empty.ratio"] is None
        assert values["difficulty.time_weighted_mean"] is not None


@pytest.mark.parametrize("seed", range(6))
def test_chunk_width_does_not_change_states(seed: int) -> None:
    chain = SimChain()
    whole = encoded(combine(chain, [0, 50]))
    cuts = sorted(random.Random(seed).sample(range(1, 50), seed * 7 + 1))
    assert encoded(combine(chain, [0, *cuts, 50])) == whole
    if seed == 0:
        assert encoded(combine(chain, list(range(51)))) == whole


def test_genesis_has_no_interval() -> None:
    values = compute_metrics(total(combine(SimChain(), [0, 1])))
    assert values["block.count"] == 1
    assert values["block.interval.count"] == 0
    assert values["block.interval.mean"] is None
    assert values["difficulty.time_weighted_mean"] is None
    assert values["difficulty.variance"] == 0


def test_merge_requires_adjacent_order() -> None:
    chain = SimChain()
    states = [total(combine(chain, edges)) for edges in ([1, 10], [10, 20], [20, 30])]
    with pytest.raises(StateError, match="adjacent"):
        states[0].merge(states[2])
    with pytest.raises(StateError, match="adjacent"):
        states[1].merge(states[0])
    with pytest.raises(StateError, match="adjacent"):
        states[0].merge(states[0])


def test_round_trip_preserves_large_integers() -> None:
    state = total(combine(SimChain(), [1, 50]))
    text = encode_state(state)
    assert decode_state(text) == state
    document = json.loads(text)
    assert all(type(v) is not float for v in document.values())
    assert int(document["difficulty"][2]) > 1 << 128


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("blocks", "48"),
        ("blocks", 49),
        ("blocks", "049"),
        ("blocks", "-1"),
        ("state_version", "2"),
        ("first_height", None),
        ("standalone", "1"),
        ("top_types", {}),
        ("top_types", []),
        ("difficulty", ["1", "2"]),
        ("difficulty", ["49", "0", "0", None, None]),
        ("weighted_ms", "1.5"),
        ("total_fee", "９"),
    ],
)
def test_tampered_state_rejected(name: str, value: object) -> None:
    document = json.loads(encode_state(total(combine(SimChain(), [1, 50]))))
    document[name] = value
    with pytest.raises(StateError):
        decode_state(json.dumps(document, sort_keys=True, separators=(",", ":")))


def test_unknown_or_noncanonical_documents_rejected() -> None:
    text = encode_state(HourState())
    for bad in ("", "[]", "{", text + " ", text[:-1] + ',"extra":"1"}'):
        with pytest.raises(StateError):
            decode_state(bad)


def test_moment_checks() -> None:
    moments = Moments()
    moments.check()
    for value in (3, 1, 2):
        moments.add(value)
    assert (moments.count, moments.total, moments.squares) == (3, 6, 14)
    assert (moments.minimum, moments.maximum) == (1, 3)
    for bad in (Moments(0, 1), Moments(1, 1, 1, None, None), Moments(2, 4, 1, 1, 3)):
        with pytest.raises(StateError):
            bad.check()


def test_registry_is_complete_and_versioned() -> None:
    order = validate_registry()
    assert set(order) == set(METRICS) == set(compute_metrics(HourState()))
    for name in METRICS:
        assert all(order.index(dep) < order.index(name) for dep in METRICS[name].dependencies)
    assert len(definitions_digest()) == 32
    assert json.loads(json.dumps(catalog()))["metrics"]


def test_definition_digest_tracks_meaning(monkeypatch: pytest.MonkeyPatch) -> None:
    before = definitions_digest()
    monkeypatch.setattr("symbol_network_report.metrics.CLASSIFICATION_VERSION", "2")
    assert definitions_digest() != before


def metric(name: str, *dependencies: str, **changes: object) -> Metric:
    values = {
        "metric_id": name,
        "name_ja": "n",
        "formula": "f",
        "unit": "count",
        "value_type": "integer",
        "aggregation": "additive",
        "dependencies": dependencies,
        **changes,
    }
    return Metric(**values)


@pytest.mark.parametrize(
    ("rows", "computes", "code"),
    [
        ((metric("a.b"), metric("a.b")), {"a.b"}, "duplicate"),
        ((metric("a.b", "a.c"),), {"a.b"}, "unknown"),
        ((metric("a.b", "a.c"), metric("a.c", "a.b")), {"a.b", "a.c"}, "circular"),
        ((metric("a.b"),), set(), "calculation"),
        ((metric("Bad"),), {"Bad"}, "invalid"),
        ((metric("a.b", value_type="float"),), {"a.b"}, "invalid"),
        ((metric("a.b", definition_version="0"),), {"a.b"}, "invalid"),
        ((metric("a.b", unit=""),), {"a.b"}, "invalid"),
    ],
)
def test_invalid_registry(rows: tuple, computes: set, code: str) -> None:
    with pytest.raises(MetricError, match=code):
        validate_registry(rows, computes)
