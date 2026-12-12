# Phase 01 — 共通基盤 成果報告

- 状態: 実装・自己レビュー完了、独立レビュー待ち（2026-12-11）
- 作業ブランチ: `feat/phase-01`（mainの `b6ed1b2` 起点）
- 正本: [作業指示](phase-01.md)、[実装計画](README.md)、[詳細設計](../detailed-design/README.md)。本書は実行記録であり凍結設計・計画を変更しない。

## タスク別の実装結果

| ID | 結果 | 主なファイル |
| --- | --- | --- |
| P01-01 | srcレイアウト、`core`/`storage`/`acquisition`/`statistics`/`reference`/`operations` パッケージ、`tests/unit`・`integration`・`acceptance`・`fixtures`、DDLの配布リソース配置 | `src/symbol_network_report/`、`tests/` |
| P01-02 | Python 3.14、uv 0.13.14、依存版を固定。CI workflowを追加（GitHub-hosted Runner） | `pyproject.toml`、`uv.lock`、`.python-version`、`.github/workflows/ci.yml` |
| P01-03 | 整数・有理数・十進近似値codec、固定長バイナリ・hex、network、世代ID、UUID、時刻、高さ範囲、正準JSON・領域分離digest | `core/numeric.py`、`core/identifiers.py`、`core/timeutil.py`、`core/ranges.py`、`core/canonical.py` |
| P01-04 | 品質5軸の固定語彙、理由コード（取得58＋参照11）、Issue検証、outcome→終了コード、代表outcome | `core/quality.py` |
| P01-05 | TOML設定の厳格検証・既定値・関連制約、参照上限の安全側読込み、秘密ファイルの権限検査と秘匿、非秘密設定digest、固定配置 | `core/config.py`、`core/paths.py` |
| P01-06 | SQLite 3.37以上の確認、writer/reader接続モード、DDL正本、開発DB識別・版・チェックサム、新規初期化・開発DB再初期化 | `storage/connection.py`、`storage/schema.py`、`storage/initialize.py`、`storage/sql/common.sql` |
| P01-07 | `BEGIN IMMEDIATE` の原子的書込み、読取りスナップショット、COMMIT結果不明、data_revision、保守ゲート・writer排他・参照枠 | `storage/transaction.py`、`storage/locking.py`、`storage/errors.py` |
| P01-08 | pytest・Ruff設定、一時HOME・一時DB・ロックのfixture、単体・結合試験 | `tests/conftest.py`、`tests/unit/`、`tests/integration/` |

## 採用した版と理由

| 対象 | 版 | 理由 |
| --- | --- | --- |
| Python | 3.14（検証は3.14.6、`>=3.14,<3.15`） | 保守中の安定系列。3.15は2026-10公開直後で依存ライブラリ・Ubuntu上の実績が少ない。旧archiveの3.15指定は継承しない。同梱SQLite 3.53.1は要件3.37以上を満たす |
| uv / uv_build | 0.13.14（`required-version` で固定） | 確認時点の最新安定版。lockとbuild backendを同じ版に揃える |
| pymongo / httpx / jsonschema | 4.20.3 / 0.29.0 / 4.26.0 | 実装計画STEP 2の採用技術。Phase 02/06で使用するため版をここで確定 |
| pytest / ruff | 9.2.0 / 0.17.7 | 開発依存。確認時点の最新安定版 |

## 試験結果

実行環境: Linux、Python 3.14.6、SQLite 3.53.1、uv 0.13.14。

| コマンド | 結果 |
| --- | --- |
| `uv sync --locked` | 成功 |
| `uv run ruff format --check .` | 成功（archive除外） |
| `uv run ruff check .` | 成功 |
| `uv run pytest` | 258件成功、失敗0（独立レビュー指摘5件の修正後） |
| `git diff --check` | 問題なし |

CI: 当初の `runs-on: [self-hosted, linux, x64]` はリポジトリにRunnerが1台も登録されておらず、ジョブがRunner待ちのまま24時間で打ち切られた。公開リポジトリのためGitHub-hosted Runnerの使用がユーザーに承認された（2026-12-12）ので、`runs-on: ubuntu-latest` に変更した。

## 設計との差異・作業者判断

設計の変更はない。凍結設計で具体値が未定の箇所を以下のとおり判断した。

1. **DDL配置**: 正本は `src/symbol_network_report/storage/sql/` の単一リソース集合（`DDL_RESOURCES` で順序を固定）。wheelに同梱されることを確認した。公開JSON Schemaも配布に必要なため `reference/schemas/` へ置き、計画のトップレベル `schemas/` は作らないことを推奨する（P06-02で確定）。
2. **CLI入口**: console scriptはまだ登録しない。名前は参照設計4.1の `symbol-network-report`・`symbol-network-report-admin`。P06-04/P07-06で登録する。
3. **設定例の配置**: 運用設計3.2は `config/`、実装計画STEP 2は `examples/` と記載が異なり、`.gitignore` は `/config/` を除外している。Phase 01では設定例を作らず（試験用は `tests/fixtures/config/`）、P07-11で決める。
4. **設定値の範囲**: 下限・関連制約は設計どおり（周期は最小15分・位相<周期、`backup.retry_interval_minutes` は毎分再試行禁止に従い2以上、取引明細・旧暫定の保証日数は120以上で短縮不可、参照上限は初期値以下で安全側にだけ変更可、百分率は1〜100、ポートは1〜65535）。設計に上限のない整数（周期・運用予算等）は、SQLiteのINTEGER（符号付き64bit、保存設計2.2）に保存できる範囲だけを上限とし、分・秒・日・MiBの項目はミリ秒・バイトへ換算しても64bitに収まる値（例: 周期は最大 `(2^63-1)//60000` 分）とした。`logging.level` は小文字の `debug/info/warning/error`。`export.profiles` はP06-08まで空配列だけを受け付ける。
5. **network別の接続不備の局所化**（運用設計3.4）: 未知キー・TOML上の型不一致・共通設定や周期の不正は設定全体を拒否する。network固有の接続項目（`rest_origin`・`mongo_host`・`mongo_port`・`mongo_database`・`mongo_auth_mode`）の内容不備、`chain_enabled=true` での未指定、認証なしの非loopbackホストは、当該networkの `NetworkSettings.connection_problems` に位置と理由だけを記録し、その項目を `None` とする。他networkとNodewatch（固定URL）の設定は利用できる。オンチェーン取得は `ReportConfig.require_chain_connection(network)` で当該networkだけを拒否する。不備の位置と理由は設定digestに含める。
6. **共通DDL**: `schema_migrations(version, migration_id, checksum, applied_at_ms)` と、初期化時にincarnationを生成する `reference_state`（参照設計4.4、保存設計8）をPhase 01の共通DDLとした。領域固有の表・索引は作っていない。
7. **開発DBの識別**: application_id `0x534E5244`、user_version＝`DEVELOPMENT_SCHEMA_VERSION`（現在1）、`schema_migrations` の1行（`development-<版>`、DDLチェックサム）、スキーマオブジェクト定義の完全一致で判定する。版の増やし忘れもチェックサム・定義差で非互換として検出する。
8. **接続設定の追加**: writer/readerとも `trusted_schema=OFF` を設定する（防御的な追加で、設計の契約には影響しない）。
9. **ロックファイル**: `~/.local/state/symbol-network-report/locks/` に `maintenance.lock`・`writer.lock`・`reader-0.lock`・`reader-1.lock` を置く。導入・初期化時に `ensure_lock_files` で作り、取得時には作成しない（安定inode）。

## 共通契約一覧（後続Phaseは再実装せず以下を利用する）

### (1) 世代ID・共通識別子生成

- 正本: 取得設計3.1、保存設計2.3/9
- 実装: `core.identifiers` — `NetworkIdentifier`（`MAINNET=0x68`、`TESTNET=0x98`、`from_name`/`from_value`）、`compute_generation_id`、`ChainIdentity.create`、`require_hash`/`require_address`/`require_bytes`、`encode_hex`/`decode_hex`、`new_uuid`/`require_uuid`
- 不変条件: generation_id＝SHA-256(network 1byte ‖ nemesis hash 32byte)。seed・接続先・時刻・設定版を含めない。`ChainIdentity` は世代IDとnetwork・nemesisの不一致を作れない。バイナリは厳密な `bytes` の固定長（hash/鍵/世代32、address24）、公開表現は小文字hex。run_id・action_id・incarnationはUUID v4小文字文字列
- 代表試験: `tests/unit/test_identifiers.py`
- 後続の利用: P02-04は世代登録・照合でこのAPIだけを使う。内部整数IDを公開識別子にしない
- 未確定: event_id（統計設計7.2）、公開reference_id `snr1`（参照設計4.1）、観測識別子の構成はP05/P06

### (2) 正準符号化・digestと版/領域分離

- 正本: 保存設計4.4、参照設計4.1
- 実装: `core.canonical` — `canonical_json`、`CanonicalContent.create(domain, value, codec_version)`、`same_identity`、`domain_digest`、`DIGEST_DOMAINS`
- 不変条件: UTF-8・空白なし・キーはコードポイント順・整数は十進文字列・bytesは小文字hex・`Fraction` は分子分母・浮動小数/Decimal/集合/非文字列キーは拒否・Unicode正規化なし。digestは `["snr-digest", domain, codec_version]` の正準JSONと内容の連結をSHA-256する。digest一致で内容が異なれば `DigestCollisionError`
- 代表試験: `tests/unit/test_canonical.py`
- 後続の利用: content_digest・input_digest・series_key・period_key・event_id・reference_id等は領域を `DIGEST_DOMAINS` に登録して作る。集合は呼出側が決定的順序の配列にして渡す。型の区別は各領域の版付き固定スキーマで行う
- 未確定: 各領域の識別子と値スキーマ（P03〜P06）。登録済み領域は `config`・`schema`

### (3) 数値codec・精度・単位・時刻

- 正本: 取得設計2.3/7.1、保存設計2.2、参照設計3.3、保存設計9
- 実装: `core.numeric` — `require_int`/`require_u64`/`require_i64`/`require_height`、`restore_unsigned`、`encode_unsigned`/`decode_unsigned`（`maximum=None` で任意精度）、`encode_signed`/`decode_signed`、`encode_rational`/`decode_rational`、`encode_decimal_approx`/`decode_decimal_approx`（有効50桁・偶数丸め）、`encode_bool`/`decode_bool`。`core.timeutil` — `utc_ms_from_datetime`、`symbol_timestamp_to_utc_ms`、`format_rfc3339_ms`、`now_utc_ms`。`core.ranges` — `HeightRange`（両端含む）、`from_half_open`/`to_half_open`、`normalize_ranges`
- 不変条件: boolを整数として受け付けない。TEXT数値は正準十進のみ（先頭0・符号・空白・指数・小数・非ASCII数字・`-0` を拒否）。U64は符号付きビットで保存し直さない。`None` と0/falseを相互変換しない（`None` は呼出側が明示的にNULLとして扱う）。時刻・秒→msは整数演算
- 代表試験: `tests/unit/test_numeric.py`、`tests/unit/test_time_and_ranges.py`
- 後続の利用: SQLiteのTEXT数値・JSON数値は必ず本codecを通す。SQLの数値集計・辞書順比較を使わない。半開区間の上端はPython intで扱い、INTEGER範囲外は十進文字列で保存する
- 未確定: REST/BSON固有の入力形式（3桁区切り十進・16進設定文字列・`Ns` 秒表記、Int64/int32判定）はP02-04/P02-06で本codecを使って実装する。RFC3339入力の解析・JST暦日はP06/P07

### (4) 品質状態・理由コード・検証

- 正本: 取得設計7.2/7.3、参照設計5.1/5.3
- 実装: `core.quality` — `Acquisition`、`Completeness`、`Finality`、`Freshness`、`Outcome`、`Source`、`Severity`、`Disposition`、`ACQUISITION_REASON_CODES`、`REFERENCE_REASON_CODES`、`REASON_CODES`、`ISSUE_SCOPES`、`ISSUE_OPERATIONS`、`ISSUE_FIELD_PATHS`、`require_reason_code`、`parse_state`、`Issue`、`exit_code_for`、`representative_unavailable_outcome`
- 不変条件: 未知の状態名・理由コードを拒否する。結果のない内部状態のfinalityは `None`（語彙に含めない）。Issueは固定コード・登録済み語彙のラベル（operation・scope・field）・安全な固定長識別子・非負件数だけを持ち、生値・接続情報・本文を持たない。ASCIIであっても未登録のラベルは拒否する
- 代表試験: `tests/unit/test_quality.py`
- 後続の利用: 取得・統計・参照は独自の状態文字列を定義しない。コードを追加する場合は本モジュールへ互換性を保って追加する
- 未確定: 統計・参照固有の詳細コード、issuesの `retryable`/`action`（P06-07）、指標別の品質集約規則（P03〜P05）

### (5) writer排他・保守ゲート・接続モードとロック順序

- 正本: 保存設計2.4/6.2/6.5/7.3、運用設計1.4/4.1、参照設計5.4
- 実装: `storage.locking` — `ensure_lock_files`、`maintenance_session`、`writer_session`、`reader_session`、`WriterLock`/`MaintenanceLock`/`ReaderSlot`。`storage.connection` — `open_writer(path, writer_lock)`、`open_reader(path)`、`check_sqlite_version`。`storage.transaction` — `write_transaction`、`read_transaction`、`bump_data_revision`
- 不変条件: ロック順序は保守ゲート→writer排他/参照枠。init・migrate・restoreはゲート排他（writer排他も同一処理が保持）、他のwriterはゲート共有＋writer排他、参照はゲート共有＋2枠の非待機取得。競合は `LockBusy.reason`（`writer_busy`・`maintenance_active`・`reader_busy`・`maintenance_blocked`）。`open_writer` は保持中の `WriterLock` を要求する。writerはWAL・`synchronous=FULL`・`foreign_keys=ON`・`busy_timeout≤5000`・`wal_autocheckpoint=1000`、readerは `mode=ro`・`query_only=ON`・`busy_timeout≤1000`、不存在DBを作らない。書込みは `BEGIN IMMEDIATE`、例外でROLLBACK、COMMIT失敗は `CommitOutcomeUnknown` で接続を閉じる。data_revisionは同一トランザクション内でだけ増やし、上限で停止
- 代表試験: `tests/integration/test_locking.py`（別プロセス排他を含む）、`tests/integration/test_transaction.py`、`tests/integration/test_storage_schema.py`
- 後続の利用: 取得元通信は書込みトランザクションの外で行う。整合単位ごとに `write_transaction` を使い、参照可能な変更は `bump_data_revision` を同じトランザクションで呼ぶ。参照CLIは `reader_session` → `open_reader` → `read_transaction` の順に使う
- 未確定: 外部保守記録・外部停止マーカー・容量判定（P07-05/P07-08）、参照予算のprogress handler（P06-07）、change_seqの更新（P05/P06）

### (6) DDL正本・開発/正式スキーマ版管理

- 正本: 保存設計2.5、実装計画 実装前レビュー反映
- 実装: `storage.schema` — `DDL_RESOURCES`、`DEVELOPMENT_SCHEMA_VERSION`、`DEVELOPMENT_APPLICATION_ID`、`RELEASE_APPLICATION_ID`、`current_schema`、`split_statements`、`apply_statements`、`inspect_schema`、`SchemaState`、`require_current_schema`。`storage.initialize` — `initialize_database`、`reset_development_database`。DDL: `storage/sql/common.sql`
- 不変条件: DDL正本はパッケージ内SQLリソースだけで、初期化・試験が同じ正本を使う。全表STRICT。現行コードは開発DBだけを作る。初期化は新規ファイルだけを対象とし、既存DB・残存WAL/SHMを上書きしない。DDLは `executescript()` を使わず1文ずつ初期化トランザクション内で実行し、DDL正本にトランザクション制御・ATTACH/DETACH・VACUUM・PRAGMAを書かせない。失敗・異常終了時は1トランザクションでロールバックし、この呼出しで作ったファイルだけを削除する。正式DB・未知DB・版違いの開発DBは参照・書込みとも `SchemaMismatch`。開発DBの再初期化は開発application_idのDBに限り保守排他下で行う
- 代表試験: `tests/integration/test_storage_schema.py`
- 後続の利用: 領域DDLは担当Phaseで `storage/sql/` に新しいリソースを追加して `DDL_RESOURCES` に登録し、`DEVELOPMENT_SCHEMA_VERSION` を1増やす。既存の開発DBは移行せず再初期化する。Phase 08で全DDLを確定し、正式application_id・user_version=1・正式な移行IDへ切り替え、新規正式DBで受入確認する
- 未確定: 正式v1の移行ID・正式移行手順、移行中状態の外部保守記録（P07-06/P07-08/P08-06）

## 未解決事項

- 設定例ファイル（`config/` か `examples/` か）の配置はP07-11で決める。
- 固定配置ディレクトリ・ロックファイルの作成手順（導入補助）はP07-11。現時点では `ensure_lock_files` と `initialize_database` がそれぞれ必要なディレクトリを作る。
- 実測性能・容量・実機互換性は確認していない（作業指示どおり実施対象外）。

## Phase 02への引継ぎ

- 取得層は `core.numeric`・`core.identifiers`・`core.quality`・`core.ranges` を使い、型変換・世代ID・状態名・理由コードを独自に定義しない。Issueに使う操作名・固定フィールドパスは、理由コードと同じく `core.quality` の `ISSUE_OPERATIONS`・`ISSUE_FIELD_PATHS` へ追加してから使う（現在は空）。REST/BSON固有の入力形式の解析は取得層に置き、最終的な値は本codecで検証する。
- 接続設定は `core.config.load_config` の後、network単位に `ReportConfig.require_chain_connection` と `mongo_credentials_for` で得る。接続不備は当該networkのオンチェーン処理だけを止め、他networkとNodewatchは継続する。資格情報は `SecretStr.reveal()` を接続直前にだけ呼び、URI・argv・ログ・Issueへ展開しない。
- Phase 02は取得・正規化が主担当でDDLを持たない想定。保存が必要になった時点（P03-01以降）で(6)の手順によりDDLを追加する。

## 独立レビュー指摘への対応（2026-12-11）

| 指摘 | 対応 | 試験 |
| --- | --- | --- |
| 1. 一方のnetworkの接続設定不備が設定全体の読込みを失敗させる | 構造・共通設定の不正と、network固有の接続不備を分離。後者は `connection_problems` に局所化し、`require_chain_connection` で当該networkだけを拒否する（判断5） | `test_connection_problem_is_isolated_to_one_network` ほか |
| 2. 設計にない周期・予算の上限で許可された設定を拒否する | 1440分・`2^31-1` の上限を削除。保存型と単位換算に必要な64bitの限界だけを残し、理由をコードと判断4に記載 | `test_periods_beyond_one_day_are_accepted`、`test_budgets_accept_large_finite_values`、64bit超過の境界試験 |
| 3. 初期化DDLを `executescript()` で実行しており、暗黙コミットによりDDL・DB識別がmigration記録より先に確定し得る | `split_statements` でDDLを1文ずつに分け、`apply_statements` で初期化トランザクション内に `execute()` する。トランザクション制御文等を含むDDLは `SchemaMismatch` で拒否し、DDL適用後にトランザクションが継続していることも確認する。なお現行の `autocommit=True` 接続では、Python 3.14の `executescript()` が暗黙コミットしないことを確認済みだが、暗黙の挙動に依存しない形にした | `test_initialization_crash_after_ddl_commits_nothing`（DDL適用後に子プロセスを強制終了し、残ったファイルが空のままであること）、`test_ddl_is_applied_inside_caller_transaction`、`tests/unit/test_schema_statements.py` |
| 4. Issueのoperation・scope・fieldが空でないASCIIなら任意の文字列を受け入れ、資格情報や応答由来の文字列が通り得る | 各欄を `core.quality` の固定語彙（`ISSUE_OPERATIONS`・`ISSUE_SCOPES`・`ISSUE_FIELD_PATHS`）で検証する。scopeは設計のapi/peer/combined。操作名・フィールドパスは理由コードと同じく担当Phaseが追加する（Phase 01時点は空）。語彙の値自体も識別子形式に収まることを試験で確認する | `test_issue_rejects_unregistered_labels`、`test_issue_label_vocabularies_are_safe_identifiers` |
| 5. `mkdir(mode=0700, parents=True)` が欠けた中間ディレクトリを既定modeで作り、末端しか検査しない | 欠けている階層を1つずつ作成して `fchmod` で0700に揃える（umask非依存）。名前が `APP_NAME` のアプリ用ディレクトリから末端までは、子を作る前に1階層ずつ所有者限定であることを検査する。既存ディレクトリの権限は変えず、緩ければ拒否する | `tests/integration/test_private_directories.py`（umask 022での初回作成、既存0755の親の拒否、symlinkのリンク先へ作成しないこと） |
