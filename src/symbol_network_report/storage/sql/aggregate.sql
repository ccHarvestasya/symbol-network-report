-- 中間集計・統計結果・改訂管理（保存設計4、P03-03/09）。
-- 基礎窓（kind=base）は15分整列の中間値、30分標準統計（kind=metric）は基礎窓2個の合成結果。
-- 整数は正準十進文字列、有理数は分子分母のJSON。TEXT数値をSQLで集計・比較しない。
-- 正確な集合・鍵別値の子表（aggregate_members/aggregate_keyed_values）はP04-07で追加する。

CREATE TABLE metric_definitions (
    metric_id TEXT NOT NULL CHECK (length(metric_id) BETWEEN 3 AND 96),
    definition_version INTEGER NOT NULL CHECK (definition_version >= 1),
    definition_digest BLOB NOT NULL CHECK (length(definition_digest) = 32),
    unit_kind TEXT NOT NULL CHECK (length(unit_kind) BETWEEN 1 AND 32),
    value_kind TEXT NOT NULL CHECK (length(value_kind) BETWEEN 1 AND 32),
    composition_kind TEXT NOT NULL CHECK (length(composition_kind) BETWEEN 1 AND 32),
    contract_json TEXT NOT NULL,
    PRIMARY KEY (metric_id, definition_version)
) STRICT;

CREATE TABLE accumulator_definitions (
    accumulator_id TEXT NOT NULL CHECK (length(accumulator_id) BETWEEN 3 AND 96),
    definition_version INTEGER NOT NULL CHECK (definition_version >= 1),
    codec_version INTEGER NOT NULL CHECK (codec_version >= 1),
    contract_json TEXT NOT NULL,
    PRIMARY KEY (accumulator_id, definition_version)
) STRICT;

CREATE TABLE aggregate_series (
    series_id INTEGER PRIMARY KEY,
    generation_id BLOB NOT NULL REFERENCES chain_generations (generation_id),
    kind TEXT NOT NULL CHECK (kind IN ('base', 'metric', 'comparison')),
    definition_key TEXT NOT NULL CHECK (length(definition_key) BETWEEN 3 AND 96),
    definition_version INTEGER NOT NULL CHECK (definition_version >= 1),
    finality TEXT NOT NULL CHECK (finality IN ('finalized', 'provisional')),
    dimensions_json TEXT NOT NULL,
    series_key BLOB NOT NULL UNIQUE CHECK (length(series_key) = 32)
) STRICT;

CREATE INDEX aggregate_series_definition
    ON aggregate_series (generation_id, kind, definition_key, definition_version, finality);

CREATE TABLE aggregate_periods (
    period_id INTEGER PRIMARY KEY,
    series_id INTEGER NOT NULL REFERENCES aggregate_series (series_id),
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    period_kind TEXT NOT NULL CHECK (period_kind IN ('base15m', 'fixed30m', 'day', 'week', 'month', 'custom')),
    comparison_key_json TEXT NOT NULL,
    period_key BLOB NOT NULL UNIQUE CHECK (length(period_key) = 32),
    CHECK (end_ms > start_ms)
) STRICT;

CREATE INDEX aggregate_periods_range ON aggregate_periods (series_id, start_ms, end_ms);

CREATE TABLE aggregate_revisions (
    aggregate_revision_id INTEGER PRIMARY KEY,
    period_id INTEGER NOT NULL REFERENCES aggregate_periods (period_id),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    run_id TEXT NOT NULL REFERENCES collection_runs (run_id),
    adopted_at_ms INTEGER NOT NULL CHECK (adopted_at_ms >= 0),
    state TEXT NOT NULL CHECK (state IN ('adopted', 'revoked')),
    acquisition TEXT NOT NULL CHECK (acquisition IN ('acquired', 'not_acquired', 'failed', 'out_of_retention')),
    completeness TEXT NOT NULL CHECK (completeness IN ('complete', 'partial', 'gap', 'mismatch', 'unverified', 'not_computable')),
    value_json TEXT,
    coverage_json TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    input_digest BLOB NOT NULL CHECK (length(input_digest) = 32),
    content_digest BLOB NOT NULL CHECK (length(content_digest) = 32),
    UNIQUE (period_id, revision),
    UNIQUE (period_id, aggregate_revision_id)
) STRICT;

CREATE TABLE aggregate_heads (
    period_id INTEGER PRIMARY KEY REFERENCES aggregate_periods (period_id),
    aggregate_revision_id INTEGER NOT NULL,
    FOREIGN KEY (period_id, aggregate_revision_id)
        REFERENCES aggregate_revisions (period_id, aggregate_revision_id)
) STRICT;

-- 現行の暫定系列を構成した固定境界（世代ごとに1件）。実行間の境界の変化で影響する窓を求める。
CREATE TABLE provisional_series_boundaries (
    generation_id BLOB PRIMARY KEY REFERENCES chain_generations (generation_id),
    finalized_height INTEGER NOT NULL CHECK (finalized_height >= 1),
    provisional_ceiling INTEGER NOT NULL CHECK (provisional_ceiling >= 0),
    run_id TEXT NOT NULL REFERENCES collection_runs (run_id),
    updated_at_ms INTEGER NOT NULL CHECK (updated_at_ms >= 0)
) STRICT;

-- 入力根拠。明細は安定論理キー（世代・高・hash・改訂）で記録し、削除可能な明細への必須FKを設けない。
CREATE TABLE aggregate_inputs (
    aggregate_revision_id INTEGER NOT NULL REFERENCES aggregate_revisions (aggregate_revision_id),
    input_index INTEGER NOT NULL CHECK (input_index >= 0),
    input_kind TEXT NOT NULL CHECK (input_kind IN ('block_range', 'base_window')),
    stable_key_json TEXT NOT NULL,
    input_revision INTEGER CHECK (input_revision IS NULL OR input_revision >= 1),
    input_digest BLOB CHECK (input_digest IS NULL OR length(input_digest) = 32),
    range_json TEXT NOT NULL,
    PRIMARY KEY (aggregate_revision_id, input_index)
) STRICT;

-- 正確な値別度数・区分別件数（件数は正準十進文字列）。
CREATE TABLE aggregate_bins (
    aggregate_revision_id INTEGER NOT NULL REFERENCES aggregate_revisions (aggregate_revision_id),
    bin_kind TEXT NOT NULL CHECK (length(bin_kind) BETWEEN 1 AND 64),
    bin_key TEXT NOT NULL CHECK (length(bin_key) BETWEEN 1 AND 128),
    count TEXT NOT NULL,
    PRIMARY KEY (aggregate_revision_id, bin_kind, bin_key)
) STRICT;
