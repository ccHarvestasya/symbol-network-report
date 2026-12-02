# STEP 3 — 保存

- 状態: 策定中（2026-12-02）
- 正本: [基本設計](../basic-design/basic-design.md) 6/7.2〜7.5/8、[統計指標設計](../basic-design/metrics-design.md)、[参照契約設計](../basic-design/reference-contract.md)
- 前工程: [取得・正規化](01-acquisition.md)、[統計](02-statistics.md)

## 1. 設計項目

| 項目 | 内容 | 状態 |
| --- | --- | --- |
| 3-1 | DB全体構成・型・接続方式 | 確定 |
| 3-2 | チェーン世代・設定・ブロック・取引明細 | 確定 |
| 3-3 | 中間集計・統計結果・改訂管理 | 確定 |
| 3-4 | 観測履歴・観測事実・抽出条件 | 未着手 |
| 3-5 | 原子更新・カーソル・索引・障害時処理 | 未着手 |
| 3-6 | 保持管理・バックアップ・復元 | 未着手 |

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
| 管理・保持 | 管理判断の理由、保持/削除状態、スキーマ情報 | 3-5/3-6 |

これらは論理グループであり、各指標・各ネットワークごとに個別テーブルを増設しない。固定の共通列を持つ関係テーブルを基本とし、指標固有の可変構造だけ版付きの型検証済みJSON等で保持できる。検索・結合・一意性に必要なキーは専用列にする。永続化対象はSTEP 1/2で決めた必要データに限定する。公開CLIの型と内部テーブルは独立する。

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

### 2.6 次工程

3-2で世代・設定・ブロック・取引明細の具体テーブルを決める。3-3以降で採用改訂、索引、トランザクション、保持・バックアップを具体化する。単一DB、U64/任意精度整数のTEXT、WAL/FULL、STRICT、busy_timeout等は今回の通常設計判断。現行実機のSQLiteバージョン、実データ量・I/O性能の新規測定は行っていない。設計上の必要条件を記述し、個別の不足が生じた時点だけ確認する。基本設計の変更、実装、試験は行わない。

## 3. STEP 3-2 チェーン世代・設定・ブロック・取引明細（確定）

取得設計3〜7、統計設計3/4/7、基本設計6.2を具体化する。以下は物理テーブル設計の列・キー契約でありDDL実装ではない。I=INTEGER、T=TEXT、B=BLOB、J=型検証済み版付きJSONを格納するTEXT。PK/FK/UQは主キー/外部キー/一意制約。特記しない識別列・版・時刻・状態はNOT NULL。観測値は取得設計の欠損許容に従いNULL可とし、理由をquality_json(J)に保持する。run_idは3-5で定義する永続実行境界への参照。全世代横断の内部整数IDは公開識別子にしない。

### 3.1 ネットワークと設定

| テーブル | 列・キー |
| --- | --- |
| networks | network_identifier I PK (0x68/0x98), active_generation_id B nullable, enabled I, collection_state T, stop_reason T nullable, updated_at_ms I |
| chain_generations | generation_id B PK, network_identifier I FK, nemesis_hash B, generation_hash_seed B, registered_at_ms I, registration_run_id T, registration_reason T, UQ(network_identifier,nemesis_hash), UQ(network_identifier,generation_id) |
| chain_settings | generation_id B FK, settings_version I, epoch_adjustment_seconds I, currency_mosaic_id T, currency_divisibility I, currency_start_height I, currency_duration T, enable_verifiable_receipts I, block_generation_target_seconds I, max_transactions_per_block I, protocol_version T, effective_from_height I, effective_to_height_exclusive I, observed_at_ms I, evidence_json J, quality_json J, PK(generation_id,settings_version) |
| settings_checks | check_id I PK, network_identifier I FK, generation_id B nullable, settings_version I nullable, run_id T, operation T, attempted_at_ms I, finished_at_ms I nullable, acquisition T, identity_status T, evidence_json J, quality_json J |

active_generation_idは同一networkの登録世代のみ。設定チェックの世代・設定版は複合FKで照合する。登録世代は不変、世代切替は現行ポインタ変更のみ。設定値・適用根拠の変更は新settings_version。適用高不明はNULLとし現在設定を過去へ自動適用しない。適用範囲の後日判明も旧根拠を破壊せず新設定版で記録する。24時間周期の再確認は同値なら設定版を増やさずsettings_checksへ記録する。最終成功と最終試行を区別する。設定チェックの失敗で既知の設定を消さない。容量使用率の上限値は取得設計6.3/7.7に従う。設定根拠には確認済み対象高・ハッシュ・取得操作・適用可否を含め、認証情報・接続URLは保存しない。設定版、チェック履歴、登録履歴は無期限保持。

### 3.2 ブロックと採用ポインタ

| テーブル | 列・キー |
| --- | --- |
| blocks | block_id I PK, generation_id B FK, height I, block_hash B, first_seen_at_ms I, UQ(generation_id,height,block_hash), UQ(generation_id,height,block_id) |
| block_revisions | block_revision_id I PK, block_id I FK, revision I, run_id T, settings_version I nullable, finality T, adopted_at_ms I, timestamp_ms I, timestamp_utc_ms I, previous_block_hash B, block_type I, version I, size I, difficulty T, signer_public_key B, beneficiary_address B, fee_multiplier I, total_fee T, top_level_count I, total_transaction_count I, statements_count I, inflation_amount T, harvest_payout_total T, capacity_limit I, capacity_used I, quality_json J, evidence_json J, content_digest B, UQ(block_id,revision), UQ(block_id,block_revision_id) |
| block_heads | generation_id B, height I, finality T (finalized/provisional), block_id I, block_revision_id I, PK(generation_id,height,finality), FK(generation_id,height,block_id), FK(block_id,block_revision_id) |
| block_rewards | block_revision_id I FK, primary_id I, secondary_id I, receipt_index I, receipt_type I, receipt_version I, mosaic_id T, amount T, target_address B nullable, quality_json J, PK(block_revision_id,primary_id,secondary_id,receipt_index) |

block_revisionsの設定版は所属blockの世代に限定する（保存処理で照合）。finalityは改訂の状態、headは現在採用先。取消改訂はheadから外し履歴に残す。確定と暫定が同じ高さで重複集計されないよう確定採用と暫定head解除を同一トランザクションで行う。確定hash矛盾は停止し管理者承認まで置換しない。設定版・容量・Receiptの品質は独立し、不明を0としない。block_rewardsはHarvest_Fee/Inflationの必要な正規化Receiptのみを保持し、その他のReceipt本文を複製しない。報酬の合計と実受取先を保持し、手数料/インフレの受取先別按分を推定しない。確定ブロックと改訂・報酬は無期限、置換済み暫定明細は120日保証。時刻・設定の訂正による窓移動は3-3/3-5で扱う。

### 3.3 取引明細

| テーブル | 列・キー |
| --- | --- |
| transactions | transaction_id I PK, block_revision_id I FK, parent_index I, embedded_index I (-1=top-level、0以上=embedded), parent_hash B, transaction_type I, version I, signer_public_key B, size I nullable, max_fee T nullable, actual_fee T nullable, addresses_known I nullable, quality_json J, UQ(block_revision_id,parent_index,embedded_index) |
| transaction_addresses | transaction_id I FK, involved_address B, PK(transaction_id,involved_address) |
| transfers | transaction_id I PK/FK, sender_address B, unresolved_recipient B, resolved_recipient B, xym_amount T, encrypted_form I, mosaic_resolution_json J, address_resolution_json J, quality_json J |
| transaction_operations | transaction_id I PK/FK, operation_kind T, mosaic_id T nullable, namespace_id T nullable, operation_json J, quality_json J |

parent_indexは取得設計のtop-level index。embedded_index=-1は内部保存専用で公開時null。親行の存在、同一block_revision、親hash一致、Aggregate種別、連続indexを保存時に照合する。トップレベルhashは同一block_revision内で部分一意制約を付す。内部取引のhashを捏造しない。size/max_fee/actual_feeはtop-levelのみ、actual_fee=size×fee_multiplier。addresses_knownは関与集合の確認済み空と欠損を区別する。関与アドレスはmeta.addressesの未解決識別子集合を保持し、送金方向はtransfersの実アドレスを使用する。

transfersのxym_amountは正確に確認された通貨額のみ、未知ならNULL。mosaic_resolution_jsonは通貨判定に必要な元ID・数量・解決ID・選択したReceiptSource・品質を保持する。非通貨mosaicの全明細の恒久保存は要求しないが、通貨判定不能の根拠は残す。address_resolution_jsonは元/解決先・選択source・根拠高/hashを保持する。生Statement全体は保存しない。encrypted_formは取得設計5.3に従い本文・暗号文・そのhashを保存しない。operation_jsonは取得設計5.6の固定種別ごとの列相当の型付きpayload（定義、供給変更、Namespace登録、Alias操作）に限定する。名称は観測データとして扱う。未知取引は共通フィールドのみ。Mongo ObjectId・cosignature・不要なpayloadは永続化しない。

取引明細はblock_revisionに属する。新しいブロック改訂で明細内容が変わらない場合も、初期は必要な明細が揃う改訂単位で保存する。明細が保持範囲外である場合は再取得なしに空集合を作らず、明細coverageと既存中間値の入力版を保持する。ブロック改訂の採用時に必要な明細・中間値・事実を同時に整合させる。取引明細は120暦日＋当日保証、置換暫定は120日保証。期限後の削除は管理操作のみ。削除対象の子明細のみ明示的に削除し、無期限の統計/事実/根拠は連鎖削除しない。永続根拠には世代・高・hash・親hash/index・改訂等の安定論理キーを保存し、削除可能なtransaction_idへの必須FKを設けない。

### 3.4 索引と品質の引継ぎ

初期の検索キーはblocks(generation_id,height)、block_revisions(block_id,revision)、block_headsのPK、block_revisions(timestamp_utc_ms)、transactions(block_revision_id,transaction_type)、transaction_addresses(involved_address,transaction_id)、transfers(sender_address,transaction_id)、transfers(resolved_recipient,transaction_id)、settings_checks(network_identifier,operation,attempted_at_ms)。実際の固定クエリと複合索引の最終整理は3-5。数値TEXTの辞書順による範囲比較は禁止。品質は疎なフィールド理由と照合根拠、対象範囲coverageを分離し、欠損した取引集合を空としない。content_digestは正規化された値・意味のある品質・入力根拠の同一性判定用で、run_idや取得時刻だけでは新改訂を作らない。正準符号化と採用原子性は3-3/3-5で確定する。

今回のテーブル分割、内部代理キー、内部embedded_index=-1、必要な解決根拠のみの保存は通常の詳細設計判断。改訂単位の明細複製には容量増加の可能性があり、保持管理で扱う。基本設計変更、実装、実機検証、試験は行わない。次は3-3。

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

seriesのdefinition_keyはkindに応じaccumulator_idまたはmetric_id、comparisonでは元metric_idと比較契約版をdimensionsに含む。定義表への対応は保存処理で検証。dimensionsはカタログで許可された正規化条件（block_type、placement、transaction_type、通貨ID、条件ID/版、対象アドレス等）のみ。全体と区分別を別系列とし、未指定と未知を区別。比較期間・基準日・比較方式はperiod_keyに含める。baseは15分整列のみ、比較以外のcomparison_key_jsonは固定空オブジェクト。period_kindはbase15m/fixed30m/day/week/month/custom等を区別するが、同じ意味の範囲を重複合成しない。定型保存は既存設計の対象に限定し、任意参照の結果をキャッシュ書込みしない。全表STRICT、外部キーと一意性を適用する。論理キーのdigest一致時は正準キーも照合する。

### 4.2 基礎窓の保存内容

| 中間値グループ | scalar payload / 子表 |
| --- | --- |
| M01 | 件数、空判定母数、サイズ・間隔のsum/count/min/max、先頭末尾と直前根拠、間隔の正確な値別度数 |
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

coverage_jsonは要求時刻範囲、対象/採用高の非重複区間、期待/取得/有効/欠損/不正/適用外数（母集団別）、境界根拠、確定/暫定内訳、理由を保持する。入力区間は高さの半開区間を原則とし、最大高+1がINTEGER範囲外になる場合はJSONの正準十進で表現する。aggregate_inputsは明細の安定キーと採用改訂、または中間窓/統計の論理キーと改訂を記録する。連続する明細は高範囲と順序付き入力manifest digestでまとめられるが、採用入力の特定に必要な高/hash/改訂対応を無期限の確定根拠として保持する。取引集合はblock_revision単位の内容digest・coverageで識別し、取引明細削除後も根拠を失わない。欠損/未評価区間もmanifestに含む。削除可能な明細への必須FKを設けない。根拠は再現可能性の保証と区別し、旧動的入力が失われれば再現不能と返す。

確定窓と暫定窓の同一高を二重計上しない。F/Pが窓を横切る場合は対象高を正確に分離した入力または明細で再計算する。任意期間は整列窓と端数明細の非重複合成。古い取引明細がなく対応する中間値がない条件/端数は非対応または保持範囲外。ブロック系は無期限明細から再計算可能。集合・度数・鍵別件数を正確に合成し、平均やHHIの平均、ユニーク数の加算をしない。M12の日次平均は別定義。通貨/定義/条件/世代が不適合なら混ぜない。

### 4.4 改訂と同一性

正準符号化は版付きUTF-8 JSON、固定順序の型付きキー配列、オブジェクトキー順序固定（Unicodeコードポイント順）、余分な空白なし、bytesは小文字hex、整数は正準十進文字列、bool/nullはJSON型、浮動小数禁止。集合/度数/鍵別値は型別キーの決定的順序で列挙し、SHA-256の入力に含める。文字列は意味を変えるUnicode正規化を行わない。digestは領域識別子とcodec版を含め、異なる種別のキーと区別する。公開reference_id形式はSTEP 4。content_digestは値・品質・意味のある入力根拠を含み、run_id/取得時刻/動的鮮度だけの変化を除外する。digest一致時は保持された正準内容と照合し、衝突を正常な同一性と扱わない。

採用済み改訂は不変。候補を検証し、同一内容なら改訂を増やさず、正常な補完/訂正のみ新改訂とheadを原子的に採用する。失敗候補は実行/品質履歴へ記録しheadを置換しない。確定履歴訂正は管理者承認。暫定取消は取消改訂とhead解除、確定再取得は独立した確定系列への採用。確定採用後に暫定混合系列を使う場合は現在境界に合わせ再計算する。旧参照の値を変更しない。明細修正で旧/新窓、隣接間隔、条件別中間値、依存する保存統計/比較を再計算対象にする。非可逆な集合等を推測で差し引かない。未再計算の依存結果を現行の正常値として公開しない。3-5で原子更新または明示的な再計算待ち管理を具体化する。

### 4.5 保持と索引

確定基礎窓・確定統計・採用改訂・必要根拠は無期限。置換済み暫定の値・中間子表は120日保証、事実/取消履歴の無期限保持とは区別する。保持期限後の削除は管理操作のみ。子表は所属改訂と一体で保持し、削除可能な明細や暫定入力の削除で確定統計を連鎖削除しない。初期索引はaggregate_series(generation_id,kind,definition_key,definition_version,finality)、aggregate_periods(series_id,start_ms,end_ms)、aggregate_revisions(period_id,revision)、aggregate_inputsのPK、各子表PK。依存範囲検索の索引・再計算待ち管理は3-5。動的参照は一貫したread transactionで行い書込まない。正確な集合と旧改訂の保持による容量増加は残余リスク。実測を前提とせず、必要になれば保持規則を変えず物理圧縮を検討する。

通常の詳細設計判断として共通系列/改訂表、正確な集合・度数の子表、正準digest方式を採用。基本設計変更、DDL実装、実機検証、試験は行わない。次は3-4。
