# P0-04 — ブロック・Tx・プロトコル照合

- 状態: Testnet限定整合性調査手順確定・実機結果待ち
- 基本設計: [basic-design.md](../basic-design.md) 3-2、3-6〜3-9、10-1
- 前段: [P0-03](p0-03-rest-chain-identity.md) Testnetの初回チェーン照合成功

## 1. P0-04-1 限定サンプルの件数・手数料・構造照合

[inspect_block_tx.py](../../tools/phase0/inspect_block_tx.py) を既存Docker操作権限のある運用者が実行する。実機未検証。標準Pythonのみを使用し、実行時にinspect_chain_identity.pyでチェーン・確定上限を再確認する。確定上限が既知のサンプル範囲を下回れば停止する。

- 以前Txが0件だった3930471〜3930480（10 Height）と、その直前ブロック。
- 3930480以下の最新側Tx文書をmeta.height索引で1件取得し、その所属Heightと直前ブロック、当該Heightの全Tx候補を取得する。両Aggregate種別が含まれるとは限らない。
- 固定クエリ・必要フィールドのみのprojection・queryPlannerによる既存索引確認・maxTimeMS・外部プロセス期限を使用。各範囲最大1001 Tx文書を取得し、1000を超えたら検証中止。取得数制限や単一バッチでの欠落を完全な結果とみなさずメタ件数と照合する。実際の取得件数・負荷が未確認のため範囲拡大はしない。
- Height連続性、前ブロックHash、timestamp順序、network、主要BSON整数型、バイナリ長（Hash/公開鍵32、beneficiaryAddress24）、TxのObjectId・Hash・index重複、Embedded親の存在・種別・Hash/Height一致を確認する。符号付き負値は未対応として停止し、自動補正しない。
- typeCode 16705、16961をAggregate候補としてS（単独）、A（Aggregate）、E（Embedded）に分類。T=S+A、O=S+E、V=T+Eを算出。各HeightのTとmeta.transactionsCount、Vとmeta.totalTransactionsCount、トップレベルのsize×feeMultiplierの総和とmeta.totalFeeを照合する。これは候補式の実測照合であり、稼働版のソースコードによる定義確認は後続。
- 実値として出すのはHeight、blockType、集計件数、手数料合計と一致判定のみ。個別主体やハッシュ、ObjectId、本文は出力・保存しない。候補式不一致を正常扱いしない。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --rest-port 63000 \
    --mongo-container testnet-db-1
```

## 2. 後続作業

P0-04-1の結果を記録した後、実版のソース（Catapult 1.0.3.11相当、版対応の確認が必要）とメタデータ定義・実手数料・容量上限計数・BSON符号表現を照合する。単独/Aggregate Complete/Bonded/EmbeddedやImportance Blockの追加サンプル、内部indexの完全性、cosignature要素/省略条件、block.size/tx.sizeの意味、バイナリサブタイプ・符号付き値の復元根拠を確認する。今回の限定試験で全履歴・全指標の整合性を保証しない。Mainnetは独立に検証する。
