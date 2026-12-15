# Phase 02 — 取得・正規化 成果報告

- 状態: 実装・自己レビュー完了、独立レビュー待ち（2026-12-12）
- 作業ブランチ: `feat/phase-02`（mainの `e0c6b87` 起点）
- 正本: [実装計画](README.md)、[取得設計](../detailed-design/01-acquisition.md)、[Phase 01報告](phase-01-report.md)。本書は実行記録であり、凍結した設計・計画は変更しない。

## タスク別の実装結果

| ID | 結果 | 主なファイル |
| --- | --- | --- |
| P02-01 | 固定find（filter・projection・sort・hint・limit・batch_size・maxTimeMS）、索引キーによる名前解決（partial・sparse・hiddenは不適合）、Int64/int32フィルタ、行数・受信容量・要素数の上限（上限+1で検出）、例外を理由コードへ変換、取得予算に応じたmaxTimeMSの上限、directConnection・再試行なし・pool 1の接続 | `acquisition/mongo.py`、`bson_values.py`、`fields.py` |
| P02-02 | 固定GETの7操作（chain/info、node/info、network/properties、blocks/{h}、mosaics/{id}、node/health、node/server）、ストリーム受信と容量上限、identityエンコーディング・JSONのmedia typeだけを許可、重複キー・非有限数の拒否、リダイレクト・環境プロキシを使わない、再試行・backoff・Retry-After（予算内で待機できる場合だけ） | `acquisition/http.py`、`rest.py`、`json_values.py` |
| P02-03 | 固定origin（Mainnet/Testnet）、api・peerの2スコープを順に取得、構造digestによる完全一致の重複除去、フィールド単位の不正値の切り離し、未知ロールビット、片側失敗の部分完全性、世代未確認（`generation_id=None`）・元データ鮮度不明 | `acquisition/nodewatch.py` |
| P02-04 | REST/Mongoのnemesisとseedの照合、未登録・不一致・根拠欠損の区別、設定候補（項目単位の値と理由、適用高は根拠なしで遡及しない）、部分設定、通貨mosaic定義の照合、設定比較、再取得理由（初回・24時間・版変更・明示要求） | `acquisition/identity.py` |
| P02-05 | H/F/Pの固定、確定ラウンドとFの照合、保存済みアンカーとの照合（不一致は停止、F後退・根拠欠損は保留）、暫定範囲（新しい側から最大2000）と超過範囲、確定範囲、縮小チャンク（半減・最小幅・成功時倍増・状態引継ぎ）、期間の時刻境界、暫定差分 | `acquisition/boundary.py` |
| P02-06 | ブロック識別・ブロック本体（任意項目は理由付きNone）、取引の親子・index・件数・手数料の高さ別照合、Transfer・操作系本文、未知種別・未対応版、`meta.addresses` の診断 | `acquisition/blocks.py`、`addresses.py` |
| P02-07 | 3種Statementの正規化とstatementsCountの照合、Receipt Sourceに基づくAlias解決（現在のリンク状態は使わない）、曖昧・欠損・不正の区別、転送・操作レコード、Harvest_Fee/Inflation Receiptと R=F+I の照合 | `acquisition/statements.py` |
| P02-08 | チェーン観測（照合済みの世代だけに帰属、Hのハッシュ・時刻は高さが一致した場合だけ）、ノード観測グループ | `acquisition/observation.py`、`nodewatch.py` |
| P02-09 | run開始時の照合（`start_run`）、チャンク取得（blocks→transactions→statements→識別の再照合）、データ種別ごとのCoverage、Issueの集約、採用可否・縮小対象の判定、run終了時の再照合（`recheck_run_end`） | `acquisition/acquire.py`、`errors.py`、`runtime.py` |

`core/quality.py` には、Issueの操作名・データ種別・フィールドパスの語彙と `IdentityStatus`（verified/unverified/mismatch/unregistered）を追加した。既存の値は変更していない。

## 試験結果

実行環境: Linux、Python 3.14.6、uv 0.13.14。

| コマンド | 結果 |
| --- | --- |
| `uv sync --locked` | 成功 |
| `uv run ruff format --check .` | 成功 |
| `uv run ruff check .` | 成功 |
| `uv run pytest` | 397件成功、失敗0（Phase 01の258件を含む。独立レビュー・PRレビュー指摘の修正後） |
| `git diff --check` | 問題なし |

MongoDBは固定データのテストダブル（`tests/support/fake_chain.py`）、REST・Nodewatchは `httpx.MockTransport` で試験した。実機・本番環境には接続していない。

主な試験観点:

- 結合（`tests/integration/test_acquisition_flow.py`）: 正常系、世代未登録・seed不一致・network混在、Mongo到達不能、確定ハッシュ不一致、アンカー不一致・F後退、F>H、取得中のハッシュ変化、保存済みハッシュとの不一致、暫定ブロック欠損、件数上限による縮小、取引件数不一致の局所化、statementsCount欠損、Alias解決不能、epoch不明、境界外チャンク、不正フィールド、run終了時の再照合
- 単体: BSON・JSON・設定文字列の型（`test_acq_values.py`）、RIPEMD-160の既知ベクトル（標準ライブラリとフォールバック実装）、Mongoの固定find・索引不適合・上限・例外変換・書込みAPIがないこと（`test_acq_mongo.py`）、HTTPの再試行・Retry-After・状態コード・不正応答・容量超過・リダイレクト（`test_acq_http_rest.py`）、Nodewatchの片側失敗・重複・不正行・固定URL（`test_acq_nodewatch.py`）、世代・部分設定・設定比較（`test_acq_identity.py`）、境界・縮小・期間・暫定差分（`test_acq_boundary.py`）、未知種別・未対応版・親子不一致・index重複・曖昧Alias・Receipt不一致（`test_acq_normalization.py`）

## 設計との差異・作業者判断

設計の変更はない。凍結設計で具体値・配置が未定だった箇所は、次のとおり判断した。

1. **永続化しない**: Phase 02は取得・正規化だけを担当し、DDL・保存処理は追加していない。世代登録、設定版、Coverage、カーソル、縮小チャンクの状態は、保存可能な不変の値オブジェクト（`ChainIdentity` の候補、`SettingsCandidate`、`Coverage`、`ChunkProgress`、`ProvisionalDiff`）として返す。採用・保存はP03-01/P03-02/P03-09で行う。
2. **取得上限**: 取引行数20000・32MiB、Statement 20000文書・100000要素・32MiB、HTTP応答16MiB、Nodewatch 20000行は、`AcquisitionLimits` の初期値（取得設計の値）とした。既存の設定キー（chunk_size・タイムアウト・試行回数・暫定/確定上限）だけを `from_settings` で反映し、新しい設定キーは追加していない。
3. **explainは使わない**: 索引の適合性は `list_indexes` のキー・オプションで判定し、hintで強制する。`explain` は実行しない（取得元の負荷を増やさないため）。hintの失敗時にhintを外して再試行しない。
4. **語彙の追加**: Issueの操作名・データ種別・フィールドパスと、世代照合状態 `IdentityStatus` を `core.quality` に追加した（Phase 01報告の引継ぎどおり）。
5. **Nodewatchの重複判定**: キー順を無視した構造digestで判定する。値の型（整数と浮動小数）は区別する。
6. **取引件数の未確認**: 未知種別、帰属できない行、不正な行がある高さでは、件数不一致を「不一致」ではなく「未確認」とする。チャンク内で採用しなかったブロック（ハッシュ不一致など）の高さの行は、他のブロックの照合に影響させない。
7. **R=F+I**: Nemesisブロックは対象外とする。Inflation Receiptがない場合のI=0は、Statementが完全に照合できた場合だけ正常な0とし、それ以外は未確認（None）とする。通貨IDが不明な場合は `settings_unverified` とする。
8. **暫定差分**: 取得元の欠損・重複を根拠に旧暫定を取消さない。`ProvisionalDiff` は変更・欠損・P超過・F以下への移行を分けて返し、取消・置換の確定はP03-09で行う。

## 後続Phaseへの契約

- 取得層の入口は `acquisition.acquire` の `start_run` → `acquire_chunk`（チャンクごと）→ `recheck_run_end`。`AcquisitionResult.adoptable` が偽の結果は保存しない。`shrinkable` の失敗は `boundary.after_failure` で幅を縮める。
- 境界・範囲は `boundary` の `fix_boundary`、`provisional_target`、`finalized_target`、`start_progress`/`next_chunk`/`after_success`/`after_failure`、`read_period`/`evaluate_period`、`compare_provisional` を使う。`ChunkProgress` は世代・data_kind・scope_key・finality単位で保存し、次回はその幅以下で再開する。
- 正規化レコード（`BlockRecord`、`TransactionRecord`、`EmbeddedTransactionRecord`、`TransferRecord`、`OperationRecord`、`ReceiptRecord`、`BlockRewards`）は、欠損・不正値をNoneと `field_issues` で表す。0やfalseで補完しない。
- Alias解決の結果（`ResolutionRecord.status`）は direct/resolved/missing/ambiguous/invalid。missing・ambiguous・invalidの値を推定・代替しない。
- ノード観測（`NodeObservationGroup`）は世代未確認のまま保存し、チェーン世代へ帰属させない。

## 独立レビュー指摘への対応（2026-12-13）

| 指摘 | 対応 | 試験 |
| --- | --- | --- |
| [P2] HTTP応答の総期限を超えて待つ可能性がある。期限の確認が `iter_raw()` のチャンク受信後だけで、期限直前から無通信になると読み取りタイムアウトまで待つ | httpcoreは本文受信の読み取りタイムアウトを受信開始時に1回だけ決めるため、呼出し側では切り詰められない。`acquisition/http_transport.py` に `DeadlineTransport` を追加した。接続・TLS・送信・受信の各ソケット操作の待機時間を、操作のタイムアウトと総期限までの残り時間の小さい方に切り詰め、残り時間がなければ操作を始めずにタイムアウトとする。総期限は `HttpJsonSource` が1試行ごとに `deadline_scope` で設定する。HTTP/1.1・同時接続1・証明書検証必須・再試行なし・環境プロキシ不使用は従来どおり | `tests/unit/test_acq_http_deadline.py`（loopbackの実ソケットで、ヘッダ前・ヘッダ途中・本文途中の無通信と、期限直前まで少しずつ送ってから無通信になる場合を総期限で打ち切ること。最後のケースは修正を外すと失敗することを確認済み） |
| [P2] Receipt Sourceがブロック起点(0,0)以外でも、`receipt_mismatch` を付けるだけで報酬合計に含め、complete・verifiedになり得る | Source不一致の報酬Receiptを使えないものとして扱い（`unusable`）、記録・合計から除外して報酬の総額・配分・R=F+I照合を未確認（None）にする | `test_reward_receipt_outside_block_source_is_unverified`（Inflationを取引起点のStatementへ移し、合計が一致しても未確認になること。修正を外すと失敗することを確認済み） |
| [P2] Statementの不正文書・重複文書がCoverageの `valid_count` に含まれ、`invalid_count` が過少になる | `BlockStatements.valid_document_count` を追加した。Source・Receipt・解決エントリーが正しく、フィールド不正がなく、重複でない文書だけを数える（重複は最初の1件だけ有効）。Coverageの `valid_count` はこの値から作る | `test_invalid_statement_documents_are_not_valid_count`、`test_valid_document_count_excludes_duplicates_and_invalid` |
| [P2] チェーン観測のIssueに、chain_info・最新ブロック・node_healthの取得失敗と、ヘルス応答のフィールド不正が反映されない | `build_chain_observation` が、各取得失敗（`SourceError`）、最新ブロックの高さ不一致、ヘルス応答のフィールド不正、H/Fを固定できなかった理由（`boundary_issue`）を観測のIssueに追加する。値がNoneのときは、その理由が観測に残る | `test_observation_keeps_reasons_for_failed_reads`、`test_observation_keeps_reasons_for_latest_block_and_health_fields`、`test_observation_keeps_boundary_reason` |

## PRレビュー指摘への対応（2026-12-16）

PR #3の自動レビュー（Codex、`aedf982` 対象）の未対応指摘2件に対応した。

| 指摘 | 対応 | 試験 |
| --- | --- | --- |
| [P2] 同じ高さ・未解決値のResolution Statementが重複し解決値が食い違う場合、2件目を捨てて1件目の値で `resolved` になり、文書順に依存した解決値でTransfer・操作レコードを作る | 重複文書の解決エントリーが1件目と一致しない（または一方が読めない）場合、`ResolutionStatement.conflicting` を立て、解決を `ambiguous`（`resolution_ambiguous`）とする。文書順に依存しない。内容が同じ重複は根拠が矛盾しないため解決するが、Statementは従来どおり `duplicate_record` で不完全とする | `test_conflicting_duplicate_resolution_is_ambiguous`（両方の文書順、読めない重複、同一内容の重複） |
| [P2] Receiptの `type` が欠損・不正な場合、対象外種別と同じく読み飛ばし、Inflationが読めなくてもI=0として報酬合計を確定し、Harvest_Fee=FならR=F+Iを照合済みにする | 種別が読めないReceiptは報酬Receiptか判定できないものとして `receipt_mismatch` を付け、報酬の総額・配分・R=F+I照合を未確認（None）にする | `test_unreadable_receipt_type_leaves_rewards_unverified`（欠損・型不正・範囲外。修正を外すと失敗することを確認済み） |

## 未解決事項

- 名前解決（getaddrinfo）は標準ライブラリが期限を受け付けないため、総期限の対象外である。Nodewatchのようにホスト名で接続する場合、名前解決が止まると総期限を超え得る。期限付きにするには別スレッドでの解決などが必要になる。2026-12-13のユーザー判断により、既知の制約として残す（対応しない）。
- 実測の性能・容量、および実機のMongoDB・REST・Nodewatchとの互換性は確認していない（作業指示どおり実施対象外）。
- 上限の初期値を設定キーとして公開するかどうかは、運用設計の範囲としてP07で判断する。

## Phase 03への引継ぎ

- P03-01は `ChunkRecords` の内容を1トランザクションで保存し、取得元との通信は書込みトランザクションの外で行う。DDLはPhase 01報告(6)の手順で追加する。
- P03-02は `Coverage`（要求・受信・検証・欠損・不一致の範囲と件数）と `ChunkProgress` をそのまま保存できる。
- P03-08/P03-09は `Finality`（確定・暫定）と `ProvisionalDiff` を使い、暫定を確定へ昇格させない。
