"""保存層の例外。メッセージは固定の理由文字列とし、パス・SQL・入力値を含めない。"""


class StorageError(Exception):
    """保存層の失敗。`reason` は機械判定用の固定文字列。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SqliteVersionError(StorageError):
    """実行環境のSQLiteが要件（3.37以上）を満たさない。"""


class DatabaseUnavailable(StorageError):
    """DBを開けない・破損・不存在等で安全に読み書きできない。"""


class SchemaMismatch(StorageError):
    """DBの識別・スキーマ版が現行コードと一致しない。`state` に判定結果を持つ。"""

    def __init__(self, state: str) -> None:
        super().__init__("schema_mismatch")
        self.state = state


class DatabaseExists(StorageError):
    """初期化対象に既存のDB（またはWAL/SHM）がある。上書きしない。"""


class LockBusy(StorageError):
    """排他・保守ゲート・参照枠を取得できない。

    `reason` は `maintenance_active`・`reader_busy`・`writer_busy`・`maintenance_blocked` のいずれか。
    """


class LockUnavailable(StorageError):
    """ロックファイルが存在しない・権限が不適合で排他を確立できない。"""


class TransactionError(StorageError):
    """トランザクションの入れ子など、利用方法の誤り。"""


class CommitOutcomeUnknown(StorageError):
    """COMMITの結果が不明。接続は閉じたため、再接続して採用状態を照合する（保存設計6.5）。"""


class DataRevisionExhausted(StorageError):
    """data_revisionが上限に達した。書込みを止め、暗黙に巻き戻さない（参照設計4.4）。"""


class AdoptionConflict(StorageError):
    """採用候補が保存済みの採用状態と矛盾する（確定hash矛盾、世代違い、設定範囲の重複等）。

    既存のheadを置換せず、呼出側は当該トランザクションをROLLBACKする（保存設計6.2/6.5）。
    """
