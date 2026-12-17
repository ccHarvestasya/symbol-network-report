"""書込み・読取りトランザクションの境界（保存設計2.4/6.2/6.5）。

writerは `BEGIN IMMEDIATE` で開始し、本体が例外で終わればROLLBACKして既存のコミット済み状態を保つ。
COMMIT自体が失敗した場合は結果不明として接続を閉じ、呼出側が再接続して採用状態を照合する。
取得元通信を書込みトランザクション内で行わないことは呼出側の責務とする。
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from .errors import CommitOutcomeUnknown, DataRevisionExhausted, TransactionError

_MAX_REVISION = 2**63 - 1


@contextmanager
def write_transaction(connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """1つの整合単位を原子的にコミットする。入れ子は許可しない。"""
    if connection.in_transaction:
        raise TransactionError("nested_transaction")
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise
    try:
        connection.execute("COMMIT")
    except sqlite3.Error:
        connection.close()
        raise CommitOutcomeUnknown("commit_outcome_unknown") from None


@contextmanager
def read_transaction(connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """1回の問い合わせで一貫したスナップショットを読む。終了時に必ず閉じる。"""
    if connection.in_transaction:
        raise TransactionError("nested_transaction")
    connection.execute("BEGIN")
    try:
        # 最初の読取りでスナップショットを確定させる（WALでは開始時点の版を以後も読む）。
        connection.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchall()
        yield connection
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")


@contextmanager
def consistent_read(connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """複数の読取りを同じスナップショットで行う。開始済みのトランザクションがあればそれを使う。"""
    if connection.in_transaction:
        yield connection
        return
    with read_transaction(connection):
        yield connection


def bump_data_revision(connection: sqlite3.Connection) -> int:
    """参照可能な状態変更と同じwriterトランザクション内でdata_revisionを1増やす（参照設計4.2/7）。"""
    if not connection.in_transaction:
        raise TransactionError("transaction_required")
    row = connection.execute(
        "UPDATE reference_state SET data_revision = data_revision + 1 "
        "WHERE singleton = 1 AND data_revision < ? RETURNING data_revision",
        (_MAX_REVISION,),
    ).fetchone()
    if row is None:
        raise DataRevisionExhausted("data_revision_exhausted")
    return row[0]


def current_data_revision(connection: sqlite3.Connection) -> int:
    return connection.execute(
        "SELECT data_revision FROM reference_state WHERE singleton = 1"
    ).fetchone()[0]
