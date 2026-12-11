-- 共通DDL（保存設計2.5、参照設計4.4）。DDL・索引の正本はこのディレクトリのSQLリソースだけとし、
-- 初期化・試験で同じ正本を使う。領域固有の表は担当Phaseで別リソースとして追加する。
-- トランザクション制御文は書かない（初期化処理が1トランザクションで適用する）。

-- 適用済みスキーマ版。開発DBは開発スキーマ版1行、正式DBは移行ごとに1行。
CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY CHECK (version >= 1),
    migration_id TEXT NOT NULL UNIQUE CHECK (length(migration_id) BETWEEN 1 AND 128),
    checksum BLOB NOT NULL CHECK (length(checksum) = 32),
    applied_at_ms INTEGER NOT NULL CHECK (applied_at_ms >= 0)
) STRICT;

-- 参照継続のDB全体状態（singleton）。復元時はincarnationを更新する。
CREATE TABLE reference_state (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    incarnation TEXT NOT NULL CHECK (length(incarnation) = 36),
    data_revision INTEGER NOT NULL CHECK (data_revision >= 0),
    last_change_seq INTEGER NOT NULL CHECK (last_change_seq >= 0)
) STRICT;
