# P0-05 — 期間境界・ファイナライズ・設定履歴

- 状態: 両ネットワーク主要期間境界・特殊境界調査完了（設定履歴等は残る）
- 基本設計: [basic-design.md](../basic-design.md) 3-3、3-5、3-8、3-9、4-8、10-1
- 前段: [P0-04](p0-04-protocol.md) Testnet主要限定実機検証成功

## 1. P0-05-1 週次境界の解決

2026-11-15（日）00:00 JSTから2026-11-22（日）00:00 JST未満を直近の完了暦週のサンプルとする（2026-11-28時点）。対象範囲の全ブロックやTxは取得しない。

[inspect_period_boundary.py](../../tools/phase0/inspect_period_boundary.py) は標準Pythonと既存Docker権限による読み取り専用調査用ツール。実行開始時にチェーン識別を再検証して確定Heightを固定する。ネットワーク設定のepochAdjustmentを取得し、JSTの半開区間をUTCおよびSymbol timestamp（ms）に整数変換する。現行epoch値を使う試験であり、過去の設定適用根拠まで確定するものではない。

既存timestamp索引を用い、開始・終了の各境界を挟む直前（timestamp < 境界）と直後（timestamp >= 境界）の計4文書を、queryPlanner確認・limit 1・timeout付きで取得する。各境界のHeight隣接、時刻の厳密な増加、previousBlockHash、確定上限以内、RESTとのHeight/network/timestamp/hash/previousBlockHash一致を検査する。終了直後のブロックが未確定ならdeferred、境界不足ならcoverage_incompleteとし、欠損を0件と扱わない。空期間は同じ連続した前後ブロックに挟まれる場合を検証する。週範囲の期待ブロック数はlastHeight-firstHeight+1（空は0）。期待件数であり、週全体のHeight連続性・Tx完全性はこの試験だけでは保証しない。

finalizedBlocksはepoch/pointの複合索引で最古・最新の観測記録を各1件取得する。最新観測記録は最初の固定確定Heightから進んでいる可能性がある。履歴の端点だけでは中間記録の完全性や実際のファイナライズ時刻は証明できない。

```bash
git pull --ff-only
timeout 300s python3 tools/phase0/inspect_period_boundary.py \
    --rest-port 63000 --mongo-container testnet-db-1 \
    --week-start 2026-11-15
```

実機未検証。生のハッシュ・個別主体・接続情報は出力しない。データ取得の自動拡大や本番DBへの書込、設定変更はしない。

## 2. 後続検証

- 境界一致（同時刻）、空区間、未確定、同期遅延、開始以前、世代境界、時刻単調性のソース根拠と合成テスト。
- finalizedBlocks保持範囲と欠落/重複の意味、観測時刻との区別。
- epochAdjustment、maxTransactionsPerBlock、blockGenerationTargetTime、importanceGrouping等の適用履歴およびforkHeightsの対象版の意味。設定値の観測と過去Heightへの適用は分離し、根拠不足なら依存する指標はunavailable。
- Mainnetの独立検証およびReportユーザーの直接接続、P0-07の取得負荷実測。

## 3. P0-05-1 Testnet実機結果（2026-11-28）

運用者提供結果。result=pass、boundaryRestMatch=true、boundaryAdjacencyMatch=true。週次の半開区間は2026-11-15 00:00 JST〜2026-11-22 00:00 JST未満、UTCでは2026-11-14 15:00〜2026-11-21 15:00。観測したepochAdjustmentは1667250467秒、Symbol Timestamp範囲は[127417933000,128022733000) ms。

| 境界 | Height | Symbol Timestamp ms | UTC |
|---|---:|---:|---|
| 開始直前 | 3891374 | 127417914408 | 2026-11-14 14:59:41.408 |
| 開始以上の最初 | 3891375 | 127417939333 | 2026-11-14 15:00:06.333 |
| 終了未満の最後 | 3911510 | 128022697372 | 2026-11-21 14:59:24.372 |
| 終了以上の最初 | 3911511 | 128022735241 | 2026-11-21 15:00:02.241 |

解決Height両端含む3891375〜3911510、期待件数20136。固定確定上限3930920以下に全境界が存在し、隣接Height・Hashリンク・時刻順序・REST照合に成功。週全体の完全性を確認したものではない。

finalizedBlocksのepoch/point複合索引端点は最古Height=1, epoch=1, point=1、最新Height=3930920, epoch=5461, point=27。最新端点は今回のREST確定上限と一致。中間記録が全て存在することや実際の確定時刻は未確認。

## 4. Catapult対応版候補のソース確認

ref `client/catapult/v1.0.3.11` の以下を取得・確認した。P0-04の稼働版タグ照合と組み合わせて根拠とする（ビルドコミットの一致までは未確認）。

- [ChainUtils.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/chain/ChainUtils.cpp): IsChainLinkはHeightの1増加とprevious hash一致に加え、親Timestampが子Timestamp未満であることを要求。
- [BlockchainCheckConsumer.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/consumers/BlockchainCheckConsumer.cpp): チェーン検査でIsChainLinkを使用。
- [NetworkTime.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/utils/NetworkTime.cpp): Unix時刻とネットワーク時刻の変換はepochAdjustmentのms値の減算/加算。epochより前・加算オーバーフローの検査あり。
- [MongoFinalizationStorage.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/MongoFinalizationStorage.cpp): 確定通知をepoch/pointの組でreplace_one/upsertする。記録の粒度は通知単位であり、全pointが保存されているとは仮定しない。同じroundは置換され得る。記録は確定時刻ではない。
- [BlockchainConfiguration.h](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/model/BlockchainConfiguration.h) / [BlockchainConfiguration.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/model/BlockchainConfiguration.cpp): epochAdjustment、生成目標、Grouping、maxTransactionsPerBlock等はネットワーク設定からロードする。forkHeightsには単一Heightと例外Height集合が混在する。P0-03で空文字だったskipSecretLockUniquenessChecks、skipSecretLockExpirations、forceSecretLockExpirationsは集合型に対応する。0の個別適用条件や実際の設定変更履歴をこの宣言だけで判断しない。

境界検索の前提である厳密単調性とms変換のソース根拠が得られた。実データでは引き続きチャンク全域でHeight/Hash/Timestampを確認する。finalizedBlocksはepoch/point単位の観測済み履歴として扱い、欠けたroundを欠損とは断定しない。確定通知時刻・ファイナライズ遅延はブロック生成時刻から推定せず、Reportの観測UTC時刻を別管理する。

設定適用履歴は現時点のREST設定および公開ソースの一般仕様からは確定できない。過去の設定ファイル・適用記録などの独立根拠を得た範囲だけverifiedとする。根拠不足の場合は容量率・理論生成数等の設定依存指標のみ理由付きunavailableとし、必須の設定非依存指標に波及させない。epochAdjustmentの履歴も同一世代に対する確認を残す。

## 5. P0-05-2 特殊境界の追加検証

コミット `75021e04be5bb015e33e49c4a3642a9d041ef792` で日時指定（ミリ秒精度・タイムゾーン必須）と、実確定上限を超えない模擬上限のオプションを追加。以下の3ケースは実機未検証。既存4境界の読み取り制約を維持する。

```bash
git pull --ff-only

# A: 開始時刻に一致するブロック1件
timeout 300s python3 tools/phase0/inspect_period_boundary.py \
  --rest-port 63000 --mongo-container testnet-db-1 \
  --start 2026-11-15T00:00:06.333+09:00 \
  --end 2026-11-15T00:00:06.334+09:00

# B: 終了時刻と一致するブロックは対象外（正常な空期間）
timeout 300s python3 tools/phase0/inspect_period_boundary.py \
  --rest-port 63000 --mongo-container testnet-db-1 \
  --start 2026-11-15T00:00:00+09:00 \
  --end 2026-11-15T00:00:06.333+09:00

# C: 最終対象Heightまで確定したが直後は未確定という条件の模擬
timeout 300s python3 tools/phase0/inspect_period_boundary.py \
  --rest-port 63000 --mongo-container testnet-db-1 \
  --week-start 2026-11-15 --simulate-finalized-cap 3911510
```

期待結果: AはHeight3891375の1件でpass、BはresolvedHeightRange=null・expectedBlockCount=0でpass、Cはsimulated=true・result=deferred（終了コード1）。Cは取得時点の実確定状態を変えるものではなく、判定ロジックの模擬。実機の同期遅延・本当の未確定/欠損、ジェネシス前や世代境界などは別途合成試験および対応条件で確認する。設定変更・DB書込・全件走査は行わない。

## 6. P0-05-2 特殊境界のTestnet実機結果（2026-11-28）

3ケースとも期待結果に一致。A/Bは実確定上限3930920でboundaryRestMatch・boundaryAdjacencyMatchともtrue。Cは実際の確定状態を変えない模擬試験。

| ケース | 実測結果 | 判定 |
|---|---|---|
| A: [127417939333,127417939334) ms | Height 3891375〜3891375、期待件数1、result=pass | 合格 |
| B: [127417933000,127417939333) ms | 前後Height 3891374/3891375の間、resolvedHeightRange=null、期待件数0、result=pass | 合格 |
| C: 週次・模擬上限3911510 | 実確定上限3930920、simulated=true、result=deferred、reason=boundary not finalized | 合格（模擬） |

実機の正常データで半開区間の開始含有・終了除外、連続した確定前後ブロックによる空期間証明が成立した。終了境界直後のHeight3911511が模擬上限を超える場合は延期できた。実機の同期遅延や欠損が発生した場合の試験ではない。未来・チェーン開始以前・世代変更・設定変更・DSTなどの詳細条件は本体の合成試験および実機対応条件に残す。

Testnetの主要期間境界調査は完了。設定履歴は独立根拠のない過去範囲に現行値を適用しない。特にepochAdjustmentの世代内適用根拠が確定しない期間は日時変換そのものを保留し、Height指定の設定非依存指標と区別する。設定依存指標の利用可能範囲はP0-08および後続の設定履歴確認で記録する。finalizedBlocksの中間記録の網羅性と確定時刻は未確認。Mainnetの独立検証、直接接続、負荷、実装試験は残る。独立調査であるP0-06へ進む。基本設計は変更しない。

## 7. Mainnet P0-05開始（2026-11-28）

P0-04の両ネットワーク主要調査完了を受け、Mainnetで独立した期間境界検証を行う。コミット `107f728dc283eb78b3d640c5114d224929e852aa` で inspect_period_boundary.py に明示 --network mainnet を追加。確認済みの直接loopbackポート組のみ許容。チェーン同一性の再検証、REST設定のネットワーク名、MongoDB/RESTブロックの数値networkを選択ネットワークと照合する。Testnet既存呼出しのdefaultは維持。週次/任意日時/模擬確定上限の既存条件と固定索引クエリ、各1文書の上限、タイムアウト、Hash/Height/時刻の一致を維持。Mainnetモードは実機未検証。

Testnetと同じ2026-11-15〜22の完了暦週（JST半開区間）を選び、Mainnet固有の現行epochAdjustment=1615853185秒で日時変換を試験する。現在の設定を過去に適用可能と認定するものではない。週全体の文書取得はせず、4境界とfinalizedBlocks最古/最新各1件のみ確認する。境界合格後に、実測最初のブロックのtimestampを使う開始含有/終了除外の特殊境界と、終了直後のHeightを確定上限外とする模擬延期を検討する。設定適用履歴、履歴中間の網羅性、実確定時刻は未確認。

```bash
git pull --ff-only
timeout 300s python3 tools/phase0/inspect_period_boundary.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 \
    --week-start 2026-11-15
```

基本設計変更なし。

## 8. Mainnet P0-05-1 週次境界実機結果（2026-11-28）

運用者提供結果。明示Mainnetモード、直接loopback接続。result=pass、boundaryRestMatch=true、boundaryAdjacencyMatch=true、simulated=false。現行epochAdjustment=1615853185秒による限定日時変換試験。期間は2026-11-15 00:00 JST〜2026-11-22 00:00 JST未満、UTCでは2026-11-14 15:00〜2026-11-21 15:00未満。Symbol timestamp範囲[178815215000,179420015000) ms。

| 境界 | Height | Symbol timestamp (ms) | UTC |
|---|---:|---:|---|
| beforeStart | 5952137 | 178815189615 | 2026-11-14 14:59:34.615 |
| first | 5952138 | 178815223031 | 2026-11-14 15:00:08.031 |
| last | 5972234 | 179420008762 | 2026-11-21 14:59:53.762 |
| afterEnd | 5972235 | 179420017088 | 2026-11-21 15:00:02.088 |

解決範囲5952138〜5972234、期待件数20097。確定上限5991964、終了直後も確定済み。Testnet同週の期待件数20136と比較可能な境界を取得したが、週全体の連続性・Tx完全性・週次統計は未検証。30秒の目標値を当該週の適用設定と認定しない。

finalizedBlocksの最古観測記録はHeight1/epoch1/point1、最新はHeight5991964/epoch4163/point6。履歴中間の網羅性と実確定時刻は未確認。現行epoch値の過去への適用根拠も独立に確認していない。

## 9. Mainnet P0-05-2 特殊境界検証条件

8節の実測境界から3ケースを選定。既存ツールをそのまま使用し、各境界1文書・既存索引・有限タイムアウトを維持。順次実行する。実機未検証。

```bash
# A: 開始時刻に一致するブロック1件
timeout 300s python3 tools/phase0/inspect_period_boundary.py \
  --network mainnet --rest-port 53000 --mongo-port 27017 \
  --start 2026-11-15T00:00:08.031+09:00 \
  --end 2026-11-15T00:00:08.032+09:00

# B: 終了時刻と一致するブロックは対象外
timeout 300s python3 tools/phase0/inspect_period_boundary.py \
  --network mainnet --rest-port 53000 --mongo-port 27017 \
  --start 2026-11-15T00:00:00+09:00 \
  --end 2026-11-15T00:00:08.031+09:00

# C: 終了直後のブロックが未確定という条件を模擬
timeout 300s python3 tools/phase0/inspect_period_boundary.py \
  --network mainnet --rest-port 53000 --mongo-port 27017 \
  --week-start 2026-11-15 --simulate-finalized-cap 5972234
```

期待結果: Aは[178815223031,178815223032) msでHeight5952138の1件、pass。Bは[178815215000,178815223031) ms、連続した前後Height5952137/5952138で空期間、resolvedHeightRange=null、expectedBlockCount=0、pass。Cは終了直後5972235が模擬確定上限を超えるためsimulated=true、result=deferred、reason=boundary not finalized、終了コード1。実際の確定状態を変更しない。Cは実障害・同期遅延の試験ではない。A/B/C確認後、P0-05主要調査完了判定とMainnet P0-07へ進む。基本設計・調査コード変更なし。

## 10. Mainnet P0-05-2 特殊境界実機結果・完了判定（2026-11-28）

運用者提供結果。3ケースとも期待結果に一致した。実確定上限5991964。A/Bはsimulated=false、boundaryRestMatch=true、boundaryAdjacencyMatch=true。

| ケース | 実測結果 | 判定 |
|---|---|---|
| A: [178815223031,178815223032) ms | Height5952138〜5952138、期待件数1、result=pass | 合格 |
| B: [178815215000,178815223031) ms | 前後Height5952137/5952138、resolvedHeightRange=null、期待件数0、result=pass | 合格 |
| C: 週次・模擬確定上限5972234 | actualFinalizedHeight=5991964、simulated=true、result=deferred、reason=boundary not finalized | 合格（模擬） |

Aの終了直後は5952139、timestamp178815249051 ms。Bは連続した確定ブロックに挟まれる空期間を確認。Cは実確定状態を変更せず終了直後5972235が模擬上限を超える場合の延期を確認した。実際の同期遅延・未確定・欠損を発生させた試験ではない。

Mainnet/TestnetのP0-05主要限定実機調査を完了とする。現行epoch値による日時変換、半開区間、空期間、確定境界、履歴端点の共通処理を維持する。過去設定の適用根拠、epochAdjustmentの世代内履歴、履歴中間の網羅性、実確定時刻、世代境界・チェーン開始以前・未来・DST・異常系は未検証として残す。設定依存指標の扱いは既定方針とP0-08で整理する。P0-06は両ネットワーク主要調査済みのため、Mainnet P0-07へ移行する。基本設計・調査コード変更なし。
