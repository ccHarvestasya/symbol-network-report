# P0-04 — ブロック・Tx・プロトコル照合

- 状態: Testnet空ブロック・単独Txの初回限定照合成功 / Aggregate追加調査待ち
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

## 3. P0-04-1 Testnet実機結果（2026-11-28）

inspect_block_tx.pyの初版による運用者提供結果。チェーン照合を再実施し、確定上限3930872を確認した。対象11ブロック（各範囲直前の参照ブロックを除く）の候補式・構造検査は全件pass。

| サンプル | ブロック数 | S | A | E | T | O | V | 計算手数料 / meta.totalFee |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| 3930471〜3930480 | 10 | 0 | 0 | 0 | 0 | 0 | 0 | 各0 / 0 |
| 3930224 | 1 | 1 | 0 | 0 | 1 | 1 | 1 | 19964 / 19964 |

空ブロック10件はTx取得件数とmeta.transactionsCount、meta.totalTransactionsCount、meta.totalFeeがすべて0で一致した。単独Txブロックの両件数は1、size×feeMultiplierの総和は19964（最小単位）で保存値と一致した。対象11件のblock.typeは33091が10件、33347が1件（3930480、P0-02でImportance固有フィールドを確認した構造に対応）。Height連続性・直前ブロックHash接続・timestamp順序・network・主要BSON整数型と取得したHash/公開鍵/受益者アドレスの長さを検査した範囲で異常なし。Aggregate親子・cosignatureについて今回の対象に実例がないため未検証。メタデータとの一致は取得元内の整合性確認であり、独立したチェーン検証ではない。

T/Vのメタ件数対応はA/Eを含まないためまだ区別できない。Aggregateを含む手数料、親子関係、符号なし値域、サイズ定義、容量計数の根拠は未確定。Mainnetおよび性能実測も未実施。

## 4. P0-04-2 Aggregate Complete / Bonded・Embeddedの限定追加照合

P0-02で型を確認した確定Height以下の最新側30文書を再取得する（meta.height降順、必要フィールドのみ）。トップレベルtypeCode 16705/16961の候補を各1件選び、所属Heightを重複排除して最大2ブロックを既存索引で取得し、各ブロック直前の参照ブロックと当該Height全Tx候補を用いてP0-04-1と同じ構造・件数・手数料検査を行う。取得上限・実行計画ガード・チェーン再確認を維持する。外部コマンドの実行は固定クエリのみ。

追加出力はAggregateタイプ別件数、cosignature件数、トップレベル/親別Embedded indexの0始まり連続性の観測結果、EmbeddedのないAggregate親の数。indexの基数・完全性や空Aggregateの扱いは対象版ソース照合前なので候補観測とし、candidateChecksPassの必須条件にはまだ追加しない。両AggregateコードおよびEmbeddedの実例を取得できなければcoverage_incompleteとして扱う。このカバレッジは各Aggregate種別に必ず子があったことまで保証しないため、追加確認が必要なら別の限定サンプルを選ぶ。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --rest-port 63000 \
    --mongo-container testnet-db-1 \
    --aggregate-samples
```

調査ツール改訂コミット: 08abfa9aa95fab2282f1fd7ee78452154a5f41de。追加モードの実機実行は未検証。基本設計変更は行わない。
