import sqlite3

import pytest

from symbol_network_report.storage.connection import open_reader
from symbol_network_report.storage.errors import (
    CommitOutcomeUnknown,
    DataRevisionExhausted,
    TransactionError,
)
from symbol_network_report.storage.transaction import (
    bump_data_revision,
    read_transaction,
    write_transaction,
)


def revision(connection: sqlite3.Connection) -> int:
    return connection.execute("SELECT data_revision FROM reference_state").fetchone()[0]


def test_write_transaction_commits(writer):
    """正常終了した書込みトランザクションがコミットされること。"""
    with write_transaction(writer):
        assert bump_data_revision(writer) == 1
    assert not writer.in_transaction
    assert revision(writer) == 1


def test_write_transaction_rolls_back_all_changes_on_error(writer):
    """途中で例外が起きた場合、同じトランザクション内の全変更が取り消されること。"""
    with write_transaction(writer):
        bump_data_revision(writer)
    with pytest.raises(RuntimeError), write_transaction(writer):
        bump_data_revision(writer)
        writer.execute("UPDATE reference_state SET last_change_seq = 9")
        raise RuntimeError("injected failure")
    assert not writer.in_transaction
    assert writer.execute(
        "SELECT data_revision, last_change_seq FROM reference_state"
    ).fetchone() == (
        1,
        0,
    )


def test_constraint_violation_keeps_previous_state(writer):
    """制約違反で候補を拒否した場合も既存の状態を維持すること。"""
    with pytest.raises(sqlite3.IntegrityError), write_transaction(writer):
        bump_data_revision(writer)
        writer.execute("UPDATE reference_state SET data_revision = -1")
    assert revision(writer) == 0


def test_nested_transaction_rejected(writer):
    """書込み・読取りトランザクションの入れ子を拒否すること。"""
    with write_transaction(writer):
        with pytest.raises(TransactionError), write_transaction(writer):
            pass
        with pytest.raises(TransactionError), read_transaction(writer):
            pass


def test_write_transaction_is_immediate(writer, database):
    """BEGIN IMMEDIATEにより、開始時点で他の書込み接続を待たせること。"""
    other = sqlite3.connect(database, autocommit=True, timeout=0)
    try:
        with write_transaction(writer):
            with pytest.raises(sqlite3.OperationalError):
                other.execute("BEGIN IMMEDIATE")
    finally:
        other.close()


def test_read_transaction_sees_consistent_snapshot(writer, database):
    """読取りトランザクション中にコミットされた変更が同じスナップショットに混ざらないこと。"""
    reader = open_reader(database)
    try:
        with read_transaction(reader):
            assert revision(reader) == 0
            with write_transaction(writer):
                bump_data_revision(writer)
            assert revision(reader) == 0
        assert not reader.in_transaction
        with read_transaction(reader):
            assert revision(reader) == 1
    finally:
        reader.close()


def test_bump_requires_transaction(writer):
    """data_revisionの更新は状態変更と同じトランザクション内でだけ行えること。"""
    with pytest.raises(TransactionError):
        bump_data_revision(writer)


def test_data_revision_exhaustion_stops_without_wrap(writer):
    """data_revisionが上限に達したら書込みを止め、巻き戻さないこと。"""
    with write_transaction(writer):
        writer.execute("UPDATE reference_state SET data_revision = 9223372036854775807")
    with pytest.raises(DataRevisionExhausted), write_transaction(writer):
        bump_data_revision(writer)
    assert revision(writer) == 2**63 - 1


class _CommitFails:
    """COMMITだけが失敗する接続の代役（I/O障害の注入）。"""

    def __init__(self) -> None:
        self.in_transaction = False
        self.closed = False
        self.statements: list[str] = []

    def execute(self, sql: str):
        self.statements.append(sql)
        if sql == "BEGIN IMMEDIATE":
            self.in_transaction = True
        elif sql == "COMMIT":
            raise sqlite3.OperationalError("disk I/O error")
        elif sql == "ROLLBACK":
            self.in_transaction = False

    def close(self) -> None:
        self.closed = True


def test_commit_failure_reports_unknown_outcome_and_closes():
    """COMMIT失敗は結果不明として接続を閉じ、成功扱いしないこと。"""
    connection = _CommitFails()
    with pytest.raises(CommitOutcomeUnknown), write_transaction(connection):  # type: ignore[arg-type]
        pass
    assert connection.closed
