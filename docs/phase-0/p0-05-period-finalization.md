# P0-05 — 期間境界・ファイナライズ・設定履歴

- 状態: Testnet日時境界の限定調査手順追加・実機結果待ち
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
