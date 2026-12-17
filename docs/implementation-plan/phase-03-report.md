# Phase 03 — 基本統計・永続化 成果報告

状態: 実装完了・独立レビュー待ち（2026-12-16、`feat/phase-03`、mainの `c6458fd` 起点）。作業指示は [phase-03.md](phase-03.md)。

本書は実装結果の記録であり、凍結した要件・基本設計・詳細設計・実装計画を変更しない。

## タスク別の実装結果

| ID | 実装 | 主なファイル |
| --- | --- | --- |
| P03-01 | network・実行・実行境界・世代・設定版（内容digestで重複排除）・設定適用範囲（非重複、開放終端は根拠必須、run/action由来のどちらか1つ）・設定確認履歴・取得試行のDDLと保存処理。ブロック改訂（観測列はすべてNULL許容、内容digest）・採用head（高さ×確定区分）・取引明細（トップレベル/埋込、埋込は手数料列NULL）。確定hash矛盾と暫定による確定上書きは `AdoptionConflict`、同一内容・確定の格下げは改訂を増やさない。確定採用で同じ高さの暫定headを外す | `storage/sql/chain.sql`、`storage/chain.py`、`storage/blocks.py`、`storage/codec.py` |
| P03-02 | coverage区間（取得結果を要求範囲内の状態へ変換、分割置換、同状態・同実行・同根拠の隣接結合、非重複検査、完全な区間を欠損・未確認で劣化させない、確定採用時に暫定区間を除去）、連続カーソル（originを含む完全区間を確定headの連結確認つきでつなぎ、欠損・未確認を越えない、後退しない）、欠損補完時の未確認接続の確定、縮小チャンク継続状態の保存・復元・解除 | `storage/progress.py` |
| P03-03 | 15分基礎窓・30分固定窓の境界、基礎窓中間値4種（block/difficulty/transaction/fee）の系列・期間・改訂・head・入力根拠・度数子表、基礎窓2個からの30分統計の合成。中間値は正準JSON＋度数子表で保存し、型注釈に従って厳密に復元 | `statistics/windows.py`、`statistics/basic.py`、`statistics/payload.py`、`storage/sql/aggregate.sql`、`storage/aggregates.py`、`operations/aggregation.py` |
| P03-04 | M01: 件数、種別別件数、空ブロック件数・比率（空判定不明を0にしない）、サイズ合計・平均・最小・最大、生成間隔の平均・中央値（度数からの正確な中央値）・最小・最大・分布区分、期間内互換間隔 | `statistics/basic.py`、`statistics/metrics.py` |
| P03-05 | M02: Difficultyのlatest（最終高の値が不明ならnull、以前の値で代用しない）/mean/min/max（64bit超の合計を保持） | 同上 |
| P03-06 | M03: トップレベル・全体・埋込件数、placement×type別件数（不明typeは `missing`）、Aggregate Complete/Bonded件数、Transfer件数、容量使用量・上限・加重使用率・最小/最大と該当高・満杯ブロック件数/比率（上限不一致・未確認・適用外を区別） | 同上 |
| P03-07 | M09: ブロック手数料総和、取引別実支払の合計・平均・type別合計、fee multiplier分布（全ブロック、非空ブロック） | 同上 |
| P03-08 | 確定系列は確定headだけ、暫定系列は実行境界のF以下の確定head＋F+1..Pの暫定headを重複なく合成（`HeadView`）。確定headの変化は両系列、暫定headの変化は暫定系列だけを再計算。暫定値を確定系列へ昇格しない | `storage/blocks.py`、`operations/aggregation.py`、`operations/adoption.py` |
| P03-09 | `adopt_chunk`: 1つの書込みトランザクション（BEGIN IMMEDIATE）で、世代・network・実行・実行境界の照合 → epochの整合確認 → 明細改訂とhead → coverage・接続確定・カーソル・縮小状態 → 影響する基礎窓（変化したheadの旧/新時刻と隣接高の窓）と30分統計 → 再計算待ち → `data_revision` を更新。途中失敗で全体をROLLBACK。採用しない結果は `record_attempt` で別の短いトランザクションに記録。窓数上限超過分・時刻未帰属の高さは再計算待ちに登録し、`recompute_pending` が採用と解除を同一トランザクションで行う。未修復の待ちがある30分統計は内部参照で `pending` とする | `operations/adoption.py`、`storage/progress.py` |

DDLは `DEVELOPMENT_SCHEMA_VERSION = 5`（PR #4の指摘対応で保存形式を3回変更し、2→3→4→5と更新）、`DDL_RESOURCES = ("common.sql", "chain.sql", "aggregate.sql")`。開発DBは移行せず再初期化する（Phase 01の方針どおり）。正準digestのドメインに `scope_key`、`settings_content`、`block_revision`、`transaction_set`、`metric_definition`、`accumulator_definition`、`aggregate_series`、`aggregate_period`、`aggregate_input`、`aggregate_content`、`pending_target` を追加し、品質理由コードに統計用（`capacity_limit_mismatch`、`capacity_unverified`、`time_unassigned`、`recomputation_pending`、`interval_invalid`、`empty_judgement_unknown`、`fee_unverified`、`adopted_value_conflict`）を追加した。

## 試験結果

| コマンド | 結果 |
| --- | --- |
| `uv sync --locked` | 成功 |
| `uv run ruff format --check .` | 99 files already formatted |
| `uv run ruff check .` | All checks passed |
| `uv run pytest` | 486 passed（Phase 02時点397件＋89件） |
| `git diff --check` | 問題なし |

追加した試験:

- `tests/unit/test_basic_statistics.py`（30件）: 窓境界（境界時刻は次の窓）、前後ブロックによる完全性・待機・欠損・連結不一致・時刻順不一致・時刻未帰属、空窓の0と未定義のnull、生成間隔の適用外/無効/有効、2窓合成の正確な平均（窓平均の平均にならない）・latestの合成順非依存・正確な中央値、空判定不明、種別の不明コード保持、64bit超のDifficulty合計と保存形式の往復、M03件数・容量使用率の状態別扱い、M09の手数料・multiplier分布、中間値の保存形式の往復と未知フィールド拒否。
- `tests/unit/test_storage_progress.py`（4件）: coverageの分割置換・隣接結合・劣化防止・重複拒否。
- `tests/integration/test_report_flow.py`（16件、模擬チェーン＋一時ディレクトリの実SQLite）: 確定/暫定系列の分離と期待値、再実行・別runでの再取得で改訂が増えないこと、途中失敗の全体ROLLBACK、採用不能な結果の拒否と試行記録、欠損越しの区間とカーソル非前進・補完後の接続確定とカーソル前進、確定採用による暫定headの置換と二重計上なし、暫定による確定上書きの拒否、epoch不明時の時刻未帰属pending、epoch不一致の拒否、窓数上限による再計算待ちと修復、縮小状態の保存・復元・解除、世代・networkの混在拒否、設定適用範囲の重複拒否、定義表の登録。
- `tests/integration/test_report_quality.py`（36件、同じ構成）: `fde86b6` のレビュー指摘1〜10の回帰試験。品質判定、確定値の矛盾と一時取得失敗の区別、暫定の部分取得・再取得・再編成、設定版の追加、時刻未帰属の待ちの段階的解除、途中開始のカーソル。加えて、手数料照合の不一致の検出・伝播・解除（10件）。
- `tests/integration/test_storage_schema.py`（3件追加）: 保存形式変更前の版2〜4の開発DBを、DDLが同じでも非互換と判定し、DBを変更せず参照・書込みを拒否すること。

## PR #4レビュー指摘への対応（2026-12-17）

いずれも凍結設計への不適合の修正で、設計の変更はない。

| 指摘 | 対応 | 根拠 |
| --- | --- | --- |
| 空の度数区分を持つ窓の再計算が `aggregate content digest collision` になる | 内容digest・保持内容との照合・子表への保存で、0件の度数と空の区分を除いた同じ正準形を使う | 統計設計2.6（同一内容の再実行で改訂を増やさない） |
| 非空ブロックのmultiplier欠損が非空分布の品質に出ない | 中間値 `fee.base` に非空と判定できた対象数 `nonempty_count` を追加し、有効数が不足すれば `field_missing` の部分とする。空判定不明の高は、multiplierの有無によらず `empty_judgement_unknown` に数える | 統計設計3.5（対象数・有効数を別々に保存） |
| 期間が不完全でも `block.interval_within_period_mean` が端点差の値を返す | 期間の品質が完全でなければ値をnullにし、品質と理由コードは維持する | 統計設計3.2（互換指標） |

中間値 `fee.base` の保存形式と、空の度数区分を含む内容digestが変わる。DDLは変わらないが保存形式に互換性がないため、`DEVELOPMENT_SCHEMA_VERSION` を2から3に上げた。版2の開発DBは `development_incompatible` と判定して参照・書込みとも拒否する。既存の開発DBの削除・再初期化は本対応では実施していない。

### `fde86b6` のレビュー指摘1〜10

設計の変更はない。このレビューは `fde86b6` の作成者と同じ作業者が行ったもので、独立レビューの代替ではない。

| 指摘 | 対応 | 根拠 |
| --- | --- | --- |
| 1. 種別が不明・未知のブロックが容量の対象数から漏れ、`complete` になる | 適用外と確認できたブロック以外をすべて対象数に含め、判定できない高があれば `capacity_unverified` の部分とする | 統計設計3.7 |
| 2. ブロック手数料と照合できない実支払が `complete` になる | `fee_unverified` の未確認とする。照合して異なる場合は従来どおり `fee_mismatch` の不一致 | 統計設計3.5 |
| 3. 取引件数が未照合でも `complete` になる | 照合済みの高が不足すれば `coverage_unverified` の未確認とする | 統計設計7.5 |
| 4. 有効な入力がない指標が0になる | 有効な入力がなければnullとする。取得済みブロックが1件もない不完全な窓も同じ。完全な空窓の0は維持する | 統計設計7.5 |
| 5. 確定値の矛盾を確認しても旧値が `complete` のまま残る | 一時取得失敗と矛盾を区別する（次項） | 統計設計7.5 |
| 6. 暫定のcoverageが採用した明細と食い違う | 取引・Statementのcoverageを、採用した改訂の内容に合わせる。同じhashで既知の項目が欠けた候補は採用せず、明細とcoverageをともに維持する | 保存設計6.1 |
| 7. 無関係な設定版の追加で改訂が増える | epochの根拠を、その値を最初に確認した設定版に固定し、UTC変換に使った場合だけ記録する。実際に適用した設定版は従来どおり根拠に残す | 統計設計2.6、保存設計4.4 |
| 8. 時刻未帰属の待ちが解除されない | 採用と同じトランザクションで、まだ時刻が不明な高さだけに縮小・解除する。原因の実行と登録時刻は引き継ぐ | 保存設計6.3 |
| 9. カーソルの開始高が後ろへずれる | 最初の確定チャンクの開始高で必ず作成し、開始高が欠損・未確認の間は連続範囲なしとする | 保存設計6.1 |
| 10. 件数欠損の理由コードが不一致になる | `field_missing`、`transaction_count_mismatch`、`coverage_unverified` を区別する | 統計設計7.5 |

指摘5の判定は次のとおり。いずれも作業者判断で、値の訂正は行わない。

| 同じhashの確定ブロックを再取得した結果 | 扱い |
| --- | --- |
| 保存済みの既知項目が欠けた、または不正な行のため照合できない | 一時取得失敗とみなし、値・明細・品質を変えない |
| 不足していた項目を補った | 新しい改訂として採用する |
| 双方で読めた値、または取引・Statementの集合が異なる | 値と明細を維持したまま、矛盾した項目と観測値を改訂の根拠に記録する。その項目に依存する指標だけを `adopted_value_conflict` の不一致とする |
| 記録済みと同じ矛盾を再び観測した | 改訂を増やさない |
| 矛盾した項目を読み直し、保存済みの値と一致した | 矛盾の記録を解消する。部分取得で読めなかった項目の記録は残す |

hashが異なる場合は従来どおり `AdoptionConflict` で停止する。暫定の同じhashの矛盾は、承認を要する訂正ではないため最新の見え方で置換する。

回帰試験26件は修正前の `fde86b6` のコードでも実行した。新設した `conflict_heights` の確認行を除いても、24件は期待した挙動との差で失敗した。残る2件（件数の本当の不一致、暫定の矛盾の置換）は、既存の正しい挙動が変わらないことを確かめる試験である。

中間値に `counts_mismatch_count` と項目別の矛盾度数 `conflicts` を追加し、復元は未知・不足のフィールドを拒否するため、版3の中間値とは互換性がない。DDLは変わらないが `DEVELOPMENT_SCHEMA_VERSION` を3から4に上げた。`fde86b6` のコードで作成した版3のDBを、参照・書込みとも `development_incompatible` で拒否し、ファイルを変更しないことを確認した。既存の開発DBの削除・再初期化は実施していない。

### 設計の解釈: `fee.total` と手数料照合の不一致（2026-12-17、ユーザー判断）

統計設計3.5の「照合が不一致の場合は依存結果にmismatch/partialを反映し、両者を勝手に補正・置換しない」について、`fee.total` を「依存結果」に含めるかは文面から断定できなかった。ユーザーの判断により、含めるものと解釈する。設計文書は変更していない。

**検出**: 初回取得では、ブロック手数料と取引別実支払の合計が一致しなければ `fee_mismatch` とする。不足項目の補完で初めて照合できた場合も同じ。確定済みブロックの再取得では、採用済みの値が一致していても、再取得した内容で照合が成立しなければ不一致とする。ブロック手数料だけでなく、取引サイズや fee multiplier が変わった場合も対象とする。

**対象の指標**: `fee.total`、`fee.transaction_paid_total`、`fee.transaction_mean`。multiplier分布はブロックの原値の度数で照合結果に依存しないため、対象にしない（作業者判断）。multiplier自体が採用値と矛盾した場合は、従来どおり不一致になる。

**窓への伝播**: 15分基礎窓の品質は、時刻境界の品質に、その中間値から求める指標の不一致を加えたものとする。この規則は4種の中間値に共通で適用する。30分統計は、中間値と時刻境界だけの品質（coverageの `boundary`）から指標ごとに判定し、無関係な指標へ波及させない。項目の欠損・未照合は従来どおり、15分窓では母数で、30分統計では品質で示す。

**照合できない場合**: ブロックの原値は有効とし、`fee.total` の品質を下げない（統計設計3.5）。母数に `detail_blocks`、`fee_mismatch_blocks`、`fee_unverified_blocks` を併記する。

**原値の扱い**: 不一致でも、ブロック手数料と取引別実支払のどちらも補正・置換せず、それぞれの原値の総和を返す。

**解除条件**:

| 状態 | 解除される条件 | 解除されない場合 |
| --- | --- | --- |
| 確定済みの値は照合が成立し、再取得で不一致を確認した | 保存済みの値とすべて一致し、照合も成立した再取得 | 項目が欠けて照合できない部分取得、同じ不一致の再取得 |
| 確定済みの値そのものが不一致 | 管理者の承認による訂正（P07-06）だけ | 取得元が照合の成立する値に変わった場合。採用値との矛盾も加えて記録し、値は変えない |
| 暫定の値が不一致 | 照合が成立する再取得、または照合が成立する確定値の採用 | 項目が欠けて照合できない部分取得 |

追加した回帰試験10件（`test_report_quality.py`）は、修正前の `90fa642` のコードで失敗することを確認した。

15分窓の `coverage` に `boundary` を追加し、`completeness` の意味も変わるため、`DEVELOPMENT_SCHEMA_VERSION` を4から5に上げた。DDLは変わらない。`90fa642` のコードで作成した版4のDBを、参照・書込みとも拒否し、ファイルを変更しないことを確認した。既存の開発DBの削除・再初期化は実施していない。

## 設計との差異・作業者判断

設計の変更はない。以下は通常の実装判断として行った。

- 関与アドレス・送金・操作・報酬の明細表はP04-01、正確な集合・鍵別値の子表（aggregate_members/keyed_values）はP04-07、系列状態・予定slot・管理系の表はP07で追加する。本Phaseでは報酬・Statementの検証結果をブロック改訂の根拠JSONに保持する。
- `epochAdjustment` は世代全体の原点情報として扱い、保存済み設定版がすべて同じ値の場合に世代のepochとする。その他の設定は採用済みの適用範囲（`settings_ranges`）で高さごとに解決する。取得時のUTC変換と保存済みepochが異なる結果は `settings_mismatch` で採用しない。epoch不明の取得結果は原時刻・高さ・hashを保存し、窓への帰属を `time_unassigned` の再計算待ちにする。
- ブロック改訂の内容digestに取引明細のdigestを含める。取引明細は取得層の件数・構造検査が完全な高さだけ保存する。
- 集計改訂の同一性（内容digest）は値・品質・coverage・入力digest・度数で判定し、採用時の実行境界（H/F/P、run_id、観測時刻）を含めない根拠JSONに置く。再実行で境界だけが変わっても改訂を増やさない。確定系列では完全な採用値を不完全な候補で置換しない（`KEPT`）。ただし、根拠の矛盾を確認した不一致の候補は採用する。
- 欠損を越えて保存した区間の先頭は接続未確認になる（取得層の判定）。欠損補完で直前高の確定headが採用されたとき、保存済み確定headのhash連結で接続を確認し、確認できた場合だけ完全にする（取得設計4.4「照合可能な境界を記録し未確認の接続部分を明示」）。
- `transaction.encrypted_format_transfer_count` は送金明細（P04-01）が必要なためP04で追加する。`embedded_count_by_parent` と `fee.transaction_paid` は明細参照時の値であり、30分統計の系列にしない。
- 30分統計は基礎窓の再計算待ちが残る間は採用せず、指標期間を再計算待ちに登録する（未修復の値を現行の正常値にしない）。

## 未解決事項

- 確定値の矛盾は記録して不一致と示すところまでとし、管理者の承認による訂正はP07-06で行う。
- 確定済みブロックの手数料照合の不一致も、解除には同じ承認による訂正が必要になる。
- 暫定headの取消（Pの後退・暫定ブロックの消失確認）は `release_provisional` を用意したが、取得層の `compare_provisional` と結ぶ収集制御はP07-01（取得順序・予算・欠損補完の全体制御）で行う。
- 窓数上限（`window_limit`）の既定値と、再計算待ちの処理順序・予算はP07の運用設定で決める。

## Phase 04への引継ぎ

- 明細の追加はブロック改訂（`block_revisions`）を親にし、`adopt_chunk` の同一トランザクション内で採用する。報酬・Statementの検証結果は改訂の `evidence_json` の `statements`/`rewards` にある。
- 新しい中間値は `statistics/payload.py` の型注釈による符号化/復元と、`storage/aggregates.py` の系列・期間・改訂APIを使う。正確な集合・鍵別値の子表はP04-07で `aggregate.sql` に追加する。
- 30分統計の内部参照は `operations.aggregation.read_standard_metric`（値・品質・母数・理由コード・再計算待ち）。
