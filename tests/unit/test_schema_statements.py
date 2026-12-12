import pytest

from symbol_network_report.storage.errors import SchemaMismatch
from symbol_network_report.storage.schema import split_statements


def test_split_keeps_trigger_body_and_literals_intact():
    """トリガー本体や文字列中の `;` で文を分割しないこと。"""
    text = """
    -- 先頭コメント
    CREATE TABLE t (x TEXT DEFAULT 'a;b');
    /* 複数行
       コメント */
    CREATE TRIGGER g AFTER INSERT ON t BEGIN
        UPDATE t SET x = 'c;d';
        SELECT 1;
    END;
    """
    statements = split_statements(text)
    assert len(statements) == 2
    assert statements[0].startswith("CREATE TABLE t") and "'a;b'" in statements[0]
    assert statements[1].startswith("CREATE TRIGGER g") and statements[1].rstrip().endswith("END;")


@pytest.mark.parametrize(
    "statement",
    [
        "BEGIN;",
        "COMMIT;",
        "END TRANSACTION;",
        "ROLLBACK;",
        "SAVEPOINT s;",
        "RELEASE s;",
        "ATTACH 'x.db' AS x;",
        "DETACH x;",
        "VACUUM;",
        "PRAGMA user_version = 9;",
        "-- comment\n  commit;",
    ],
)
def test_split_rejects_transaction_control(statement):
    """初期化トランザクションを確定・離脱させ得る文をDDL正本に許さないこと。"""
    with pytest.raises(SchemaMismatch):
        split_statements(f"CREATE TABLE t (x);\n{statement}")


def test_split_rejects_incomplete_statement():
    """`;` で終わらない末尾の文を黙って捨てないこと。"""
    with pytest.raises(SchemaMismatch):
        split_statements("CREATE TABLE t (x);\nCREATE TABLE u (y)")


def test_split_ignores_trailing_comments():
    assert split_statements("CREATE TABLE t (x);\n-- end\n") == ("CREATE TABLE t (x);",)
