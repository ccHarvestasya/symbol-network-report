import pytest

from symbol_network_report.core import quality
from symbol_network_report.core.identifiers import NetworkIdentifier
from symbol_network_report.core.quality import (
    ACQUISITION_REASON_CODES,
    REFERENCE_REASON_CODES,
    Acquisition,
    Completeness,
    Disposition,
    Finality,
    Freshness,
    Issue,
    Outcome,
    QualityError,
    Severity,
    Source,
    exit_code_for,
    parse_state,
    representative_unavailable_outcome,
)
from symbol_network_report.core.ranges import HeightRange


def test_state_vocabularies_match_frozen_contract():
    """5軸の状態名が取得設計7.2の固定語彙と一致すること。"""
    assert {s.value for s in Acquisition} == {
        "acquired",
        "not_acquired",
        "failed",
        "out_of_retention",
    }
    assert {s.value for s in Completeness} == {
        "complete",
        "partial",
        "gap",
        "mismatch",
        "not_computable",
        "unverified",
    }
    assert {s.value for s in Finality} == {"finalized", "provisional", "revoked", "not_applicable"}
    assert {s.value for s in Freshness} == {"normal", "delayed", "unknown"}
    assert len(Outcome) == 10


def test_reason_code_sets_are_disjoint_lower_snake_case():
    """取得理由と参照理由が衝突せず、すべてlower_snake_caseであること。"""
    assert not ACQUISITION_REASON_CODES & REFERENCE_REASON_CODES
    assert len(ACQUISITION_REASON_CODES) == 58
    for code in ACQUISITION_REASON_CODES | REFERENCE_REASON_CODES:
        assert code.isascii() and code == code.lower() and " " not in code


def test_parse_state_rejects_unknown_values():
    """保存値の未知の状態名・大文字違いを正常値として扱わないこと。"""
    assert parse_state(Finality, "finalized") is Finality.FINALIZED
    for value in ("Finalized", "final", None, 1):
        with pytest.raises(QualityError):
            parse_state(Finality, value)


def test_issue_accepts_valid_fields(monkeypatch):
    """固定コード・登録済みラベル・範囲・件数を持つIssueを作れること。"""
    monkeypatch.setattr(quality, "ISSUE_OPERATIONS", frozenset({"blocks_by_height"}))
    monkeypatch.setattr(quality, "ISSUE_FIELD_PATHS", frozenset({"block.meta.hash"}))
    issue = Issue(
        code="block_missing",
        severity=Severity.ERROR,
        disposition=Disposition.DEFER,
        source=Source.MONGO,
        operation="blocks_by_height",
        network=NetworkIdentifier.MAINNET,
        generation_id=bytes(32),
        height_range=HeightRange(10, 20),
        scope="combined",
        field="block.meta.hash",
        affected_count=0,
    )
    assert issue.affected_count == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"operation": "unregistered_operation"},
        {"operation": "https://user:secret@node.example:3000/blocks"},
        {"scope": "API"},
        {"scope": "snapshot"},
        {"field": "block.meta.unregistered"},
        {"field": "password=hunter2"},
        {"field": ""},
        {"scope": b"api"},
    ],
)
def test_issue_rejects_unregistered_labels(monkeypatch, overrides):
    """操作名・scope・フィールドパスは登録済み語彙だけを受け付け、ASCIIの任意文字列を通さないこと。"""
    monkeypatch.setattr(quality, "ISSUE_OPERATIONS", frozenset({"blocks_by_height"}))
    monkeypatch.setattr(quality, "ISSUE_FIELD_PATHS", frozenset({"block.meta.hash"}))
    values = {"code": "timeout", "severity": Severity.WARNING, "disposition": Disposition.CONTINUE}
    values.update(overrides)
    with pytest.raises(QualityError):
        Issue(**values)


def test_issue_label_vocabularies_are_safe_identifiers():
    """語彙に登録する値自体が固定の識別子形式に収まること（追加時の取り違え防止）。"""
    for label in quality.ISSUE_OPERATIONS | quality.ISSUE_SCOPES:
        assert quality.ISSUE_LABEL_PATTERN.fullmatch(label), label
    for path in quality.ISSUE_FIELD_PATHS:
        assert quality.ISSUE_FIELD_PATH_PATTERN.fullmatch(path), path


@pytest.mark.parametrize(
    "overrides",
    [
        {"code": "unknown_code"},
        {"code": "Block_Missing"},
        {"severity": "error"},
        {"disposition": "stop"},
        {"source": "mongodb"},
        {"network": 0x68},
        {"generation_id": bytes(31)},
        {"affected_count": -1},
        {"affected_count": True},
        {"field": "本文"},
        {"height_range": (1, 2)},
    ],
)
def test_issue_rejects_invalid_fields(overrides):
    """未知コード・未知状態・不正な識別子や件数を持つIssueを拒否すること。"""
    values = {"code": "timeout", "severity": Severity.WARNING, "disposition": Disposition.CONTINUE}
    values.update(overrides)
    with pytest.raises((QualityError, ValueError)):
        Issue(**values)


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        (Outcome.SUCCESS, 0),
        (Outcome.PARTIAL_RESULT, 0),
        (Outcome.NO_MATCHES, 0),
        (Outcome.INVALID_INPUT, 2),
        (Outcome.UNKNOWN_METRIC, 2),
        (Outcome.UNSUPPORTED_CONDITION, 2),
        (Outcome.OUT_OF_RETENTION, 3),
        (Outcome.NOT_ACQUIRED, 3),
        (Outcome.TEMPORARILY_UNAVAILABLE, 4),
        (Outcome.FAILED, 5),
    ],
)
def test_exit_codes(outcome, code):
    """outcomeと終了コードの固定対応（参照設計5.1）。"""
    assert exit_code_for(outcome) == code


def test_representative_unavailable_outcome_precedence():
    """全行利用不能時はfailed > temporarily_unavailable > not_acquired > out_of_retentionで選ぶこと。"""
    assert (
        representative_unavailable_outcome([Outcome.OUT_OF_RETENTION, Outcome.NOT_ACQUIRED])
        is Outcome.NOT_ACQUIRED
    )
    assert (
        representative_unavailable_outcome([Outcome.TEMPORARILY_UNAVAILABLE, Outcome.FAILED])
        is Outcome.FAILED
    )
    with pytest.raises(QualityError):
        representative_unavailable_outcome([Outcome.SUCCESS, Outcome.FAILED])
    with pytest.raises(QualityError):
        representative_unavailable_outcome([])
