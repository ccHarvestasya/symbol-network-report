-- 世代・設定・実行境界・ブロック/取引明細・coverage・カーソル・再計算待ち（保存設計3.1〜3.4/6.1、P03-01/02/09）。
-- 型略記と規則は保存設計2.2/3。U64・任意精度の数量は正準十進TEXT（codecで検証）、ハッシュ・鍵はBLOB。
-- 観測値は欠損を許しNULL（0・空文字で代用しない）。理由はquality_jsonに持つ。
-- 報酬・送金・操作・関与アドレスの明細はP04-01、観測履歴はP05-01、予定・管理履歴はP07で追加する。

CREATE TABLE networks (
    network_identifier INTEGER PRIMARY KEY CHECK (network_identifier IN (104, 152)),
    active_generation_id BLOB CHECK (active_generation_id IS NULL OR length(active_generation_id) = 32),
    updated_at_ms INTEGER NOT NULL CHECK (updated_at_ms >= 0),
    FOREIGN KEY (network_identifier, active_generation_id)
        REFERENCES chain_generations (network_identifier, generation_id)
) STRICT;

-- 実行境界（保存設計6.1）。run_idは永続実行境界であり、各採用・履歴から参照する。
CREATE TABLE collection_runs (
    run_id TEXT PRIMARY KEY CHECK (length(run_id) = 36),
    trigger_kind TEXT NOT NULL CHECK (trigger_kind IN ('scheduled', 'manual', 'refetch', 'reaggregate', 'test')),
    scheduled_slot_ms INTEGER CHECK (scheduled_slot_ms IS NULL OR scheduled_slot_ms >= 0),
    started_at_ms INTEGER NOT NULL CHECK (started_at_ms >= 0),
    finished_at_ms INTEGER CHECK (finished_at_ms IS NULL OR finished_at_ms >= started_at_ms),
    state TEXT NOT NULL CHECK (state IN ('running', 'succeeded', 'partial', 'failed', 'interrupted')),
    reason TEXT CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 64),
    config_digest BLOB NOT NULL CHECK (length(config_digest) = 32)
) STRICT;

CREATE INDEX collection_runs_started ON collection_runs (started_at_ms, run_id);

CREATE TABLE chain_generations (
    generation_id BLOB PRIMARY KEY CHECK (length(generation_id) = 32),
    network_identifier INTEGER NOT NULL REFERENCES networks (network_identifier),
    nemesis_hash BLOB NOT NULL CHECK (length(nemesis_hash) = 32),
    generation_hash_seed BLOB NOT NULL CHECK (length(generation_hash_seed) = 32),
    registered_at_ms INTEGER NOT NULL CHECK (registered_at_ms >= 0),
    registration_run_id TEXT NOT NULL REFERENCES collection_runs (run_id),
    registration_reason TEXT NOT NULL CHECK (length(registration_reason) BETWEEN 1 AND 64),
    UNIQUE (network_identifier, nemesis_hash),
    UNIQUE (network_identifier, generation_id)
) STRICT;

-- 不変の設定候補版。項目ごとのNULLは値不明（理由はquality_json）。
CREATE TABLE chain_settings (
    generation_id BLOB NOT NULL REFERENCES chain_generations (generation_id),
    settings_version INTEGER NOT NULL CHECK (settings_version >= 1),
    epoch_adjustment_seconds INTEGER CHECK (epoch_adjustment_seconds IS NULL OR epoch_adjustment_seconds >= 0),
    currency_mosaic_id TEXT,
    currency_divisibility INTEGER CHECK (currency_divisibility IS NULL OR currency_divisibility BETWEEN 0 AND 6),
    currency_start_height INTEGER CHECK (currency_start_height IS NULL OR currency_start_height >= 1),
    currency_duration TEXT,
    enable_verifiable_receipts INTEGER CHECK (enable_verifiable_receipts IS NULL OR enable_verifiable_receipts IN (0, 1)),
    block_generation_target_seconds INTEGER CHECK (block_generation_target_seconds IS NULL OR block_generation_target_seconds >= 1),
    max_transactions_per_block INTEGER CHECK (max_transactions_per_block IS NULL OR max_transactions_per_block BETWEEN 1 AND 4294967295),
    protocol_version TEXT,
    effective_from_height INTEGER CHECK (effective_from_height IS NULL OR effective_from_height >= 1),
    effective_to_height_exclusive INTEGER CHECK (effective_to_height_exclusive IS NULL OR effective_to_height_exclusive >= 2),
    observed_at_ms INTEGER NOT NULL CHECK (observed_at_ms >= 0),
    evidence_json TEXT NOT NULL,
    quality_json TEXT NOT NULL,
    content_digest BLOB NOT NULL CHECK (length(content_digest) = 32),
    PRIMARY KEY (generation_id, settings_version),
    UNIQUE (generation_id, content_digest)
) STRICT;

-- 設定候補版の現行採用範囲（保存設計3.1）。高さの半開区間、終端なしは根拠がある場合だけ。非重複は保存処理で照合。
CREATE TABLE settings_ranges (
    generation_id BLOB NOT NULL,
    start_height INTEGER NOT NULL CHECK (start_height >= 1),
    end_height_exclusive INTEGER CHECK (end_height_exclusive IS NULL OR end_height_exclusive > start_height),
    settings_version INTEGER NOT NULL,
    run_id TEXT REFERENCES collection_runs (run_id),
    action_id TEXT CHECK (action_id IS NULL OR length(action_id) = 36),
    adopted_at_ms INTEGER NOT NULL CHECK (adopted_at_ms >= 0),
    evidence_json TEXT NOT NULL,
    PRIMARY KEY (generation_id, start_height),
    FOREIGN KEY (generation_id, settings_version)
        REFERENCES chain_settings (generation_id, settings_version),
    CHECK (run_id IS NOT NULL OR action_id IS NOT NULL)
) STRICT;

CREATE INDEX settings_ranges_version ON settings_ranges (generation_id, settings_version);

CREATE TABLE settings_checks (
    check_id INTEGER PRIMARY KEY,
    network_identifier INTEGER NOT NULL REFERENCES networks (network_identifier),
    generation_id BLOB REFERENCES chain_generations (generation_id),
    settings_version INTEGER,
    run_id TEXT NOT NULL REFERENCES collection_runs (run_id),
    operation TEXT NOT NULL CHECK (operation IN ('settings_refresh', 'mosaic_refresh')),
    attempted_at_ms INTEGER NOT NULL CHECK (attempted_at_ms >= 0),
    finished_at_ms INTEGER CHECK (finished_at_ms IS NULL OR finished_at_ms >= attempted_at_ms),
    acquisition TEXT NOT NULL CHECK (acquisition IN ('acquired', 'not_acquired', 'failed', 'out_of_retention')),
    identity_status TEXT NOT NULL CHECK (identity_status IN ('verified', 'unverified', 'mismatch', 'unregistered')),
    evidence_json TEXT NOT NULL,
    quality_json TEXT NOT NULL,
    FOREIGN KEY (generation_id, settings_version)
        REFERENCES chain_settings (generation_id, settings_version),
    CHECK (settings_version IS NULL OR generation_id IS NOT NULL)
) STRICT;

CREATE INDEX settings_checks_attempted ON settings_checks (network_identifier, operation, attempted_at_ms);
CREATE INDEX settings_checks_run ON settings_checks (run_id);

CREATE TABLE run_network_boundaries (
    run_id TEXT NOT NULL REFERENCES collection_runs (run_id),
    network_identifier INTEGER NOT NULL REFERENCES networks (network_identifier),
    generation_id BLOB REFERENCES chain_generations (generation_id),
    settings_version INTEGER,
    height INTEGER CHECK (height IS NULL OR height >= 1),
    finalized_height INTEGER CHECK (finalized_height IS NULL OR finalized_height >= 1),
    provisional_ceiling INTEGER CHECK (provisional_ceiling IS NULL OR provisional_ceiling >= 0),
    height_hash BLOB CHECK (height_hash IS NULL OR length(height_hash) = 32),
    finalized_hash BLOB CHECK (finalized_hash IS NULL OR length(finalized_hash) = 32),
    epoch INTEGER CHECK (epoch IS NULL OR epoch >= 0),
    point INTEGER CHECK (point IS NULL OR point >= 0),
    observed_at_ms INTEGER CHECK (observed_at_ms IS NULL OR observed_at_ms >= 0),
    conditions_json TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    quality_json TEXT NOT NULL,
    PRIMARY KEY (run_id, network_identifier),
    FOREIGN KEY (generation_id, settings_version)
        REFERENCES chain_settings (generation_id, settings_version),
    CHECK (finalized_height IS NULL OR height IS NULL OR finalized_height <= height)
) STRICT;

CREATE INDEX run_network_boundaries_generation ON run_network_boundaries (generation_id, run_id);

-- 取得試行（失敗を含む）。採用根拠ではない詳細診断。
CREATE TABLE acquisition_attempts (
    attempt_id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES collection_runs (run_id),
    network_identifier INTEGER NOT NULL REFERENCES networks (network_identifier),
    generation_id BLOB REFERENCES chain_generations (generation_id),
    operation TEXT NOT NULL CHECK (length(operation) BETWEEN 1 AND 64),
    scope TEXT CHECK (scope IS NULL OR scope IN ('finalized', 'provisional', 'api', 'peer', 'combined')),
    start_height INTEGER CHECK (start_height IS NULL OR start_height >= 1),
    end_height INTEGER CHECK (end_height IS NULL OR end_height >= start_height),
    started_at_ms INTEGER NOT NULL CHECK (started_at_ms >= 0),
    finished_at_ms INTEGER CHECK (finished_at_ms IS NULL OR finished_at_ms >= started_at_ms),
    acquisition TEXT NOT NULL CHECK (acquisition IN ('acquired', 'not_acquired', 'failed', 'out_of_retention')),
    issue_json TEXT NOT NULL,
    evidence_json TEXT NOT NULL
) STRICT;

CREATE INDEX acquisition_attempts_run ON acquisition_attempts (run_id, network_identifier, operation, started_at_ms);

-- ブロック（世代・高・ハッシュ）と不変の改訂。headは確定区分ごとの現在採用先。
CREATE TABLE blocks (
    block_id INTEGER PRIMARY KEY,
    generation_id BLOB NOT NULL REFERENCES chain_generations (generation_id),
    height INTEGER NOT NULL CHECK (height >= 1),
    block_hash BLOB NOT NULL CHECK (length(block_hash) = 32),
    first_seen_at_ms INTEGER NOT NULL CHECK (first_seen_at_ms >= 0),
    UNIQUE (generation_id, height, block_hash),
    UNIQUE (generation_id, height, block_id)
) STRICT;

CREATE TABLE block_revisions (
    block_revision_id INTEGER PRIMARY KEY,
    block_id INTEGER NOT NULL REFERENCES blocks (block_id),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    run_id TEXT NOT NULL REFERENCES collection_runs (run_id),
    settings_version INTEGER CHECK (settings_version IS NULL OR settings_version >= 1),
    finality TEXT NOT NULL CHECK (finality IN ('finalized', 'provisional')),
    adopted_at_ms INTEGER NOT NULL CHECK (adopted_at_ms >= 0),
    timestamp_ms INTEGER CHECK (timestamp_ms IS NULL OR timestamp_ms >= 0),
    timestamp_utc_ms INTEGER,
    previous_block_hash BLOB CHECK (previous_block_hash IS NULL OR length(previous_block_hash) = 32),
    block_type INTEGER CHECK (block_type IS NULL OR block_type BETWEEN 0 AND 65535),
    version INTEGER CHECK (version IS NULL OR version BETWEEN 0 AND 255),
    size INTEGER CHECK (size IS NULL OR size >= 0),
    difficulty TEXT,
    signer_public_key BLOB CHECK (signer_public_key IS NULL OR length(signer_public_key) = 32),
    beneficiary_address BLOB CHECK (beneficiary_address IS NULL OR length(beneficiary_address) = 24),
    fee_multiplier INTEGER CHECK (fee_multiplier IS NULL OR fee_multiplier BETWEEN 0 AND 4294967295),
    total_fee TEXT,
    top_level_count INTEGER CHECK (top_level_count IS NULL OR top_level_count >= 0),
    total_transaction_count INTEGER CHECK (total_transaction_count IS NULL OR total_transaction_count >= 0),
    statements_count INTEGER CHECK (statements_count IS NULL OR statements_count >= 0),
    inflation_amount TEXT,
    harvest_payout_total TEXT,
    capacity_limit INTEGER CHECK (capacity_limit IS NULL OR capacity_limit BETWEEN 1 AND 4294967295),
    capacity_used INTEGER CHECK (capacity_used IS NULL OR capacity_used >= 0),
    quality_json TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    content_digest BLOB NOT NULL CHECK (length(content_digest) = 32),
    UNIQUE (block_id, revision),
    UNIQUE (block_id, block_revision_id)
) STRICT;

CREATE INDEX block_revisions_time ON block_revisions (timestamp_utc_ms, block_id, block_revision_id);

CREATE TABLE block_heads (
    generation_id BLOB NOT NULL,
    height INTEGER NOT NULL,
    finality TEXT NOT NULL CHECK (finality IN ('finalized', 'provisional')),
    block_id INTEGER NOT NULL,
    block_revision_id INTEGER NOT NULL,
    -- 取得元のhashと最後に照合した実行。暫定統計は、別の実行の未照合の暫定値を混ぜない。
    verified_run_id TEXT NOT NULL REFERENCES collection_runs (run_id),
    PRIMARY KEY (generation_id, height, finality),
    FOREIGN KEY (generation_id, height, block_id) REFERENCES blocks (generation_id, height, block_id),
    FOREIGN KEY (block_id, block_revision_id) REFERENCES block_revisions (block_id, block_revision_id)
) STRICT;

CREATE INDEX block_heads_revision ON block_heads (block_revision_id);

-- 取引明細（保存設計3.3）。embedded_index=-1はトップレベル（内部表現）。必要明細が揃う改訂単位で保存する。
CREATE TABLE transactions (
    transaction_id INTEGER PRIMARY KEY,
    block_revision_id INTEGER NOT NULL REFERENCES block_revisions (block_revision_id),
    parent_index INTEGER NOT NULL CHECK (parent_index >= 0),
    embedded_index INTEGER NOT NULL CHECK (embedded_index >= -1),
    parent_hash BLOB NOT NULL CHECK (length(parent_hash) = 32),
    transaction_type INTEGER CHECK (transaction_type IS NULL OR transaction_type BETWEEN 0 AND 65535),
    version INTEGER CHECK (version IS NULL OR version BETWEEN 0 AND 255),
    signer_public_key BLOB CHECK (signer_public_key IS NULL OR length(signer_public_key) = 32),
    size INTEGER CHECK (size IS NULL OR size >= 0),
    max_fee TEXT,
    actual_fee TEXT,
    addresses_known INTEGER CHECK (addresses_known IS NULL OR addresses_known IN (0, 1)),
    quality_json TEXT NOT NULL,
    UNIQUE (block_revision_id, parent_index, embedded_index),
    CHECK (embedded_index = -1 OR (size IS NULL AND max_fee IS NULL AND actual_fee IS NULL))
) STRICT;

CREATE UNIQUE INDEX transactions_top_level_hash ON transactions (block_revision_id, parent_hash)
    WHERE embedded_index = -1;
CREATE INDEX transactions_type ON transactions (block_revision_id, transaction_type, parent_index, embedded_index);

-- 現行の非重複coverage区間（両端含む高さ）。scope_keyは正準条件のdigest。
CREATE TABLE coverage_intervals (
    coverage_id INTEGER PRIMARY KEY,
    generation_id BLOB NOT NULL REFERENCES chain_generations (generation_id),
    data_kind TEXT NOT NULL CHECK (data_kind IN ('blocks', 'transactions', 'statements')),
    finality TEXT NOT NULL CHECK (finality IN ('finalized', 'provisional')),
    scope_key BLOB NOT NULL CHECK (length(scope_key) = 32),
    start_height INTEGER NOT NULL CHECK (start_height >= 1),
    end_height INTEGER NOT NULL CHECK (end_height >= start_height),
    acquisition TEXT NOT NULL CHECK (acquisition IN ('acquired', 'not_acquired', 'failed', 'out_of_retention')),
    completeness TEXT NOT NULL CHECK (completeness IN ('complete', 'partial', 'gap', 'mismatch', 'unverified', 'not_computable')),
    evidence_json TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES collection_runs (run_id)
) STRICT;

CREATE INDEX coverage_intervals_range
    ON coverage_intervals (generation_id, data_kind, finality, scope_key, start_height, end_height);

-- 確定系の連続処理済み範囲。originは初期収集対象の開始高（Genesisまで取得済みとはみなさない）。
CREATE TABLE collection_cursors (
    generation_id BLOB NOT NULL REFERENCES chain_generations (generation_id),
    data_kind TEXT NOT NULL CHECK (data_kind IN ('blocks', 'transactions', 'statements')),
    scope_key BLOB NOT NULL CHECK (length(scope_key) = 32),
    origin_height INTEGER NOT NULL CHECK (origin_height >= 1),
    contiguous_height INTEGER CHECK (contiguous_height IS NULL OR contiguous_height >= origin_height),
    anchor_hash BLOB CHECK (anchor_hash IS NULL OR length(anchor_hash) = 32),
    updated_run_id TEXT NOT NULL REFERENCES collection_runs (run_id),
    PRIMARY KEY (generation_id, data_kind, scope_key),
    CHECK ((contiguous_height IS NULL) = (anchor_hash IS NULL))
) STRICT;

-- 縮小チャンクの継続状態（保存設計6.1、取得設計4.6）。未処理範囲ごとの次回幅。範囲は互いに重複しない。
CREATE TABLE chunk_progress (
    generation_id BLOB NOT NULL REFERENCES chain_generations (generation_id),
    data_kind TEXT NOT NULL CHECK (length(data_kind) BETWEEN 1 AND 64),
    scope_key BLOB NOT NULL CHECK (length(scope_key) = 32),
    finality TEXT NOT NULL CHECK (finality IN ('finalized', 'provisional')),
    pending_start INTEGER NOT NULL CHECK (pending_start >= 1),
    pending_end INTEGER NOT NULL CHECK (pending_end >= pending_start),
    width INTEGER NOT NULL CHECK (width >= 1),
    reason TEXT CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 64),
    min_width_failed INTEGER NOT NULL CHECK (min_width_failed IN (0, 1)),
    updated_run_id TEXT NOT NULL REFERENCES collection_runs (run_id),
    PRIMARY KEY (generation_id, data_kind, scope_key, finality, pending_start)
) STRICT;

-- 再計算待ち（保存設計6.3）。固定対象種別と範囲で管理し、重複対象は統合する。
CREATE TABLE pending_recomputations (
    pending_id INTEGER PRIMARY KEY,
    generation_id BLOB NOT NULL REFERENCES chain_generations (generation_id),
    target_kind TEXT NOT NULL CHECK (target_kind IN ('base_window', 'metric_period', 'window_assignment')),
    target_key BLOB NOT NULL CHECK (length(target_key) = 32),
    target_json TEXT NOT NULL,
    cause_run_id TEXT NOT NULL REFERENCES collection_runs (run_id),
    reason TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 64),
    created_at_ms INTEGER NOT NULL CHECK (created_at_ms >= 0),
    UNIQUE (generation_id, target_kind, target_key)
) STRICT;

CREATE INDEX pending_recomputations_created
    ON pending_recomputations (generation_id, target_kind, created_at_ms, pending_id);
