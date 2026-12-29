# STEP 3 — 保存

- 状態: 改訂中（2026-12-29着手。前版は2026-12-02に確定・凍結）
- 正本: [基本設計](../basic-design/basic-design.md) 4.2〜4.4/5.3/6/7.1〜7.5/8/10.3、[統計指標設計](../basic-design/metrics-design.md)、[参照契約設計](../basic-design/reference-contract.md)
- 前工程: [取得・正規化](01-acquisition.md)、[統計](02-statistics.md)

## 1. 設計項目

| 項目 | 内容 | 状態 |
| --- | --- | --- |
| 3-1 | DB全体構成・型・接続方式 | 確定 |
| 3-2 | チェーン世代・設定・ブロック・取引明細 | 確定 |
| 3-3 | 中間集計・統計結果・改訂管理 | 確定 |
| 3-4 | 観測履歴・観測事実・抽出条件 | 確定 |
| 3-5 | 原子更新・カーソル・索引・障害時処理 | 確定 |
| 3-6 | 保持管理・バックアップ・復元 | 確定 |

個別項目でテーブル、列、主キー/外部キー、一意性、必要索引、保存単位を具体化する。参照契約はSTEP 4、実行設定と管理操作はSTEP 5とする。SQL実装・試験は開始しない。

## 2. STEP 3-1 DB全体構成・型・接続方式（確定）

2026-12-02: 基本設計で承認されたSQLite正本方式を具体化する通常の詳細設計判断。単一DB、WAL、型、接続/スキーマ版管理の方針を確定する。保持期間、権限分離の範囲、収集方式は変更しない。

### 2.1 単一の正本

初期は同一ホスト上のReport専用SQLiteファイル report.sqlite3 を1個使用する（データディレクトリとファイル名は内部運用設定）。Mainnet/Testnetと複数世代を同一DB内のキーで分離し、ネットワーク/世代別DB、確定/暫定別DB、指標別DBへの分割は採用しない。ATTACHによる複数ファイル間の原子性に依存しない。収集元MongoDBの全面複製や別のキャッシュDB、外部DBサービスを必要としない。単一DBの破損/容量不足は共通障害になり得る。世代不一致等のネットワーク固有の停止は論理状態で独立に管理する。DB自体の障害は安全な書込/参照ができる範囲に限定する。

| 論理グループ | 保持する情報 | 詳細 |
| --- | --- | --- |
| 世代・設定 | ネットワーク、登録世代、適用設定履歴、確認結果 | 3-2 |
| チェーン明細 | ブロック、取引、必要なReceipt/解決/操作情報 | 3-2 |
| 中間集計 | 15分窓の整数和・度数・識別子集合・条件別統計 | 3-3 |
| 統計結果 | 指標定義版・期間・確定区分・採用改訂・入力根拠 | 3-3 |
| チェーン観測 | H/F/epoch/point、時刻・hash、比較根拠 | 3-4 |
| ノード観測 | 収集グループ、scope、必要な正規化レコード・集計 | 3-4 |
| 観測事実・条件 | event_id、改訂、取消/関連、条件版と評価coverage | 3-4 |
| 実行・進捗 | run_id、実行境界、取得/検証/採用範囲、カーソル、停止理由 | 3-5 |
| ノード・照合・矛盾 | ノード識別、選出・除外、ノード別観測、照合結果、未照合候補、未解決矛盾 | 3.5、6.6 |
| 管理・保持 | 管理判断の理由、保持/削除状態、スキーマ情報 | 3-5/3-6 |

これらは論理グループであり、各指標・各ネットワークごとに個別テーブルを増設しない。固定の共通列を持つ関係テーブルを基本とし、指標固有の可変構造だけ版付きの型検証済みJSON等で保持できる。検索・結合・一意性に必要なキーは専用列にする。永続化対象はSTEP 1/2で決めた必要データに限定する。公開CLIの型と内部テーブルは独立する。

論理保存層（基本設計6）と物理表の対応は次のとおり。層をまたぐ参照は、派生結果→採用データ→取得根拠の向きだけとする。

| 層 | 責務 | 主な表 |
| --- | --- | --- |
| 取得根拠 | 採否にかかわらず、観測・照合・矛盾の事実を残す | 3.5、5.1、5.2、6.1の実行境界・取得試行、6.6 |
| 採用データ | 採用した版、coverage、カーソル、処理継続状態 | 3.1〜3.3、6.1のcoverage・カーソル・chunk_progress |
| 派生結果 | 統計・事実・評価と、その依存・再計算待ち | 4章、5.3、6.3 |

M13の表は[M13詳細設計](07-voting-finalization.md)6章で同じ3層に分けて定める。本書の改訂・原子性・保持・現行利用可否の規則はM13にも適用する。

### 2.2 SQLiteの保存型

SQLiteの符号付き64bit INTEGERの範囲を超える数量や集計値は、REALに変換して保持しない。型変換は単一のストレージcodecで行い、取得設計7.1の型を復元する。

| 論理型 | SQLite型 | 規則 |
| --- | --- | --- |
| height・UTC ms・Symbol timestamp | INTEGER | 符号付き64bit、項目固有範囲を検証 |
| U8/U16/U32・小さい件数・index・revision | INTEGER | 非負、項目固有範囲 |
| bool | INTEGER | 0/1、未確認はNULL |
| U64（Difficulty、amount、mosaic/namespace ID等） | TEXT | ASCII正規十進、0..2^64-1 |
| 任意精度の合計・符号付き差 | TEXT | ASCII正規十進、負は先頭-、-0禁止 |
| 有理数 | TEXTの分子・分母、または型付きJSONの同等表現 | 既約分数、分母正、0は0/1 |
| Decimal近似値 | TEXT | 有限の正規十進、精度・計算版を保持 |
| block hash・公開鍵・generation_id等 | BLOB | 32bytes、項目ごとの固定長 |
| address・unresolved address | BLOB | 24bytes、意味の区別を保持 |
| 文字列・固定状態コード | TEXT | UTF-8、固定語彙/長さ/入力制約 |
| 未取得・未確認・数学的未定義 | NULL | 理由・品質・母数と分離 |

整数文字列は0または先頭が1..9の数字列（符号付きの場合のみ負の接頭辞を許す）。空白、プラス符号、先頭0、指数、小数、非ASCII数字を許容しない。U64を符号付きのビットパターンで保存し直さない。TEXTの数値にSQL SUM/AVG/MIN/MAXや辞書順による数値比較、REAL/INTEGERへの暗黙変換を適用しない。数値の集計・大小比較はPythonのint/Fraction/Decimalで行う。IDの完全一致は正規化されたTEXTで検索可能。広い数値条件の専用索引は必要性が確定した場合のみ3-5で検討し、初期は期間・高さ・種別等の固定索引で対象を限定する。

SQLiteのrowid・内部採番・期間境界・通常件数など64bitに収まる整数のみINTEGERを用いる。範囲を超える合算件数は任意精度表現に従う。JSONの数値表現も上記と同じ精度を保つ。未定義・欠損はNULLであり0/空文字と区別する。BLOBはPython bytesから直接バインドし、文字列への変換を行わない。SQLはパラメーター付きの固定クエリとする。JSONは許可された構造・型の検証と決定的な正規化を行い、生BSON/生応答・メッセージ本文・暗号文を保存しない。

### 2.3 キーと版の共通方針

チェーン世代は取得設計3.1のgeneration_idを外部安定識別子とし、内部の参照に必要なら整数の代理キーを使用できる。内部採番は公開参照IDに直接依存させない。確定/暫定・指標定義版・適用条件版・設定版・改訂番号を明示し、異なる世代/版の参照混在を外部キー・一意制約・保存処理で防ぐ。未確認のNodewatch世代はNULLとし、実在する世代へ強制的に紐付けない。未確認世代の観測の一意性には観測グループIDなどNULLに依存しないキーを用いる。SQLiteのUNIQUE制約におけるNULL同士の扱いを考慮し、nullable列を含む論理キーは正規化キーまたは適切な部分一意索引で一意性を保証する。

論理キーに対する不変の版・内容と現在の採用先を分離する。旧採用値・観測事実の取消・条件履歴を上書き消去しない。保存済み改訂の根拠と、期限後削除を許す明細の参照は区別し、明細削除で無期限保持対象が連鎖削除されない制約とする。具体キー/履歴/参照方式は3-2〜3-4で確定する。

### 2.4 DB接続とジャーナル

ローカルファイルシステム上でSQLite WAL（journal_mode=WAL）を採用する。ネットワークファイルシステム・共有ドライブ・別ホストからの同時アクセスは対象外。writer側 synchronous=FULL、foreign_keys=ON を各接続に設定し確認する。書込みの初期化時にWALを設定・確認し、通常の読取りCLIでモード変更をしない。接続のbusy_timeoutは初期5000ms、実行/参照予算の残り時間で上限を抑える。busyが続けば失敗/一時利用不能として返し無制限再試行しない。WALは読み取りと書込みの並行性を確保する方式であり、複数writerや無制限の長時間読取りを許すものではない。

書込み系（collect、refetch、reaggregate、管理操作、移行、バックアップ等）は共通のOS排他ロックを利用し、同時に複数writerを動かさない。SQLite書込みトランザクションはBEGIN IMMEDIATEを基本とする。取得元通信を長い書込トランザクション内で行わない。チャンクとその影響を受ける採用結果・品質・進捗は3-5の整合単位でCOMMITし、失敗時はROLLBACK。書込処理が異常終了しても成功していない進捗を進めない。

参照CLIはDBファイルをURI mode=ro（生成禁止）、PRAGMA query_only=ON、foreign_keys=ONで開く。稼働中のWALを無視するimmutable=1は使用しない。参照入口は収集/管理モジュール・接続設定・資格情報を読み込まない。DB作成、スキーマ更新、チェックポイント、キャッシュ書込を起動しない。1回の問い合わせでは明示的な読取りトランザクションで一貫したスナップショットを取得し、計算/読取り予算を適用して終了時に閉じる。ページをまたぐ整合性はSTEP 4の改訂/ページング契約で保証する。CLIはDBへの任意パス指定を利用者の検索条件として受け取らない。

同一OSユーザー運用のため、read-only接続は機能上の書込み防止でありOS権限の隔離ではない。DB、WAL、SHM、ロック、バックアップ、設定は所有者限定のディレクトリ内に置く。初期権限はディレクトリ0700、ファイル0600、umask077。WAL/SHMが必要な稼働中の読み取りを前提とし、読み取りで通常のSQLite内部共有メモリ処理が行われ得ることと、アプリケーションデータを書かないことを区別する。資格情報はデータDBに保存しない。参照結果へ内部パス・接続先・認証情報を出さない。

WALのチェックポイントは書込み系が担当する。初期wal_autocheckpoint=1000ページを基本とし、長時間readerによるWAL増大を監視する。強制TRUNCATEを毎回実行せず、必要時の保守・容量判断は3-5/3-6で規定する。DBファイルのみのコピーで稼働中のバックアップを作らない。

### 2.5 スキーマ版と初期化

SQLite STRICTテーブルを基本とする（SQLite 3.37以上を必要条件とし、対象Pythonのsqlite3.sqlite_versionを起動時に確認）。必要な型・範囲・長さ・外部キー・一意性の制約を定義する。STRICTだけで十進文字列の正準性・プロトコル意味が保証されないためcodecで検証する。SQLite拡張・外部DB・ORMを必須としない。Python標準sqlite3を基本とし、固定クエリと版管理されたSQL移行を用いる。

DBの識別はPRAGMA application_id（Report専用の固定値0x534E5250）、PRAGMA user_version（初期1）、schema_migrationsの適用版・適用時刻・移行識別/チェックサムで行う。application_idは誤接続防止用であり認証ではない。指標定義版・公開CLI契約版・DBスキーマ版は独立。初期化・移行は明示的な書込系操作だけで、通常参照は未初期化・版非対応・移行中を明示して終了する。新しい未対応版を自動ダウングレードしない。既存の非Report DBを初期化し直さない。既存DBの移行前に整合バックアップを作り、排他の上で移行と版更新を原子的に行う。失敗時は旧版を維持/復元し、自動的に削除しない。具体手順は3-6/STEP 5で定める。

初回正式リリースまでは領域DDLを担当Phaseで段階追加する。現行DDL・索引の正本はパッケージ内の単一の版管理済みSQLリソース集合とし、初期化・移行・試験で同じ正本を使う。開発途中のDBは正式v1と区別する開発専用application_id（0x534E5244）と開発スキーマ版で識別し、開発版同士の互換性は保証しない。開発DBは隔離された使い捨てDBでのみ再初期化可能とし、正式DBや未知DBの上書きを禁止する。Phase 08で全DDL・チェックサム・整合条件を確定して正式application_id/初期user_version=1を適用する。開発DBを正式DBへ暗黙昇格させず、新規正式DBで受入確認する。正式リリース後は追記型の明示移行、バックアップ、排他、版更新を本節に従い行う。

### 2.6 次工程

3-2で世代・設定・ブロック・取引明細の具体テーブルを決める。3-3以降で採用改訂、索引、トランザクション、保持・バックアップを具体化する。単一DB、U64/任意精度整数のTEXT、WAL/FULL、STRICT、busy_timeout等は今回の通常設計判断。現行実機のSQLiteバージョン、実データ量・I/O性能の新規測定は行っていない。設計上の必要条件を記述し、個別の不足が生じた時点だけ確認する。基本設計の変更、実装、試験は行わない。

## 3. STEP 3-2 チェーン世代・設定・ブロック・取引明細（確定）

取得設計3〜7、統計設計3/4/7、基本設計6.2を具体化する。以下は物理テーブル設計の列・キー契約でありDDL実装ではない。I=INTEGER、T=TEXT、B=BLOB、J=型検証済み版付きJSONを格納するTEXT。PK/FK/UQは主キー/外部キー/一意制約。特記しない識別列・版・時刻・状態はNOT NULL。観測値は取得設計の欠損許容に従いNULL可とし、理由をquality_json(J)に保持する。run_idは3-5で定義する永続実行境界への参照。全世代横断の内部整数IDは公開識別子にしない。

### 3.1 ネットワークと設定

| テーブル | 列・キー |
| --- | --- |
| networks | network_identifier I PK (0x68/0x98), active_generation_id B nullable, updated_at_ms I |
| network_series_state | network_identifier I FK, kind T (chain/nodewatch), admin_enabled I, collection_state T, stop_reason T nullable, updated_at_ms I, PK(network_identifier,kind) |
| chain_generations | generation_id B PK, network_identifier I FK, nemesis_hash B, generation_hash_seed B, registered_at_ms I, registration_run_id T, registration_reason T, UQ(network_identifier,nemesis_hash), UQ(network_identifier,generation_id) |
| chain_settings | generation_id B FK NOT NULL, settings_version I NOT NULL, epoch_adjustment_seconds I nullable, currency_mosaic_id T nullable, currency_divisibility I nullable, currency_start_height I nullable, currency_duration T nullable, enable_verifiable_receipts I nullable, block_generation_target_seconds I nullable, max_transactions_per_block I nullable, nemesis_signer_public_key B nullable, harvesting_mosaic_id T nullable, enable_verifiable_state I nullable, importance_grouping I nullable, voting_set_grouping I nullable, min_voter_balance T nullable, max_mosaic_atomic_units T nullable, fork_heights_json J nullable, protocol_version T nullable, effective_from_height I nullable, effective_to_height_exclusive I nullable, observed_at_ms I NOT NULL, evidence_json J NOT NULL, quality_json J NOT NULL, PK(generation_id,settings_version) |
| settings_ranges | generation_id B, start_height I, end_height_exclusive I nullable, settings_version I, run_id T FK nullable, action_id T nullable, adopted_at_ms I, evidence_json J, PK(generation_id,start_height), FK(generation_id,settings_version)。run_idとaction_idはどちらか一方だけがNOT NULL |
| settings_checks | check_id I PK, network_identifier I FK, generation_id B nullable, settings_version I nullable, run_id T, operation T, attempted_at_ms I, finished_at_ms I nullable, acquisition T, identity_status T, evidence_json J, quality_json J |

active_generation_idは同一networkの登録世代のみ。設定チェックの世代・設定版は複合FKで照合する。登録世代は不変、世代切替は現行ポインタ変更のみ。設定値・適用根拠の変更は新settings_version。適用高不明はNULLとし現在設定を過去へ自動適用しない。適用範囲の後日判明も旧根拠を破壊せず新設定版で記録する。24時間周期の再確認は同値なら設定版を増やさずsettings_checksへ記録する。最終成功と最終試行を区別する。設定チェックの失敗で既知の設定を消さない。容量使用率の上限値は取得設計6.3/7.7に従う。設定根拠には確認済み対象高・ハッシュ・取得操作・適用可否を含め、認証情報・接続URLは保存しない。設定版、チェック履歴、登録履歴は無期限保持。

設定候補は登録世代への帰属が確認できれば、一部の設定項目が欠損・不正・未取得であっても保存できる。世代識別自体が未確認または矛盾する応答は設定候補として登録せずsettings_checksに理由を残す。設定項目ごとのNULLは値不明を表し、0、false、空文字、既定値で代替しない。特にcurrency_durationのプロトコル上有効な0（無期限）とenable_verifiable_receiptsのfalse、epoch_adjustment_seconds/currency_divisibilityの0はNULLとは異なる。effective_from_heightのNULLは開始高不明、effective_to_height_exclusiveのNULLは終了高不明または根拠付き終端なしであり、evidence_jsonで区別する。候補のNULLだけから無期限適用を判断しない。

quality_jsonは設定値列ごとの欠損・不正・未取得の理由（取得設計7.3）を列名で識別可能にし、evidence_jsonは各項目の値の確認根拠と適用根拠（確認済み高さ範囲、終端なしの根拠を含む）を対応付ける。値が非NULLでも対象高の適用根拠が不十分または矛盾する場合、その項目をsettings_unverifiedまたはsettings_mismatchとして利用不可とする。採用範囲への所属だけで全項目の適用を保証しない。適用が確認できる必要項目だけを各指標に渡す。例えばmax_transactions_per_blockがNULLなら容量使用率のみ未確認、通貨divisibilityがNULLなら原子単位の値を維持して表示換算を未確認、currency_mosaic_idがNULLならXYM識別依存指標を未確認とする。epoch_adjustment_secondsが利用不可ならUTCへの変換および時刻窓依存集計を保留し、検証済み原時刻と高さ・ハッシュを保持する。Receipt設定・protocol_version等の不足も確認が必要な依存処理だけに反映する。

設定版の内容と適用根拠は不変の候補履歴とし、現行適用はsettings_rangesで管理する。同じ値でも確認根拠（取得で確認、資料で確認、管理者の承認）が異なる項目があれば別の候補版とし、どの根拠で確認した項目かをevidence_jsonの項目別に残す。確認成功の判定は、当該指標が必要とする全項目について値と適用根拠がともに有効であることとし、応答の取得だけで成功としない。資料または管理者の承認で確認した通貨定義は、適用範囲内で取得による確認と同じく利用できる。範囲は正の高さの半開区間、終端なしはその範囲を正当化する根拠がある場合のみ許容する。開始高不明の候補は採用範囲を持たない。世代ごとの現行採用範囲は非重複とし、同じ高さで複数版を採用しない。一部の設定項目がNULLでも、適用範囲と利用する項目の根拠が確認できれば候補版を採用できる。ただし未確認項目を持つ新候補の取得だけで既存の確認済み採用範囲を置換・無効化しない。取得失敗だけでは旧項目の有効性を失わせず、既存の根拠が対象高で引き続き有効かつ矛盾しない場合に限り利用を継続する。新旧の値を組み合わせる必要がある場合は、同一世代・対象範囲について各項目の根拠を確認し、元の設定版と根拠を明示した新しい不変候補版を作る。実行時に異なる版から暗黙補完しない。既存範囲の訂正は下記の承認経路を維持する。既存範囲と競合する候補を取得時刻や版番号だけで選択しない。根拠付きの非競合追加は通常の確認経路で採用できるが、競合・過去の設定適用訂正は運用設計4.3の承認経路とする。訂正は旧範囲を分割/置換し旧根拠・管理履歴を保持する。変更対象の明細・旧新時刻窓・依存統計/事実の更新またはpending登録、data_revision更新は同一writer transactionで行う。保持外で復元不能な入力は完全値として再採用しない。

### 3.2 ブロックと採用ポインタ

| テーブル | 列・キー |
| --- | --- |
| blocks | block_id I PK, generation_id B FK, height I, block_hash B, first_seen_at_ms I, UQ(generation_id,height,block_hash), UQ(generation_id,height,block_id) |
| block_revisions | block_revision_id I PK, block_id I FK, revision I, run_id T, settings_version I nullable, finality T, adopted_at_ms I, timestamp_ms I, timestamp_utc_ms I nullable, previous_block_hash B, block_type I, version I, size I, difficulty T, signer_public_key B, beneficiary_address B, fee_multiplier I, total_fee T, top_level_count I, total_transaction_count I, statements_count I, inflation_amount T, harvest_payout_total T, capacity_limit I nullable, capacity_used I nullable, quality_json J, evidence_json J, content_digest B, UQ(block_id,revision), UQ(block_id,block_revision_id) |
| block_headers | block_id I PK/FK, signature B, proof_gamma B, proof_verification_hash B, proof_scalar B, transactions_hash B, receipts_hash B, state_hash B, reserved_json J, voting_eligible_accounts_count I nullable, harvesting_eligible_accounts_count T nullable, total_voting_balance T nullable, previous_importance_block_hash B nullable, subcache_merkle_roots_json J nullable, header_check T (verified/unverified), checked_at_ms I |
| block_heads | generation_id B, height I, finality T (finalized/provisional), block_id I, block_revision_id I, verified_run_id T FK, PK(generation_id,height,finality), FK(generation_id,height,block_id), FK(block_id,block_revision_id) |
| block_rewards | block_revision_id I FK, primary_id I, secondary_id I, receipt_index I, receipt_type I, receipt_version I, mosaic_id T, amount T, target_address B nullable, quality_json J, PK(block_revision_id,primary_id,secondary_id,receipt_index) |

block_headersは、ヘッダのうちblock_revisionsにない項目を保持する。ブロックhashを再計算できた（verified）内容はhashに対して一意なため、改訂を持たず1行とする。block_revisionsの時刻等を含む全ヘッダ項目が、この検査の対象である。食い違う値は上書きせず6.6に登録する。reserved_jsonは予約領域が0でない場合だけ値を持つ。verified_run_idは、そのheadが採用境界と照合された最後の実行を示す（6.8）。

block_revisionsの設定版は所属blockの世代に限定する（保存処理で照合）。finalityは改訂の状態、headは現在採用先。取消改訂はheadから外し履歴に残す。確定と暫定が同じ高さで重複集計されないよう確定採用と暫定head解除を同一トランザクションで行う。確定hash矛盾は停止し管理者承認まで置換しない。設定版・容量・Receiptの品質は独立し、不明を0としない。設定版が存在しても必要項目の適用確認ができなければ依存値をNULLとし、設定版と対象項目・理由を根拠/品質に残す。block_rewardsはHarvest_Fee/Inflationの必要な正規化Receiptのみを保持する。残高復元に使うその他のReceiptはM13詳細設計6章の表に分けて保持し、報酬の集計に使わない。報酬の合計と実受取先を保持し、手数料/インフレの受取先別按分を推定しない。確定ブロックと改訂・報酬は無期限、置換済み暫定明細は120日保証。時刻・設定の訂正による窓移動は3-3/3-5で扱う。

### 3.3 取引明細

| テーブル | 列・キー |
| --- | --- |
| transactions | transaction_id I PK, block_revision_id I FK, parent_index I, embedded_index I (-1=top-level、0以上=embedded), parent_hash B, transaction_type I, version I, signer_public_key B, size I nullable, max_fee T nullable, actual_fee T nullable, merkle_component_hash B nullable, addresses_known I nullable, quality_json J, UQ(block_revision_id,parent_index,embedded_index) |
| transaction_addresses | transaction_id I FK, involved_address B, PK(transaction_id,involved_address) |
| transfers | transaction_id I PK/FK, sender_address B, unresolved_recipient B, resolved_recipient B, xym_amount T, encrypted_form I, mosaic_resolution_json J, address_resolution_json J, quality_json J |
| transaction_operations | transaction_id I PK/FK, operation_kind T, mosaic_id T nullable, namespace_id T nullable, operation_json J, quality_json J |

parent_indexは取得設計のtop-level index。embedded_index=-1は内部保存専用で公開時null。親行の存在、同一block_revision、親hash一致、Aggregate種別、連続indexを保存時に照合する。トップレベルhashは同一block_revision内で部分一意制約を付す。内部取引のhashを捏造しない。size/max_fee/actual_fee/merkle_component_hashはtop-levelのみ、actual_fee=size×fee_multiplier。addresses_knownは関与集合の確認済み空と欠損を区別する。関与アドレスはmeta.addressesの未解決識別子集合を保持し、送金方向はtransfersの実アドレスを使用する。

transfersのxym_amountは正確に確認された通貨額のみ、未知ならNULL。mosaic_resolution_jsonは通貨判定に必要な元ID・数量・解決ID・選択したReceiptSource・品質を保持する。非通貨mosaicの全明細の恒久保存は要求しないが、通貨判定不能の根拠は残す。address_resolution_jsonは元/解決先・選択source・根拠高/hashを保持する。生Statement全体は保存しない。encrypted_formは取得設計5.3に従い本文・暗号文・そのhashを保存しない。operation_jsonは取得設計5.6の固定種別ごとの列相当の型付きpayload（定義、供給変更、Namespace登録、Alias操作）に限定する。名称は観測データとして扱う。未知取引は共通フィールドのみ。Mongo ObjectId・cosignature・不要なpayloadは永続化しない。

取引明細はblock_revisionに属する。新しいブロック改訂で明細内容が変わらない場合も、初期は必要な明細が揃う改訂単位で保存する。明細が保持範囲外である場合は再取得なしに空集合を作らず、明細coverageと既存中間値の入力版を保持する。ブロック改訂の採用時に必要な明細・中間値・事実を同時に整合させる。取引明細は120暦日＋当日保証、置換暫定は120日保証。期限後の削除は管理操作のみ。削除対象の子明細のみ明示的に削除し、無期限の統計/事実/根拠は連鎖削除しない。永続根拠には世代・高・hash・親hash/index・改訂等の安定論理キーを保存し、削除可能なtransaction_idへの必須FKを設けない。

### 3.4 索引と品質の引継ぎ

初期の検索キーはblocks(generation_id,height)、block_revisions(block_id,revision)、block_headsのPK、block_revisions(timestamp_utc_ms)、transactions(block_revision_id,transaction_type)、transaction_addresses(involved_address,transaction_id)、transfers(sender_address,transaction_id)、transfers(resolved_recipient,transaction_id)、settings_checks(network_identifier,operation,attempted_at_ms)。実際の固定クエリと複合索引の最終整理は3-5。数値TEXTの辞書順による範囲比較は禁止。品質は疎なフィールド理由と照合根拠、対象範囲coverageを分離し、欠損した取引集合を空としない。content_digestは正規化された値・意味のある品質・入力根拠の同一性判定用で、run_idや取得時刻だけでは新改訂を作らない。正準符号化と採用原子性は3-3/3-5で確定する。

今回のテーブル分割、内部代理キー、内部embedded_index=-1、必要な解決根拠のみの保存は通常の詳細設計判断。改訂単位の明細複製には容量増加の可能性があり、保持管理で扱う。基本設計変更、実装、実機検証、試験は行わない。次は3-3。

### 3.5 ノード・照合・未照合候補

| テーブル | 列・キー |
| --- | --- |
| nodes | node_id I PK, node_ref T UQ (UUID), network_identifier I FK, origin_kind T (configured/discovered), origin_internal T, node_public_key B nullable, main_public_key B nullable, operator_status T (declared/unverified), registered_at_ms I |
| node_states | node_id I PK/FK, state T (candidate/eligible/excluded), reason T nullable, consecutive_failures I, consecutive_lags I, exclusion_step I, excluded_until_ms I nullable, last_checked_at_ms I nullable, last_success_at_ms I nullable, last_selected_run_id T nullable |
| node_events | node_event_id I PK, node_id I FK, run_id T FK, event_kind T (selected/excluded/restored/replaced), reason T, occurred_at_ms I, evidence_json J |
| node_reports | run_id T FK, network_identifier I FK, node_id I FK, report_seq I, role T (primary/check/tiebreak), generation_id B nullable, identity_status T, height I nullable, finalized_height I nullable, finalized_hash B nullable, epoch I nullable, point I nullable, score_high T nullable, score_low T nullable, observed_at_ms I nullable, acquisition T, transport_secure I, quality_json J, PK(run_id,network_identifier,node_id,report_seq) |
| cross_checks | cross_check_id I PK, run_id T FK, generation_id B FK, height I, node_id I FK, block_hash B nullable, header_digest B nullable, result T (match/mismatch/evidence_missing), checked_at_ms I, evidence_json J, UQ(run_id,generation_id,height,node_id) |
| header_candidates | generation_id B FK, height I, block_hash B, node_id I FK, header_json J, observed_at_ms I, run_id T FK, PK(generation_id,height,block_hash,node_id) |

- origin_internalは接続に必要な値であり、参照層のクエリ・結果・ログに含めない。参照にはnode_refだけを使う。
- node_reportsはノードが報告した値、run_network_boundariesは採用境界を保持し、一方から他方を上書きしない。M05の観測は5.1に従う。
- header_candidatesは2台目の照合がない間の候補である。採用データの表、coverage、カーソルから参照しない。照合に成功して採用された高は候補を削除してよい。採用境界と一致しないhashの候補は、矛盾の根拠に使われた場合を除き、120日後に管理操作で削除できる。保持する件数は世代ごとに最大6,000高とし、新しい側を優先する。
- cross_checksは、採用した境界・チャンク端と不一致の根拠を残す。一致した中間高の照合は、チャンクの根拠に範囲としてまとめる。

## 4. STEP 3-3 中間集計・統計結果・改訂管理（確定）

統計設計2〜4/6/7を保存契約へ具体化する。型略記は3節に従う。15分基礎窓はUTCの900000ms整列、半開区間。確定と暫定を独立させ、暫定混合結果は固定H/F/Pに適合する場合のみ採用する。

### 4.1 テーブル契約

| テーブル | 列・キー |
| --- | --- |
| metric_definitions | metric_id T, definition_version I, definition_digest B, unit_kind T, value_kind T, composition_kind T, contract_json J, PK(metric_id,definition_version) |
| accumulator_definitions | accumulator_id T, definition_version I, codec_version I, contract_json J, PK(accumulator_id,definition_version) |
| aggregate_series | series_id I PK, generation_id B FK, kind T (base/metric/comparison), definition_key T, definition_version I, finality T, dimensions_json J, series_key B UQ |
| aggregate_periods | period_id I PK, series_id I FK, start_ms I, end_ms I, period_kind T, comparison_key_json J, period_key B UQ |
| aggregate_revisions | aggregate_revision_id I PK, period_id I FK, revision I, run_id T, adopted_at_ms I, state T (adopted/revoked), acquisition T, completeness T, value_json J nullable, coverage_json J, evidence_json J, input_digest B, content_digest B, UQ(period_id,revision), UQ(period_id,aggregate_revision_id) |
| aggregate_heads | period_id I PK/FK, aggregate_revision_id I, FK(period_id,aggregate_revision_id) |
| aggregate_inputs | aggregate_revision_id I FK, input_index I, input_kind T, stable_key_json J, input_revision I nullable, input_digest B nullable, range_json J, PK(aggregate_revision_id,input_index) |
| aggregate_members | aggregate_revision_id I FK, member_kind T, member_key B, PK(aggregate_revision_id,member_kind,member_key) |
| aggregate_bins | aggregate_revision_id I FK, bin_kind T, bin_key T, count T, PK(aggregate_revision_id,bin_kind,bin_key) |
| aggregate_keyed_values | aggregate_revision_id I FK, value_kind T, member_key B, value T, PK(aggregate_revision_id,value_kind,member_key) |

seriesのdefinition_keyはkindに応じaccumulator_idまたはmetric_id、comparisonでは元metric_idと比較契約版をdimensionsに含む。定義表への対応は保存処理で検証。dimensionsはカタログで許可された正規化条件（block_type、placement、transaction_type、通貨ID、条件ID/版、対象アドレス等）のみ。全体と区分別を別系列とし、未指定と未知を区別。比較期間・基準日・比較方式はperiod_keyに含める。baseは15分整列のみ、比較以外のcomparison_key_jsonは固定空オブジェクト。暫定系列のperiodは境界（6.8）を持ち、異なる境界の値を同じ現行値としない。period_kindはbase15m/fixed30m/day/week/month/custom等を区別するが、同じ意味の範囲を重複合成しない。定型保存は既存設計の対象に限定し、任意参照の結果をキャッシュ書込みしない。全表STRICT、外部キーと一意性を適用する。論理キーのdigest一致時は正準キーも照合する。

### 4.2 基礎窓の保存内容

| 中間値グループ | scalar payload / 子表 |
| --- | --- |
| M01 | block_type別件数、空ブロック件数、空判定母数、サイズ・間隔のsum/count/min/max、先頭末尾と直前根拠、間隔の正確な値別度数 |
| M02 | Difficulty sum/count/min/max、最終対象高と値・品質 |
| M03 | T/E、type/placement別件数、Transfer暗号形式true/false/unknown、容量の同一母集団ΣD/ΣC、min/max比率、満杯数・母数 |
| M04 | 鍵別件数、F/I/R別sum/count、宛先別報酬額、先頭末尾の発行額・高 |
| M06 | placement別正送金件数、額有効数、sum/maxと取引根拠、不明数 |
| M07 | 条件版・対象別related件数、対応type別件数、方向/placement別count/sum、自己送金数、各母数 |
| M08 | 関与識別子集合、top-level/embedded署名鍵集合、対象・有効・欠損数 |
| M09 | 手数料sum/count、top-level type別実支払sum/count、全/非空別multiplier度数と母数 |
| M10 | 操作分類/placement別件数、分類不明数・欠損数 |

各グループの必要な区分は統計設計の対応表に限定する。任意の組合せを事前展開しない。M05/M11は観測表（3-4）、M12は日次/期間値から計算し、基礎窓に比較値を加算保存しない。scalar payloadは版付き固定スキーマ、整数は正準十進文字列、有理数は分子分母、欠損null。集合はaggregate_membersに元のbytes24/32を格納し完全一致で和集合を求める。初期は辞書圧縮・近似集合を導入しない。度数はaggregate_binsの正準値別件数、鍵別件数/報酬額はaggregate_keyed_valuesに保存。集計はPythonの正確な数値演算で行いTEXTのSQL数値集計をしない。分布の表示階級だけでは中央値を復元できないため正確な値別度数を保持する。最大値等の根拠は安定論理キーで保持する。

### 4.3 入力根拠と合成

coverage_jsonは要求時刻範囲、対象/採用高の非重複区間、期待/取得/有効/欠損/不正/適用外数（母集団別）、境界根拠、確定/暫定内訳、理由を保持する。入力区間は高さの半開区間を原則とし、最大高+1がINTEGER範囲外になる場合はJSONの正準十進で表現する。aggregate_inputsは明細の安定キーと採用改訂、または中間窓/統計の論理キーと改訂を記録する。連続する明細は高範囲と順序付き入力manifest digestでまとめられるが、採用入力の特定に必要な高/hash/改訂対応を無期限の確定根拠として保持する。取引集合はblock_revision単位の内容digest・coverageで識別し、取引明細削除後も根拠を失わない。欠損/未評価区間、使った設定版、窓境界の前後ブロックもmanifestに含む。窓の外にある高を根拠に不一致とした場合は、その高・hash・時刻と矛盾のIDも残す。削除可能な明細への必須FKを設けない。根拠は再現可能性の保証と区別し、旧動的入力が失われれば再現不能と返す。

確定窓と暫定窓の同一高を二重計上しない。F/Pが窓を横切る場合は対象高を正確に分離した入力または明細で再計算する。任意期間は整列窓と端数明細の非重複合成。古い取引明細がなく対応する中間値がない条件/端数は非対応または保持範囲外。ブロック系は無期限明細から再計算可能。集合・度数・鍵別件数を正確に合成し、平均やHHIの平均、ユニーク数の加算をしない。M12の日次平均は別定義。通貨/定義/条件/世代が不適合なら混ぜない。

### 4.4 改訂と同一性

正準符号化は版付きUTF-8 JSON、固定順序の型付きキー配列、オブジェクトキー順序固定（Unicodeコードポイント順）、余分な空白なし、bytesは小文字hex、整数は正準十進文字列、bool/nullはJSON型、浮動小数禁止。集合/度数/鍵別値は型別キーの決定的順序で列挙し、SHA-256の入力に含める。文字列は意味を変えるUnicode正規化を行わない。digestは領域識別子とcodec版を含め、異なる種別のキーと区別する。公開reference_id形式はSTEP 4。content_digestは値・品質・意味のある入力根拠を含み、run_id/取得時刻/動的鮮度だけの変化を除外する。digest一致時は保持された正準内容と照合し、衝突を正常な同一性と扱わない。

採用済み改訂は不変。候補を検証し、同一内容なら改訂を増やさず、正常な補完/訂正のみ新改訂とheadを原子的に採用する。失敗候補は実行/品質履歴へ記録しheadを置換しない。確定履歴訂正は管理者承認。暫定取消は取消改訂とhead解除、確定再取得は独立した確定系列への採用。確定採用後に暫定混合系列を使う場合は現在境界に合わせ再計算する。旧参照の値を変更しない。明細修正で旧/新窓、隣接間隔、条件別中間値、依存する保存統計/比較を再計算対象にする。非可逆な集合等を推測で差し引かない。未再計算の依存結果を現行の正常値として公開しない。3-5で原子更新または明示的な再計算待ち管理を具体化する。

### 4.5 保持と索引

確定基礎窓・確定統計・採用改訂・必要根拠は無期限。置換済み暫定の値・中間子表は120日保証、事実/取消履歴の無期限保持とは区別する。保持期限後の削除は管理操作のみ。子表は所属改訂と一体で保持し、削除可能な明細や暫定入力の削除で確定統計を連鎖削除しない。初期索引はaggregate_series(generation_id,kind,definition_key,definition_version,finality)、aggregate_periods(series_id,start_ms,end_ms)、aggregate_revisions(period_id,revision)、aggregate_inputsのPK、各子表PK。依存範囲検索の索引・再計算待ち管理は3-5。動的参照は一貫したread transactionで行い書込まない。正確な集合と旧改訂の保持による容量増加は残余リスク。実測を前提とせず、必要になれば保持規則を変えず物理圧縮を検討する。

通常の詳細設計判断として共通系列/改訂表、正確な集合・度数の子表、正準digest方式を採用。基本設計変更、DDL実装、実機検証、試験は行わない。次は3-4。

## 5. STEP 3-4 観測履歴・観測事実・抽出条件（確定）

統計設計5/7、取得設計6/7の保存契約。型略記は3節に従う。観測は取得時点の記録でありfinality=not_applicable。事実の確定状態とは区別する。以下の履歴は無期限保持し、実行ログの削除と連動させない。

### 5.1 チェーン観測

| テーブル | 列・キー |
| --- | --- |
| chain_observations | observation_id I PK, network_identifier I FK, generation_id B nullable, run_id T, source_series_id T, node_id I FK, scheduled_slot_ms I nullable, attempted_at_ms I, observed_at_ms I nullable, finished_at_ms I, acquisition T, identity_status T, height I nullable, finalized_height I nullable, finalization_epoch I nullable, finalization_point I nullable, reported_finalized_hash B nullable, latest_hash B nullable, latest_timestamp_ms I nullable, finalized_timestamp_ms I nullable, verified_anchor_height I nullable, verified_anchor_hash B nullable, settings_version I nullable, evidence_json J, quality_json J |
| chain_observation_metrics | observation_id I FK, definition_version I, previous_observation_id I nullable FK, stagnation_start_observation_id I nullable FK, height_gap I nullable, time_gap_ms I nullable, finalized_block_age_ms I nullable, finalized_height_delta I nullable, stagnation_duration_ms I nullable, coverage_json J, quality_json J, PK(observation_id,definition_version) |

source_series_idはノードと接続設定の組を識別する非秘密の安定IDとし、照合ノードの選出変更で異なるノードを同じ系列にしない。値はノードの報告値であり、採用境界ではない。URLや資格情報を含めない。世代未確認時はgeneration_idをNULLとし、報告値と検証済みアンカーを区別する。設定版は同一世代のものだけ参照する。失敗試行も保存し、観測時刻・数値を捏造しない。予定slotの欠測はSTEP 5の予定記録と照合する。停滞は連続成功観測のみ、端点差は欠測を明示して算出可能。前回点と開始点の系列・時刻・世代整合を検証する。観測入力は不変、定義変更時の派生値は別定義版。既存定義で誤り訂正が必要な場合は旧値を保持する改訂を追加する（5.4の共通観測改訂方式）。

### 5.2 Nodewatch

| テーブル | 列・キー |
| --- | --- |
| node_observation_groups | group_id I PK, network_identifier I FK, generation_id B nullable, run_id T, scheduled_slot_ms I nullable, started_at_ms I, finished_at_ms I, identity_status T, source_observed_at_ms I nullable, source_freshness T, quality_json J |
| node_scope_attempts | group_id I FK, scope T (api/peer), started_at_ms I, finished_at_ms I, acquisition T, raw_row_count I nullable, invalid_row_count I nullable, duplicate_row_count I nullable, request_profile_version I, quality_json J, PK(group_id,scope) |
| node_observation_records | record_id I PK, group_id I FK, raw_equality_digest B, collision_ordinal I, main_public_key B nullable, node_public_key B nullable, endpoint T nullable, version T nullable, rest_version T nullable, roles I nullable, height I nullable, finalized_height I nullable, is_healthy I nullable, is_ssl_enabled I nullable, quality_json J, UQ(group_id,raw_equality_digest,collision_ordinal), UQ(group_id,record_id) |
| node_record_scopes | group_id I, record_id I, scope T, occurrence_count I, PK(group_id,record_id,scope), FK(group_id,record_id), FK(group_id,scope) |
| node_observation_metrics | group_id I FK, scope T (api/peer/combined), definition_version I, observed_at_ms I nullable, value_json J nullable, coverage_json J, quality_json J, PK(group_id,scope,definition_version) |

取得中に全raw JSONオブジェクトの厳密同一性を確認してから正規化する。digestは候補識別のみで衝突時は別ordinalとし、正規化後の同値や鍵共有で統合しない。生JSONは永続化しない。scope対応と出現回数によりraw件数・重複数・結合件数を説明可能にする。成功scopeの有効オブジェクトのみレコード化し、失敗を空集合にしない。scope内の再試行は最終採用応答だけを集計し、個別試行の結果は取得履歴へ記録する。combinedは同一groupのみ、片側失敗は部分、両側失敗はnull。scope観測時刻は成功応答完了、combinedはgroup完了。元観測時刻・網羅性・世代は根拠なしに補完しない。roles未知ビットを保持し、健康/SSL/版/鍵欠損と不正の内訳を保持する。endpointは取得設計の検証済み必要情報のみ、個別ノードへの接続は行わない。value_jsonは統計設計5.3の固定型、件数・マップは正確な整数。raw件数の照合はscope別、combinedはscope間の重複を含む根拠を別記する。

### 5.3 条件と観測事実

| テーブル | 列・キー |
| --- | --- |
| extraction_conditions | generation_id B FK, condition_id T, kind T, created_at_ms I, PK(generation_id,condition_id) |
| condition_versions | generation_id B, condition_id T, condition_version I, condition_json J, registered_at_ms I, effective_from_ms I, effective_from_height I nullable, reason T, PK(generation_id,condition_id,condition_version), FK(generation_id,condition_id) |
| condition_changes | change_id I PK, generation_id B, condition_id T, condition_version I, changed_at_ms I, action T, label T nullable, reason T, FK(generation_id,condition_id,condition_version) |
| condition_heads | generation_id B, condition_id T, condition_version I, enabled I, label T nullable, PK(generation_id,condition_id), FK(generation_id,condition_id,condition_version) |
| condition_evaluations | evaluation_id I PK, generation_id B, condition_id T, condition_version I, run_id T, evaluation_kind T (normal/retroactive), requested_range_json J, evaluated_range_json J, coverage_json J, input_manifest_json J, finality T, evaluated_at_ms I, FK(generation_id,condition_id,condition_version) |
| events | event_id B PK, generation_id B, condition_id T, condition_version I, event_type T, definition_version I, identity_key_json J, height I, block_hash B, parent_hash B nullable, parent_index I nullable, embedded_index I nullable, target_address B nullable, FK(generation_id,condition_id,condition_version) |
| event_revisions | event_id B FK, revision I, run_id T, adopted_at_ms I, finality T, event_timestamp_ms I nullable, payload_json J, quality_json J, evidence_json J, reason T nullable, content_digest B, PK(event_id,revision) |
| event_heads | event_id B PK, revision I, FK(event_id,revision) |
| event_relations | event_id B, revision I, related_event_id B, related_revision I, relation_kind T, evidence_json J, PK(event_id,revision,related_event_id,related_revision,relation_kind), FK(event_id,revision), FK(related_event_id,related_revision) |

条件の意味変更は新version、ラベル・有効化/無効化は変更履歴とheadで管理する。適用終了点は変更履歴から復元し、過去の条件値を上書きしない。固定抽出にも固定条件ID/版を登録する。条件値は正の原子単位閾値と通貨ID、実アドレス等の型付き固定スキーマ。初期個別条件は未設定。実行開始時の有効条件集合を実行境界に記録する。遡及評価は当時の有効期間と別に保存し、評価履歴から現行coverageを再構成できるよう、重複区間は最新の採用済み根拠を選び、件数を単純加算しない。現行coverageの物理索引/分割は3-5。未評価・判定不能・正常0件を区別する。

event_idは統計設計7.2と4.4の正準符号化に従う32bytes SHA-256。範囲インフレ変更の両端はidentity_key_jsonと根拠に保持し、heightは後側の根拠高であって正確な発生高ではない。親/内部位置と対象アドレスを安定キーに含める。取引明細への必須FKは設けない。事実改訂のpayloadは統計設計7.1の固定型。event_headsは取消を含む最新採用改訂を指し、通常参照では取消を除外する。旧参照は不変。取消理由・根拠を保存し、置換や範囲変更の関連は確認できるものだけ登録する。確定再取得は独立検証、確定矛盾は管理者承認まで停止。条件変更だけで旧事実を取消さない。事実と評価coverage、対応する統計の更新は3-5で整合させる。

### 5.4 観測の訂正・参照と索引

観測時点の取得内容を後日の値で置換しない。派生値の同一定義内訂正には observation_metric_corrections（kind T, observation_key_json J, definition_version I, revision I, value_json J, coverage_json J, quality_json J, reason T, adopted_at_ms I, run_id T, correction_key B PK）を使用し、元の派生値をrevision=1、訂正を2以上とする。論理キー/改訂の一意性と対象観測の存在を保存処理で検証する。最新採用訂正を参照し、過去改訂を維持する。観測値そのものの誤りは品質訂正として元値を残す。後続停滞系列への影響を再評価し、未修復の結果を正常値として返さない。参照ID・ページングはSTEP 4。

初期索引: chain_observations(network_identifier,source_series_id,observed_at_ms,observation_id)、同(network_identifier,attempted_at_ms)、node_observation_groups(network_identifier,finished_at_ms,group_id)、node_record_scopes(group_id,scope,record_id)、events(generation_id,event_type,height,event_id)、events(generation_id,condition_id,condition_version,height)、event_revisions(adopted_at_ms,event_id,revision)、condition_evaluations(generation_id,condition_id,condition_version,evaluated_at_ms)。時刻範囲のイベント参照用索引と変更順の安定ページングは3-5/STEP 4で整理する。観測点を時系列で保持し、日次のノード数加算・欠測補間は行わない。最新試行と最後の利用可能値を区別する。人格別既読・通知・重要度の表は作らない。

今回のテーブル分割、観測訂正履歴、条件変更履歴は通常の詳細設計判断。Nodewatchの元データ網羅性・鮮度は未確認のまま扱う。基本設計変更、実装、実機検証、試験は行わない。次は3-5。

## 6. STEP 3-5 原子更新・カーソル・索引・障害時処理（確定）

取得設計3.4/3.5/7、統計設計2/7、保存設計2〜5に従う。型略記は3節に従う。単一writerを維持し、収集全体を単一トランザクションにしない。

### 6.1 実行境界と進捗

| テーブル | 列・キー |
| --- | --- |
| collection_runs | run_id T PK, trigger_kind T, scheduled_slot_ms I nullable, started_at_ms I, finished_at_ms I nullable, state T, reason T nullable, config_digest B |
| run_network_boundaries | run_id T FK, network_identifier I FK, generation_id B nullable, settings_version I nullable, height I nullable, finalized_height I nullable, provisional_ceiling I nullable, height_hash B nullable, finalized_hash B nullable, epoch I nullable, point I nullable, height_timestamp_ms I nullable, finalized_timestamp_ms I nullable, boundary_status T (adopted/held/single_node/stopped), primary_node_id I nullable, check_node_id I nullable, observed_at_ms I nullable, conditions_json J, evidence_json J, quality_json J, PK(run_id,network_identifier) |
| boundary_heads | generation_id B PK/FK, run_id T FK, adopted_at_ms I |
| acquisition_attempts | attempt_id I PK, run_id T FK, network_identifier I FK, generation_id B nullable, operation T, scope T nullable, start_height I nullable, end_height I nullable, started_at_ms I, finished_at_ms I nullable, acquisition T, issue_json J, evidence_json J |
| coverage_intervals | coverage_id I PK, generation_id B FK, data_kind T, finality T, scope_key B, start_height I, end_height I, acquisition T, completeness T, evidence_json J, run_id T FK |
| collection_cursors | generation_id B FK, data_kind T, scope_key B, origin_height I, contiguous_height I nullable, anchor_hash B nullable, updated_run_id T FK, PK(generation_id,data_kind,scope_key) |
| chunk_progress | generation_id B FK, data_kind T, scope_key B, finality T, pending_start I, pending_end I, width I, reason T nullable, min_width_failed I, updated_run_id T FK, PK(generation_id,data_kind,scope_key,finality,pending_start) |
| pending_recomputations | pending_id I PK, generation_id B FK, target_kind T, target_key B, target_json J, cause_run_id T FK, reason T, created_at_ms I, UQ(generation_id,target_kind,target_key) |
| schedule_versions | network_identifier I FK, kind T (chain/nodewatch), schedule_version I, effective_from_ms I, effective_to_ms I nullable, period_minutes I, phase_minutes I, enabled I, PK(network_identifier,kind,schedule_version) |
| run_schedule_slots | run_id T FK, network_identifier I, kind T, schedule_version I, slot_ms I, attempt_state T, PK(network_identifier,kind,schedule_version,slot_ms), FK(network_identifier,kind,schedule_version) |
| work_class_states | network_identifier I FK, work_class T, last_served_run_id T nullable, starved_runs I, last_skip_reason T nullable, PK(network_identifier,work_class) |
| management_history | action_id T PK (UUID), action T, network_identifier I nullable, generation_id B nullable, started_at_ms I, finished_at_ms I nullable, state T, reason T, impact_json J |

実行境界は初回照合で固定し、H/F/Pや条件を途中で差し替えない。boundary_headsは、boundary_status=adoptedの実行だけが更新する。保留・1台だけ・停止の実行は、境界の記録を残すがboundary_headsを変えない。境界の終了時再確認は別attemptとして記録する。run_id参照は永続実行境界へFKを設ける。実行境界と採用根拠は無期限、詳細な再試行診断は90日保持の運用ログと区別し、採用根拠に必要な情報は無期限保持する。範囲は両端含む正の高さで保存し、外部の半開区間表現へ変換する際は任意精度を使用する。

data_kindはblocks、transactions、statements、key_links、balance_detailsとする。balance_detailsは残高復元の入力（取得設計5.8）が揃った範囲を示し、M01〜M12の完全性に影響させない。coverageのacquisition・completenessは採用した内容の状態を表し、照合していない候補では作らない。

coverage_intervalsは現行の非重複区間を世代・データ種別・確定区分・scope_key別に保持する。scope_keyは固定の正準条件（必要なら指標/条件版）を識別し、異なる条件を混ぜない。重複更新時は旧区間を分割して置換し、隣接区間は品質・根拠を損なわない場合だけ結合する。履歴根拠は採用改訂・実行境界・評価履歴に残す。欠損・未確認・取得失敗と正常な空集合を区別する。既存正常値に対する失敗試行は現行coverageを劣化させず試行履歴へ記録する。ただし矛盾や取消が確認された場合は現行利用可否を更新する。

カーソルは確定系の連続処理済み範囲を示し、指標別の完全性や全履歴取得済みを保証しない。origin_heightは初期収集対象の開始高であり、Genesisまで取得済みとはみなさない。ブロック/取引/Receipt等の必要なcoverageを独立管理し、各カーソルは対応する確認済み連続区間のみ進める。未確認接続・欠損を越えて進めない。後方の履歴補完は別範囲として扱い、originの拡張は連続性確認後に行う。暫定は固定P以内の現行採用範囲と再確認対象を管理し、単調増加カーソルを正本にしない。明細削除は取得済み履歴を消さず保持可否を別管理する。

縮小チャンクの継続状態はchunk_progressに保持する。別世代や別対象には流用しない。縮小を決定した時点で短いwriter transactionに記録する。範囲から除くのは、採用後のcoverageで当該データ種別がacquiredかつ採用済みとなった高だけとし、取得を試みた範囲や部分成功の結果では除かない（6.2と同時更新）。一部だけが採用された場合は、残りの連続区間ごとに行を分け、それぞれの幅と理由を保つ。失敗・期限終了・再起動後も未処理範囲と幅を復元できること。coverage/カーソルは失敗で進めない。状態の参照は運用設計2.2/5.4に従う。

### 6.2 コミット単位

1. OS排他ロックを取得し、実行開始と固定境界を短いトランザクションで保存する。
2. 取得元通信、正規化、検証、候補計算をDB書込トランザクション外で行う。取得設計のコミット前hash照合を行う。
3. BEGIN IMMEDIATE後に世代、採用head、固定条件、対象入力版、設定の採用範囲、未解決矛盾、再計算待ちが、候補計算時に読んだ版と一致することを確認する。一つでも変わっていれば候補を捨てて2からやり直す（同一実行で最大3回、以後は再計算待ちに残す）。
4. 有効な明細改訂、head、取消、影響する基礎窓、事実、条件評価、coverage、カーソル、chunk_progress、矛盾の登録・解消（6.6）、現行境界を同一トランザクションで更新する。coverage・カーソル・chunk_progressは、このトランザクションで採用した結果から計算する。独立した有効指標は品質を明示して採用できる。
5. 値を採用しない場合でも、確認した矛盾は登録し、影響範囲の再計算待ちを同じトランザクションで作る。依存する定型統計/比較を同時に更新できない場合は、その対象をpending_recomputationsに同時登録する。基礎窓の再計算も予算内に完了しない場合は同様に無効化し、旧headを現行正常値として利用させない。
6. COMMIT成功後のみ処理済みと扱う。失敗時はROLLBACKし、別の短いトランザクションで可能な範囲の失敗履歴を記録する。

観測グループは独立したコミット単位。Nodewatch片側失敗もscope結果とcombinedを一体保存する。世代停止状態・根拠は原子的に保存し、既存確定値を無断変更しない。確定採用と対応暫定head解除、暫定置換と旧事実取消を分離コミットしない。同一入力の再実行では改訂を増やさない。実行終了時の照合失敗で以前の正常コミットを一括削除しない。

### 6.3 再計算待ちと参照整合性

pendingは耐久性のある内部作業記録であり外部ジョブ基盤を追加しない。対象は旧/新時刻窓、隣接ブロック間隔、条件評価、依存する保存統計、M12の影響期間、観測派生値、M13の資格・重み・Proof対応・評価・シナリオ・残高復元。target_kindはbase_window、metric_period、window_assignment、event_scope、observation_metric、series_range、voting_scopeとする。入力変更時に影響範囲を漏れなく登録し、重複対象は統合する。対象キーと正準内容を照合する。依存対象を列挙し切れない場合は保守的な系列/範囲単位で登録し、その範囲を現行正常値として扱わない。再計算は現行採用入力から行い、結果採用とpending解除を同一トランザクションで実行する。失敗時はpendingを維持する。再計算待ちの窓は、集計期間がその一部だけを含む場合も該当する。参照CLIは同一read transaction内でpendingとheadを確認し、未修復値を現行完全値として返さない。安全な現行入力から動的再計算可能な場合のみその値を返し、そうでなければ一時利用不能または部分結果とする。旧改訂の明示参照は旧根拠として可能。参照から修復書込みや元DB取得を開始しない。

### 6.4 索引

既定のPK/UQを重複作成しない。3.4/4.5/5.4の索引に加え、以下を初期候補とする。固定クエリとの最終照合はSTEP 4で行う。

| 対象 | 複合索引 |
| --- | --- |
| ブロック | blocks(generation_id,height,block_id)、block_revisions(timestamp_utc_ms,block_id,block_revision_id) |
| coverage | coverage_intervals(generation_id,data_kind,finality,scope_key,start_height,end_height) |
| 実行 | collection_runs(started_at_ms,run_id)、acquisition_attempts(run_id,network_identifier,operation,started_at_ms) |
| 再計算 | pending_recomputations(generation_id,target_kind,created_at_ms,pending_id) |
| ノード・照合 | node_states(state,excluded_until_ms)、node_reports(node_id,observed_at_ms)、cross_checks(generation_id,height) |
| 矛盾 | contradictions(generation_id,state,kind)、contradiction_scopes(target_kind,start_value,end_value) |
| 事実 | event_revisions(event_timestamp_ms,event_id,revision)、event_revisions(adopted_at_ms,event_id,revision) |
| 取引 | transactions(block_revision_id,transaction_type,parent_index,embedded_index) |

外部キーの子側検索に必要な索引を確保する。期間・世代・種別で先に範囲を限定する。任意SQL、TEXT数値の辞書順比較、全件走査を前提とする検索は提供しない。索引追加は固定参照契約に必要なものに限定する。実機計画測定は今回行わない。

### 6.5 異常終了と容量不足

起動時にOSロックを取得してから未終了runを確認し、前プロセスが終了していることを前提にinterruptedとして記録する。コミット済みcoverage/head/pendingから再開し、runの終了フラグだけで取得済みと判断しない。COMMIT結果が不明な場合は接続を閉じ、再接続後に採用状態を照合する。未コミットのカーソルを進めない。WAL回復はSQLiteに任せ、WAL/SHMを手動削除しない。

busyは残予算内のbusy_timeoutで打ち切る。制約違反・型不整合は候補を拒否し、既存headを維持する。SQLITE_FULL/IOERR/CORRUPT等は書込みを中止し、安全な参照が可能な場合のみ既存値を提供する。DB障害時に同じDBへ失敗記録を書けない場合は安全な外部運用ログへ記録する。破損DBを自動初期化しない。空き容量はDB/WAL/バックアップの所在ファイルシステムを考慮し、基本設計の10%未満で履歴補完停止、5%未満で書込停止を適用する。WAL増大時は長時間readerと容量を確認し、強制checkpointで通常収集を無期限に待たせない。復元は3-6、再開操作・時間予算はSTEP 5。

通常の詳細設計判断として範囲coverage、独立カーソル、耐久pending、チャンク原子更新を採用する。広範囲訂正では再計算が複数実行にまたがり、一時的に参照不能となり得る。基本設計変更、実装、実機検証、試験は行わない。次は3-6。

### 6.6 矛盾の台帳

取得設計3.10の矛盾を次の表で持続させる。

| テーブル | 列・キー |
| --- | --- |
| contradictions | contradiction_id T PK (UUID), generation_id B nullable, network_identifier I FK, kind T, subject_key B, subject_json J, state T (open/resolved), detected_run_id T FK, detected_at_ms I, last_seen_at_ms I, resolved_at_ms I nullable, resolution_kind T nullable (reverified/admin), resolution_run_id T nullable, action_id T nullable, resolution_json J nullable |
| contradiction_sides | contradiction_id T FK, side_index I, height I nullable, block_hash B nullable, node_id I nullable, observed_at_ms I, value_json J, evidence_json J, PK(contradiction_id,side_index) |
| contradiction_scopes | contradiction_id T FK, scope_index I, target_kind T (height_range/time_range/data_kind/setting), data_kind T nullable, start_value I nullable, end_value I nullable, scope_json J, PK(contradiction_id,scope_index) |

- subject_keyは世代・種類・対象高・hash・項目群の正準digestとする。state=openの同じsubject_keyは1件だけとし（部分一意索引）、再検出では根拠の側と最終確認時刻を加える。解消後に再発した場合は新しいIDを作り、前のIDをsubject_jsonに記す。
- openの間は、該当するheadがない、値がNULLである、対象の高が今回の取得範囲外である、固定H/Fが変わった、のいずれによっても解消しない。解消は取得設計3.10の条件を満たした照合結果か、承認済みの管理操作だけが行う。
- 検出時は、登録、影響範囲のcoverageのmismatch化、依存結果の再計算待ちを同じトランザクションで行う。解消時も、状態の変更と影響範囲の再計算待ちを同じトランザクションで行う。coverageと台帳の片方だけを更新しない。
- 固定H・Fの時刻は、採用した実行だけでなく矛盾に関係した実行の値も残す。新しい採用のときは、候補の範囲について、(1)高さが最も近い採用済みブロック（両側）、(2)同じ高・hashの過去の境界観測、(3)高さが最も近い過去の境界観測（両側）、(4)範囲に影響するopenの矛盾の各側、と時刻を比べる。採用済み集合は、openの矛盾に含まれる高を除いて単調に保たれるため、この比較で離れた高との逆転も検出できる。
- 停止中・取得失敗中でも、取得済みの根拠による登録を行える。

### 6.7 現行利用可否

派生結果と採用データの現行利用可否は、保存値として複製せず、同じ読取りトランザクション内で次の順に判定する。先に該当したものを採る。

| 判定 | 条件 | 参照層への引渡し |
| --- | --- | --- |
| 停止による制限 | DB破損、整合性を確認できない | 値を返さない |
| 矛盾あり | 対象範囲にopenの矛盾が重なる | 不一致。当該指標が依存しない矛盾は除く |
| 再計算待ち | 対象または依存入力がpendingにある | 現行値として利用不可。安全な現行入力から動的に計算できる場合を除く |
| 境界外 | 暫定値の境界がboundary_headsと異なる（6.8） | 現行値として利用不可 |
| 現行採用値 | 上記に該当せず、採用headがある | 完全性・鮮度を付けて返す |
| 値なし | 採用headがない | 未取得・欠損・未照合を区別して返す |

ネットワークの停止は、それだけでは保存済みの確定値を無効にしない。停止理由と影響範囲を付け、矛盾の範囲に含まれる値だけを利用不可とする。

### 6.8 暫定系列の境界

| テーブル | 列・キー |
| --- | --- |
| provisional_boundaries | aggregate_revision_id I PK/FK, run_id T FK, height I, finalized_height I, provisional_ceiling I, height_hash B, finalized_hash B |

- 暫定系列の改訂は、計算に使った境界を1行で保持する。現行値として使えるのは、run_idがboundary_headsの実行と同じ場合、または、H・F・Pとhashが同じ場合だけとする。
- 暫定の入力にできるのは、verified_run_idが当該境界の実行であるブロックだけとする。前回から保持するブロックは、今回の境界との照合が成立したときにverified_run_idを更新する。更新しなかったブロックは未照合の高として不足に数える。
- 確定基礎窓は境界の行を持たず、Fの更新だけでは無効にしない。

### 6.9 検証条件（保存・採用）

| 条件 | 期待結果 |
| --- | --- |
| 候補計算後、書込み前に入力版・設定範囲・矛盾が変わる | 候補を採用せずに再計算する |
| 書込みの各段階での強制終了と再起動 | 採用・coverage・カーソル・chunk_progress・pending・矛盾がすべて旧状態か、すべて新状態になる |
| 縮小チャンクの一部だけが採用される | 残りの範囲と幅が残り、次回に再開する |
| 値を採用せず矛盾だけを検出 | 台帳・coverage・pendingが一致し、旧完全値を現行完全値として返さない |
| 矛盾のある高を含まない範囲の更新、固定Fの更新、NULL化 | 矛盾はopenのまま残る |
| 解消条件を満たす再取得 | 矛盾の解消と再計算待ちが同時に記録され、再計算後に現行値へ戻る |
| 保留の実行の後の参照 | boundary_headsと暫定の現行値が変わらない |
| 別の実行の未照合暫定ブロックがある | 暫定値に入らず、不足として示す |
| 同じ入力の再実行 | 改訂・矛盾・事実が増えない |

## 7. STEP 3-6 保持管理・バックアップ・復元（確定）

基本設計6.2/7.4/7.5の具体化。保持保証は取得成功済みデータに適用し、未取得期間の存在を保証しない。保持期限は削除許可の下限であり自動削除時刻ではない。

### 7.1 保持と削除

確定ブロック・報酬・設定・世代・確定中間値/統計/改訂・観測・事実/取消・条件/評価・採用根拠/実行境界、ブロックヘッダの追加項目、ノードの報告・選出履歴、照合結果、矛盾の台帳は無期限。基本設計6.2の階層7（Voting履歴、Proof・鍵・資格・重み、残高復元の再検証に必要な根拠・改訂・再開情報）も無期限とし、M13詳細設計6章の表が独立して保持するため、取引明細の削除の影響を受けない。取引明細はJST当日と直前120暦日を保証する。削除判定は管理操作開始時のJST日付Dを固定し、D-120日の00:00より厳密に前の確認済みUTC換算時刻のみ対象とする。時刻不明・設定不明は削除対象外。置換済み暫定の明細/中間値は置換・取消採用時刻から120×24時間を保証し、取引明細の暦日保証も該当する場合は両方を満たすまで削除しない。現行暫定head・再確認待ちの必要入力は対象外。確定block_head自体は無期限保護するが、その配下の取引明細は保証期限経過後、必要な確定中間値・事実・根拠が揃いpendingがない場合に限り削除可能。ログは90日（設定可）、バックアップは7世代（設定可）のみ自動整理可能。実行根拠をログと一緒に削除しない。

purgeは初期無効。明示有効化、対象世代/範囲/種別、理由、削除候補件数、影響する参照粒度・条件、保護対象と未解決pendingを提示し、管理者の実行承認を必要とする。計画時の採用版・境界を実行時に再照合し、変更時は再計画する。削除前に検証済み整合バックアップを確保する。確定中間値・観測事実・必要根拠が欠落している範囲、再計算に必要な入力、無期限保持対象への必須参照がある範囲、openの矛盾の影響範囲、M13の残高復元の入力としてまだ正規化変動へ変換していない範囲は削除しない。チャンク単位で子明細を削除し保持状態と管理履歴を同時コミットする。途中停止時は完了範囲を明示し再実行可能とする。取得済みcoverage・カーソルを削除で巻き戻さない。

retention_intervals（generation_id B, data_kind T, finality T, start_height I, end_height I, availability T, action_id T FK, updated_at_ms I, evidence_json J）を非重複区間として保持し、必要なら改訂/論理キー別の削除記録を追加する。availabilityは保持中/明示削除済みを区別し、未取得は取得coverageから判定する。再取得で明細が戻った場合は保持状態を更新し削除履歴はmanagement_historyに残す。古い期間の参照は保存済み中間値の対応境界/条件に限定し、削除済み入力の動的旧参照は利用不能とする。SQLiteの空きページは再利用する。通常purgeでVACUUMを強制せず、物理縮小は別の明示保守として空き容量・停止時間・バックアップを確認する。

### 7.2 日次バックアップ

初期1日1回、直近7個の成功した検証済み日次世代を保持する。JST日付単位で成功を管理し、失敗日は次回予算内で再試行する。同日手動バックアップや復元前退避は日次7世代と区別し、自動整理対象を明示する。保存先は管理設定、別媒体を推奨。共通OS排他ロックを取得し、収集/管理writerと排他する。Python sqlite3.Connection.backupによるSQLite Online Backup APIを使用し、WALを含むコミット済み整合状態を取得する。稼働DB本体の単純コピー、WAL/SHMの別々のコピーを正式バックアップとしない。

保存先の空き容量を確認し、所有者限定ディレクトリに一時ファイルを作成する。有限の時間予算でbackupを実行し、出力接続を閉じ、独立したDBファイルとして検証する。application_id、user_version、schema_migrations、PRAGMA integrity_check（okのみ）、foreign_key_check（違反0件）、世代/採用head/カーソル/保持状態、現行境界、openの矛盾とcoverageの対応、M13の採用headと再開状態の主要整合条件を確認する。全統計の再計算や元DBへの接続は要求しない。SHA-256、ファイルサイズ、作成UTC時刻、JST日付、スキーマ版、世代と採用境界の概要をmanifestに記録する。秘密情報は含めない。ファイルとmanifestを一時ディレクトリ内で同期し、同一ファイルシステムのrenameで完成世代として公開、親ディレクトリを同期する。途中成果は成功世代に数えない。新世代の検証・公開成功後にのみ古い日次世代を整理する。最新成功を失敗で上書きしない。バックアップ履歴は管理履歴と外部manifestで確認可能とし、バックアップ自身の完了記録がそのコピーに含まれないことを許容する。

### 7.3 verify / restore

verifyは指定された管理対象バックアップのmanifest、サイズ、digest、DB整合性、対応スキーマ版を確認する。digestは偶発破損検知であり悪意ある改変への認証ではない。復元は自動実行しない。対象バックアップ、取得時刻、復元で失われる以後の観測/改訂/条件/進捗、必要な再取得範囲を提示し、理由と管理者承認を得る。現行DBが破損し差分を確認できない場合は影響不明と明示する。

収集timerを停止し、writerと参照CLIの新規起動を保守状態で禁止、既存接続を終了させる。共通排他ロックと参照側の保守ゲート（通常参照は共有、復元は排他）を用い、接続が残る場合は復元を中止する。通常収集と参照は並行可能。検証済みバックアップを現行DBと同じファイルシステムの一時領域へコピーし再検証する。現行DBと対応WAL/SHMを閉じた状態で退避し、復元候補を配置する。破損時も現行ファイルを無断削除しない。復元操作の段階・退避先・候補識別をDB外の耐久保守記録に記載し、各段階のrenameとディレクトリ同期を行う。複数ファイルの置換全体が原子的とは仮定しない。中断時は保守ゲートを維持し、記録に基づき旧一式への復帰または候補の検証完了を管理者が選択する。異なるDBのWAL/SHMを混ぜない。復元後に整合性・版・主要参照を確認し、失敗時は退避一式に戻す。成功後に復元記録を新DBと外部運用ログに残す。

復元直後は収集を自動再開せず、登録世代・保存済み確定アンカーを取得設計に従って照合する。バックアップ内のcoverage/head/pending/カーソルを基準に不足範囲を再取得する。復元時点より後のNodewatch/チェーン観測は現在値で再現しない。欠測として明示する。条件や設定も復元時点の版へ戻るため管理者が確認する。旧バックアップへの復元で失われた改訂番号が再利用されても別内容を同一公開参照IDにしないよう、STEP 4で内容/入力digestを含む識別契約を確定する。旧参照が失われた場合は利用不能とする。外部利用側のカーソルが復元後の最新位置より先にある場合の再同期契約もSTEP 4で定める。

### 7.4 容量と運用引継ぎ

DB/WAL/バックアップ/退避先のファイルシステム別に空き容量を確認する。基本設計の10%未満で履歴補完停止、5%未満で書込停止を維持し、容量不足を理由に明細を自動削除しない。バックアップ先不足時はバックアップ失敗として記録し、既存の検証済み世代を先に消さない。日次バックアップは同一媒体障害を防がず、別媒体の設定が必要。復元時のデータ損失は最終成功バックアップ以後に及び、日次周期は24時間以内の復旧点を保証しない。復元に必要な容量・時間は実データ量に依存する。初期は増分バックアップ、外部ストレージサービス、独自圧縮を必須にしない。スケジュール・CLI管理操作・保守ゲート実装の詳細はSTEP 5。

STEP 3完了。通常の詳細設計判断としてSQLite Backup API、manifest、検証後ローテーション、保守ゲートと退避復元を採用。基本設計変更、DDL実装、実機検証、試験は行わない。STEP 4で参照契約・索引・復元後の参照ID/変更カーソルを照合する。

## 8. STEP 4-4からの保存契約補足

[参照詳細設計4](04-reference.md)に従いreference_state（singleton, incarnation UUID, data_revision INTEGER, last_change_seq INTEGER）とevent_revisions.change_seq（一意、正整数）を追加する。参照可能な状態変更とdata_revision、事実採用とchange_seqは同一transactionで更新する。復元時は保守ゲート内でincarnationを更新する。公開参照IDはincarnationに依存しない。観測識別子はrun UUIDと観測種別/scopeを使用する。DDLは実装工程。

## 9. STEP 6-2 領域間契約の補足

- 取得層の高さ範囲は両端含む。管理CLIの半開区間は入力時に変換し、上端+1の計算はPython intで行う。時間窓はUTC半開区間。境界を混同しない。
- Transferの正送金件数は正確な額が未確定でも既知の正の通貨量で成立する場合がある。transfersに xym_positive_status (I nullable, 1=正が確定、0=非正が確定、NULL=未確認) と xym_known_lower_bound (T nullable) を追加し、正確なxym_amountとは独立保存する。下限を正確な総額・最大額として使用しない。通貨設定版・解決根拠は既存列に保持する。
- 基礎窓の中間値は統計設計の許可区分ごとに必要な母数・有効数・欠損数を保存する。M08の関与集合は対応するtransaction_type別、署名鍵集合は対応するplacement/type別にも保持する。M01/M02/M03容量/M04/M09のblock_type対応指標は必要な区分別中間値または無期限ブロック明細から正確に計算する。任意組合せを事前展開しない。M06/M07/M10の明細限定フィルターは保持外で保証しない。
- schedule_versionsの有効期間は半開区間、同一network/kindで重複禁止。run_schedule_slotsは予定試行の一意性を担い、手動観測はslotなし。観測表のslotはrun_id/network/kindと合わせて予定版を特定する。未試行slotは予定履歴から導出し、架空の観測行を作らない。予定版・試行履歴は無期限保持。
- management_history.action_idはUUID文字列に統一し、retention_intervals等の参照列も同型。内部代理キーを公開IDと混同しない。
- 確定採用時に暫定統計の依存範囲を同時に無効化または再計算する。固定Pが後退した場合も現行暫定集計から対象外高さを除き、履歴の取消とは区別する。古いheadを現行正常値として返さない。

## 10. STEP 6-3 管理・参照状態の補足

network_series_stateを系列別管理許可・停止の正本とする。全体書込停止は外部障害マーカーまたはDBの共通状態で管理し、Nodewatchをchain停止に連動させない。設定適用履歴は非秘密digest、適用時刻、影響系列、理由、action_idをmanagement_historyに記録する。refresh-settingsの未完了要求はnetwork別の管理状態に要求action_idと要求時刻を保存し、成功した設定確認と同じtransactionで解除する。失敗・再起動で消さない。管理履歴impact_jsonは正規化対象・変更前後・未処理範囲・結果を含む固定版付き構造。バックアップ試行はmanagement_historyに予定JST日、試行時刻、結果、backup_id（成功時）を記録し、ロック競合でDBに書けない試行は所有者限定state記録で再試行間隔を管理する。ログだけを再試行判定の正本にしない。

## 11. STEP 6-4 実装範囲の限定

定期保存する集計は15分基礎窓と標準30分採用統計を中心とし、日・週・月・任意期間・比較は既存中間値から参照時に計算する。既存仕様で必要な採用改訂・根拠は保持するが、全期間・全条件の事前展開、動的結果の永続キャッシュ、汎用依存グラフエンジンは要求しない。再計算待ちは固定対象種別と範囲で管理する。正確な集合、確定根拠、改訂履歴の保持を容量節約のために近似・削除しない。論理表の契約を満たす限り、物理索引や内部クラスの追加は固定クエリに必要なものに限定する。

## 12. 変更記録

| 日付 | 内容 |
| --- | --- |
| 2026-12-02 | 初版の確定、STEP 4・6に伴う補足（8〜11章） |
| 2026-12-29 | 設定（3.1）に、M13・残高復元が使う項目を加えた |
| 2026-12-29 | 再確定した基本設計6、7.4、8.7に合わせて改訂。取得根拠・採用データ・派生結果の層（2.1）、ノードと照合（3.5）、現行境界とchunk_progress（6.1）、矛盾の台帳・現行利用可否・暫定系列の境界（6.6〜6.8）、検証条件（6.9）を追加した。SQLite正本、型、改訂方式、保持期間、バックアップの契約は変えていない |
