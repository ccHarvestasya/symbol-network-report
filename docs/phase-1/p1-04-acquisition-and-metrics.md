# P1-04 — 有限取得・Tx構造検証・指標レジストリ

- 状態: 工程内受入合格（合成試験）、実行許可なし
- 正本: [基本設計](../basic-design.md) 2-3〜2-5、3-6、3-9〜3-11、4-2〜4-5、4-9
- 根拠: [P0-04](../phase-0/p0-04-protocol.md)、[P0-07](../phase-0/p0-07-delta-performance.md)、[P0-08](../phase-0/p0-08-integration-review.md)

## 1. 取得制御

- `acquisition.py`。チャンクは最大2000 Height、Tx文書20000、再BSON化32 MiB、batchSize 500。blocksのtotalTransactionsCountから1回のTx取得に収まる先頭部分を選び、それでも上限に達した場合は範囲を半分にして再取得する。途中まで読んだ結果は使わない。単一ブロックが上限を超える場合は `single_block_read_limit` でblocked（上限の引上げは負荷確認後の設計判断）。
- 実行予算 `RunBudget`（単調時計）を全取得に適用する。MongoDBは操作ごとに残り予算と30秒の小さい方をmaxTimeMS/CSOTへ、HTTPは接続/読取/応答予算へ渡し、残りなしでは検索しない（maxTimeMS=0は無制限になるため渡さない）。予算切れはdeferred。HTTPの応答予算は受信単位で検査する従来の制約が残る。
- 再試行は一時障害だけ、初回含め最大3、待機2秒・倍率2・最大30秒、[base/2, base]のジッター、Retry-After以上。待機が残り予算以上なら直ちに終了する。driver自体の再試行は無効のまま。
- 件数・構造・欠損の不一致は同じチャンクを1回だけ再取得し、解消しなければblocked。欠損を空ブロックとみなさない。確定上限を超えるHeightは検索しない。
- explainは計画の観測であり実検索の保証ではないため、find/explain双方へ期待索引名のhintを固定で付ける。索引がない場合、MongoDBはCOLLSCANへ切り替えずエラーとなる。P1-02 C-2の「強制hintなし」をこの技術判断で置き換えた。索引の作成・変更はしない。hint付きの固定読取と、索引なしhintの拒否（コード2）は、隔離MongoDB 7.0.45で確認済み（[P1-06](p1-06-vertical-and-live.md) 3-4）。実機の索引では未確認。

## 2. チャンク検証

`chunks.py` の純粋関数。Height連続、直前Hash、時刻の厳密増加、ネットワーク、ブロック版1・既知3種別、トップレベル/Embedded indexの0始まり連続、親種別/Hash/Height、T=meta.transactionsCount、V=meta.totalTransactionsCount、合計サイズ×feeMultiplier=meta.totalFee、ヘッダ376/424＋Tx間8バイト境界＝block.sizeを全Heightで要求する。1件でも不一致なら当該チャンクを採用しない。Height1はNemesis Hashと照合する。未知Tx種別は共通構造と件数・手数料・サイズの照合に合格した場合だけ計上する。未知ブロック版/種別はblocked。Tx版は共通構造に影響しないため計上条件にしない。Tx Hash重複はチャンク内を検査し、チャンク間はHeight/index/件数照合に依存する。

## 3. 分類・指標

- `tx_types.py` 分類版1。`client/catapult/v1.0.3.11` の各 `*EntityType.h`、`FacilityCode.h`、`EntityType.h`（種別ビット<<14 | code<<8 | facility）を取得して25種別のコードを照合した。分類未知は `unknown`。
- `metrics.py` カタログ版1、47指標。ID・単位・式・集計特性・依存・定義版・対応区分をコードで登録し、重複、依存先、循環、計算処理の対応を検査する。定義は文字列を実行しない。`definitions_digest` はモデル/状態/分類/カタログの意味を識別し、表示名は含めない。
- Phase 1の範囲は加算・整数モーメント（n/S/Q/min/max）・比率・時間加重。値別度数、分位点、主体別集合、集中度、連続区間はPhase 2〜3で定義版を上げて追加する（既存状態から復元できないため対象範囲を再取得する）。

## 4. 中間統計

`intermediate.py` 状態版1。UTC時間単位で、ブロック・Tx・手数料・分布用整数を保持する。生成間隔は後続ブロックへ全量帰属、時間加重Difficultyは直前値を時間境界で分割し、後続の確定ブロックが得られた区間だけ加算する。JST日/週等はUTC時間区分から正確に構成できる。30分等のオフセットを持つタイムゾーンは対象外。統合は隣接Height順のみ許可し、重複/欠落を拒否する。直列化は10進文字列の正準JSON、読込時に整合性と正準形を再検査する。

## 5. 合成高密度・異常試験

生BSON/JSONの合成チェーンを実アダプター・正規化・ゲートへ通す。高密度による分割、過少申告メタデータ、単一ブロック超過、欠損Height、件数/fee/size/index/親子/リンク/時刻/版の不一致、一時障害の再試行と予算、1回の再取得による回復を確認。集計は生文書からの独立計算（標準ライブラリのFraction/pvariance含む）と完全一致し、1 Height毎・乱数分割・一括で中間状態の直列化が一致した。

## 6. 受入と残課題

`mise run check` 360件合格（2026-11-29、sakia・tsuduri、Python 3.15.2）。**P1-04工程内受入合格**。件数は当時のもので、隔離再試験の修正後は493件。隔離MongoDBでのbuildInfo・hint・実カーソル（1249 Height）は2026-11-29の再試験で確認済みで、追加の隔離再試験は行わない。実機の負荷・高密度ブロック・索引でのhint、Python RSSの実測は未検証。
