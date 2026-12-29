"""coverage区間の分割置換・隣接結合・劣化防止（P03-02、保存設計6.1）。"""

import pytest

from symbol_network_report.storage.progress import Segment, merge_adjacent, overlay


def seg(start, end, state, run="r1"):
    return Segment(start, end, "acquired", state, run, "{}")


def spans(segments):
    return [(s.start, s.end, s.completeness) for s in segments]


def test_split_replace_and_merge():
    base = [seg(1, 10, "complete")]
    result = overlay(base, [seg(4, 6, "mismatch")])
    assert spans(result) == [(1, 3, "complete"), (4, 6, "mismatch"), (7, 10, "complete")]
    healed = overlay(result, [seg(4, 6, "complete")])
    assert spans(healed) == [(1, 10, "complete")]  # 同じ状態・実行・根拠の隣接は結合


def test_gap_or_unverified_does_not_degrade_complete():
    base = [seg(1, 5, "complete")]
    result = overlay(base, [seg(3, 8, "gap", "r2")])
    assert spans(result) == [(1, 5, "complete"), (6, 8, "gap")]
    result = overlay(base, [seg(1, 5, "unverified", "r2")])
    assert spans(result) == [(1, 5, "complete")]


def test_different_runs_are_not_merged():
    result = overlay([seg(1, 5, "complete")], [seg(6, 8, "complete", "r2")])
    assert spans(result) == [(1, 5, "complete"), (6, 8, "complete")]


def test_overlap_is_rejected():
    with pytest.raises(ValueError):
        merge_adjacent([seg(1, 5, "complete"), seg(5, 6, "gap")])
