# STEP 1 — 取得・正規化

- 状態: 策定中（2026-12-02）
- 正本: [基本設計](../basic-design/basic-design.md) 4、4.1、5.2、5.4、7、8.1、8.2、[統計指標設計](../basic-design/metrics-design.md)、[参照契約設計](../basic-design/reference-contract.md)
- 参考: [旧実装](../../archive/2026-12-01/src/symbol_network_report/)

## 1. 設計項目

| 項目 | 内容 | 状態 |
| --- | --- | --- |
| 1-1 | 取得層の構造・正規化モデル | 確定 |
| 1-2 | チェーン世代の識別・取得境界 | 未着手 |
| 1-3 | MongoDBフィールド対応・取得クエリ | 未着手 |
| 1-4 | Alias解決・Receipt・取引固有情報 | 未着手 |
| 1-5 | REST・Nodewatch取得仕様 | 未着手 |
| 1-6 | 型変換・取得品質・異常データ | 未着手 |

## 2. STEP 1-1 取得層の構造と正規化モデル（確定）

2026-12-02ユーザー承認: C案（統計に必要なデータだけを型付きモデルに正規化）。取得元の構造を直接統計処理に持ち込むA案、全取得元を包括する汎用モデルを構築するB案は採用しない。

### 2.1 構造

MongoReader、RestReader、NodewatchReaderが固定の読み取り操作を提供する。取得結果を正規化し、型変換、世代・境界・親子関係の整合性、Alias解決、品質を確認して型付きデータを統計処理・観測事実抽出へ渡す。保存はSQLiteとし、内部モデルをDBテーブル構造へ直接結合しない。

- 取得元固有のBSON・JSON構造や接続オブジェクトを統計処理へ持ち込まない。
- 取得元の操作を固定の読み取りに限定し、任意クエリ、書込、索引追加、自動フォールバックを行わない。
- 元データを全面複製しない。全取引種別の完全なオブジェクトモデルは作らず、共通情報と指標に必要な固有フィールドのみ正規化する。
- メッセージ本文・暗号文は永続化しない。
- 未知の取引種別でも共通情報が有効なら件数集計を継続する。一部の異常は依存する指標に限定して反映する。ただしチェーン世代・確定済みハッシュ不一致等の停止条件は基本設計7.2に従う。
- 取得不能・欠損と正常な0件を区別する。

### 2.2 正規化モデル（名称は仮称）

| モデル | 内容 |
| --- | --- |
| ChainIdentity | ネットワーク・チェーン世代の識別 |
| ChainSettings | epochAdjustment・通貨設定等 |
| ChainObservation | 最新高・確定高・ハッシュ・観測時刻 |
| BlockRecord | ブロック明細 |
| TransactionRecord | トップレベル取引 |
| EmbeddedTransactionRecord | Aggregate内部取引 |
| TransferRecord | 解決済み送金先・モザイク・数量。未解決は明示 |
| ReceiptRecord | 報酬等の集計に必要なReceipt |
| ResolutionRecord | 取引時点のAlias解決根拠 |
| OperationRecord | モザイク・Namespace等の操作情報 |
| NodeSnapshot | Nodewatchの観測結果 |
| AcquisitionResult | 取得範囲・品質・失敗理由・根拠 |

名称・フィールド詳細・取得クエリ・失敗時の具体的な契約は後続項目で決定する。

### 2.3 基本型

| データ | Python内部型 |
| --- | --- |
| ブロック高 | int |
| 金額・Difficulty・モザイクID | int（符号なし整数として解釈） |
| ブロック時刻 | UTCミリ秒のint |
| ハッシュ | bytes（32バイト） |
| 公開鍵 | bytes（32バイト） |
| 解決済みアドレス | bytes（24バイト） |
| 取引種別 | int |
| 欠損値 | Noneと品質情報 |
| 真偽値 | bool |

取得元の符号付きBSON表現やREST数値文字列の具体的な変換規則、範囲制約は後続項目で定める。SQLite格納・JSON表現はSTEP 3・4で決める。

### 2.4 旧実装の参考範囲

models.py、mongo_reads.py、mongo_normalization.py、rest_normalization.py、nodewatch_normalization.py、chain_identity.pyを参考とする。ブロック・取引の共通情報、チェーン識別、REST・Nodewatchの取得と型変換は流用候補。Alias解決・Receipt・取引固有フィールドの詳細は未確定。旧実装の試験・実機検証は再開しない。
