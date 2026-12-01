# STEP 1 — 取得・正規化

- 状態: 策定中（2026-12-02）
- 正本: [基本設計](../basic-design/basic-design.md) 4、4.1、5.2、5.4、7、8.1、8.2、[統計指標設計](../basic-design/metrics-design.md)、[参照契約設計](../basic-design/reference-contract.md)
- 参考: [旧実装](../../archive/2026-12-01/src/symbol_network_report/)

## 1. 設計項目

| 項目 | 内容 | 状態 |
| --- | --- | --- |
| 1-1 | 取得層の構造・正規化モデル | 確定 |
| 1-2 | チェーン世代の識別・取得境界 | 確定 |
| 1-3 | MongoDBフィールド対応・取得クエリ | 確定 |
| 1-4 | Alias解決・Receipt・取引固有情報 | 確定 |
| 1-5 | REST・Nodewatch取得仕様 | 確定 |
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

## 3. STEP 1-2 チェーン世代の識別・取得境界（確定）

2026-12-02: 基本設計4.1、5.2、5.4、7、7.1、7.2、8.1を具体化する通常の設計判断。方式・保証・停止条件は変更しない。旧chain_identity.pyの照合手順を参考とし、旧工程は再開しない。

### 3.1 世代識別と設定

世代ID（generation_id）は SHA-256(network_identifierの1バイト || nemesis_block_hashの32バイト) の32バイトとする。旧実装のseedを含むchain_idとは別契約であり、旧IDを新IDとして流用しない。Mainnet=0x68、Testnet=0x98。seedは32バイトで別管理し、整合性確認に用いる。接続先、時刻、設定版をIDに含めない。世代の登録・切替は管理者が行い、接続先の変更だけで新世代を作らない。

ChainIdentityは network_identifier、nemesis_block_hash、generation_hash_seed、generation_id を持つ。ChainSettingsは generation_id、設定版、適用開始高（根拠がある場合）、取得時刻、epoch_adjustment_seconds、currency_mosaic_id、currency_divisibility と根拠を持つ。数値の具体的な入力形式は1-5/1-6で決める。原時刻はSymbol epochからのミリ秒、正規化UTC時刻は epoch_adjustment_seconds × 1000 + timestamp_ms。時間帯の変換は統計・参照側で行う。整数演算とする。設定履歴を世代別に保持し、現在の設定を根拠なく過去に適用しない。適用設定が不明な範囲の依存指標は未確認・算出不能とする。epoch・通貨等の登録済み設定に説明できない差異がある場合は依存処理を保留して理由を記録し、無断で既存設定を上書きしない。

### 3.2 収集開始時の照合

ネットワーク単位に以下を行う。

1. 有効な登録世代・接続設定を読み、REST /node/info と /network/properties からネットワーク識別子とseedを確認する。REST /blocks/1 とMongoDB blocksの高1からnetworkとmeta.hashを照合し、登録済み世代と比較する。利用可能な独立seedの根拠があればそれとも比較する。
2. REST /chain/info の1応答から最新高H、確定高F、Epoch/Point、確定ハッシュを固定し、観測時刻を記録する。1 <= F <= Hを要求する。高・ハッシュ等の型は1-6に従う。REST /blocks/H でHのハッシュ・時刻を取得する（取得不能時は欠損として記録し、確定範囲の独立処理を妨げない）。観測時刻はchain/info取得完了時とし、後続の照合時刻とは区別する。
3. 固定したFについてREST /blocks/F、MongoDB blocksのF、MongoDB finalizedBlocksの固定Epoch/Pointの記録を照合する。network・高・ハッシュ、確定記録のEpoch/Pointが一致すること。根拠欠損は取得保留であり不一致と区別する。F=1ならnemesisと一致すること。
4. 保存済みの最新確認済み確定アンカー（高、ハッシュ）を同じ高のREST/MongoDBと照合する。前回確認済みFを下回る場合はその回のオンチェーン収集を保留し、既存データを未確定に戻さない。保存済み確定ハッシュの不一致が確認された場合は基本設計7.2の停止に従う。
5. 照合結果・取得境界を実行単位で記録し、その回のオンチェーン取得を開始する。実行中のH/Fの上昇によって境界を拡張しない。

RESTのHがMongoDBへ反映されていないことだけでは別世代・確定不一致と判断しない。確認できない範囲は未取得または取得失敗とする。取得元の同一性を確認できない場合はオンチェーン処理を保留する。矛盾が検出された場合は当該ネットワークの当該実行を止める。世代不一致と保存済み確定ハッシュ不一致は基本設計7.2の停止・復帰規則に従う。

### 3.3 境界の固定

P = max(0, H - 5) とする。高の範囲は両端を含む。

| 系統 | 対象 |
| --- | --- |
| 確定 | 1..Fの未処理・欠損・補完・再取得対象 |
| 暫定部分 | F+1..P（P <= Fなら空） |
| 先端除外 | 未確定かつPより大きい高 |
| 最新観測 | H、F、各ブロックの時刻等（取得できたもの） |

H-5は基本設計5.4の暫定統計の制限であり、既にファイナライズ済みのブロックは確定系として扱う。確定系・暫定系の高を重複させない。暫定統計として確定部分を含む集計を生成する場合もPを上限とし、全体を暫定とする。確定のみの結果と区別する。FがP以上なら新規の暫定部分は存在しない。

初回補完の目安は実行時のJST当日開始から120暦日前以降。前方差分の起点と過去補完の範囲を区別し、ジェネシスからの一括取得は行わない。期間→高さの検索は固定索引による時刻境界検索を使用し、対象時間と固定した高さ境界の両方で制限する。同一時刻のブロックを取りこぼさず、生成間隔に必要な直前高のブロックを別途取得する。検索・境界の具体的なクエリは1-3で定める。

### 3.4 取得チャンクの整合性

基本設計7.1の取得単位・予算に従う。ブロック取得で対象高の存在・一意性、network、ハッシュ、previousBlockHashによる連続性を確認し、取得前のブロックのハッシュを境界根拠にする。取引・Receipt・解決Statement等を取得した後、コミット前に同じ高のハッシュを固定の軽量projectionで再取得し、変化・欠損を確認する。前後のハッシュ照合は観測上の整合性確認であって、元DBの全内容の暗号学的検証・完全なスナップショット保証ではない。取引件数・親子関係・Receipt等の品質検証は別途行う。

- 保存済み確定ブロックのハッシュ相違が確認された場合は停止。未保存の確定チャンクに矛盾がある場合は採用せず、当該実行のオンチェーン処理を中断して次回再確認する。
- 暫定チャンク内の変化・欠損は採用せず、予算内の再取得または次回へ繰り越す。同一実行中もH/Fの上限は固定する。暫定部分が収集中に確定されても次回の確定系処理で確定する。
- 欠損区間を超えたデータを保存する場合は個別区間の連続性と照合可能な境界を記録し、未確認の接続部分を明示する。連続処理済みカーソルを欠損越しに進めない。欠損・未確認を期間の完全性に反映する。
- 実行終了時に登録済み世代・固定Fのハッシュを再確認し、失敗は実行状態に反映する。既に原子的に保存した整合チャンクは一律削除せず、矛盾が検出された場合は停止状態から既存結果を参照できるようにする。全期間を再読込しない。

### 3.5 暫定差分・再取得

暫定対象は新しい側から最大2,000ブロック（基本設計7.1）。保存済み暫定と取得元の高別ハッシュを照合し、相違・未取得・過去に不完全だった高だけ必要明細を再取得する。ハッシュが同じでも品質不良や未取得フィールドは再取得対象となる。

同一高で異なる有効なハッシュが確認された場合は旧暫定値・事実を取消/置換し、旧版と新しい根拠を保持する。低いHや一時的な欠損だけでは取消を確定しない。以前の暫定高が今回のPを超えた場合は今回の統計対象外とし、旧観測の履歴を保持して再確認待ちとする。F以下へ移った暫定高は確定系で独立して取得・品質確認し、旧暫定との対応と差を記録する。単なる暫定値の昇格は行わない。予算超過範囲は部分・未取得として明示する。

### 3.6 取得層の引継ぎ契約

ChainObservation/AcquisitionResultには少なくとも run_id、network_identifier、generation_id（未確認時はnullまたは候補と区別）、設定版、観測・照合時刻、H/F/P、H/Fのハッシュ（欠損はnull）、Epoch/Point、H/Fのブロック時刻、取得要求高範囲、実取得高範囲、連続性・照合結果、依存データ別品質、理由コードを持たせる。観測されたH/Fと確認済みアンカー、取得済み高と集計済み高を別管理する。確認できない値は補完しない。正式なフィールド名・状態コード・保存キーは1-6・STEP 3・4で決定する。

世代不一致・確定済みハッシュ不一致では当該ネットワークの確定・暫定集計を停止する。元の識別・ハッシュに再一致し、必要な照合が揃った場合のみ自動復帰する。異なる世代や保存済み確定記録の変更は管理者承認が必要。チェーン状態・Nodewatchは世代未確認の観測として独立継続し、既存確定値は無断で変更しない。

### 3.7 残る確認事項

具体的なMongoDB索引・フィールドの型、RESTの設定・divisibility取得方法、時間境界クエリ、状態コード、原子的保存単位は後続項目で具体化する。現時点では旧実装と凍結文書で本項目を設計可能であり、実機確認・実装・試験は行わない。

## 4. STEP 1-3 MongoDBフィールド対応・取得クエリ（確定）

2026-12-02: 基本設計4.1、7.1、8.2と統計指標設計M01〜M12を具体化する通常の設計判断。参照資料は旧実装mongo_reads.py、mongo_normalization.py、profile_data/mongodb.json、旧P0-02/04/05の記録。旧P0-02ではMainnet/Testnet双方の主要3コレクションの索引と主要BSON型を確認済み。旧P0-04では件数・手数料・親子対応と対象版ソースの照合を実施済み。既存記録は全履歴・全バージョンの保証ではない。新たな実機検証は行わない。

### 4.1 取得対象と責務

DBはcatapultを対象とする。blocks、transactions、finalizedBlocksは本節で取得契約を具体化する。transactionStatements、addressResolutionStatements、mosaicResolutionStatementsはM04/M06/M07等に必要な取得対象とするが、具体的なフィールド・索引・Receipt Source・解決規則は1-4で定める。現行accounts/mosaics/namespacesの状態、unconfirmedTransactions、partialTransactions、その他のコレクションは定型収集対象外。現在のリンクや残高を過去の取引の根拠にしない。

MongoReaderは固定の読み取りメソッドのみを提供し、MongoClient/Database/Collectionを外部に渡さない。無認証は同一ホストのloopbackへ固定し、認証時は読取専用アカウントを使用する。接続先自動発見・自動切替を行わない。設定値は管理者の設定からのみ受け付ける。固定find、必要な索引メタデータ・接続確認の読み取りだけを許可し、全件走査・書込・索引追加・任意コマンド・任意集約を行わない。

### 4.2 blocksのフィールド対応

BSON longは64bit符号付き、intは32bit符号付き、binはgeneric binary subtype 0を指す。U64/U32は対象フィールドに限って符号なしビット復元し、Python intとする。高さ・時刻は索引の符号付き範囲を超えないこと。詳細な型検証は1-6で定める。

| MongoDBフィールド | BSON | 正規化名・型 | 依存 |
| --- | --- | --- | --- |
| block.height | long | height: int (1..2^63-1) | 共通 |
| block.timestamp | long | timestamp_ms: int (Symbol原時刻、0..2^63-1)、timestamp_utc_ms: int | M01〜M10 |
| meta.hash | bin32 | block_hash: bytes | 共通 |
| block.previousBlockHash | bin32 | previous_block_hash: bytes | 連続性 |
| block.network | int | network_identifier: int | 世代照合 |
| block.type | int | block_type: int | M01 |
| block.version | int | version: int | 構造の解釈 |
| block.size | int | size: int (正の値) | M01 |
| block.difficulty | long | difficulty: U64 | M02 |
| block.signerPublicKey | bin32 | signer_public_key: bytes | M04 |
| block.beneficiaryAddress | bin24 | beneficiary_address: bytes | M04 |
| block.feeMultiplier | int | fee_multiplier: U32 | M09 |
| meta.totalFee | long | total_fee: U64 | M09/M04 |
| meta.transactionsCount | int | top_level_count: int (非負) | M01/M03 |
| meta.totalTransactionsCount | int | total_transaction_count: int (非負) | M03 |

1-1のブロック時刻はUTCミリ秒を正規化後の時刻とし、取得根拠としてSymbol原時刻も保持可能とする。型の名前は内部契約候補であり、保存列名はSTEP 3で決める。BlockRecordに必要な共通フィールドのprojectionは上表。_idは不要。Normal=0x8143、Importance=0x8243、Nemesis=0x8043。高1とNemesisを対応させ、Nemesisは通常・Importanceとは別分類として扱う。未知種別は高・ハッシュ等が有効なら一般のブロック件数には残し、種別依存指標の品質に反映する。

旧Importance固有のharvestingEligibleAccountsCount、votingEligibleAccountsCount、totalVotingBalance、previousImportanceBlockHashは現在のM01〜M12の必須指標に直接必要でないため初期projection・保存の必須項目としない。meta.generationHashも取得必須としない。generationHashSeedとは別のフィールドである。

### 4.3 transactionsの共通フィールド

| MongoDBフィールド | BSON | 正規化名・型 | 適用 |
| --- | --- | --- | --- |
| _id | ObjectId | 一時親子結合キー | 全行（永続IDには使わない） |
| meta.height | long | height: int | 全行 |
| meta.index | int | index: int (非負) | 全行 |
| transaction.type | int | transaction_type: int (0..65535) | 全行 |
| transaction.version | int | version: int | 全行 |
| transaction.network | int | network_identifier: int | 全行 |
| transaction.signerPublicKey | bin32 | signer_public_key: bytes | 全行 |
| meta.hash | bin32 | transaction_hash: bytes | トップレベル |
| transaction.size | int | size: int (正の値) | トップレベル |
| transaction.maxFee | long | max_fee: U64 | トップレベル、実支払と区別 |
| meta.addresses | array of bin24（既存関与アドレスの意味に従う） | involved_addresses: set[bytes] | トップレベル、M07/M08 |
| meta.aggregateId | ObjectId | 一時親結合キー | Embedded |
| meta.aggregateHash | bin32 | aggregate_hash: bytes | Embedded |

トップレベルはmeta.aggregateIdが存在しない行、Embeddedは存在し有効なObjectIdを持つ行。null/不正値をトップレベルとみなさない。Aggregate Complete=0x4141、Bonded=0x4241。親子関係の確認は同一チャンク内で行い、ObjectId・親の種別・高・ハッシュの一致を要求する。トップレベルのmeta.indexと親ごとのEmbedded meta.indexは対象版の0始まり連続性を確認する。トップレベルのキーは(generation_id, block_hash, transaction_hash)、Embeddedは親キーと内部index。ブロック高のみを永続キーとしない。Cosignatureは独立Txではない。連署者はM08の署名鍵集合に含めないため、cosignaturesの内容は初期必須projectionに含めず、Aggregateのsizeは連署を含む保存済みサイズを使用する。

meta.addressesは既存日次集計における関与アドレスの意味を維持する。バイナリ幅・配列型・個々のアドレスの解釈は対応版の資料で1-6までに確認する。不正・欠損の配列は空集合とみなさず、M07/M08に反映する。親の関与アドレスをEmbeddedの実際の送金先に転用しない。必要なTransfer・操作の追加projectionは1-4で定め、原則同一の高さ範囲のfindに統合する。メッセージは形式判定のための一時入力に限り、本文・暗号文は永続化しない。

### 4.4 finalizedBlocks

block.height (long→正のint)、block.finalizationEpoch (int→U32)、block.finalizationPoint (int→U32)、block.hash (bin32→bytes) のみ。RESTの固定Epoch/Pointと一致する1行を取得し、固定F・ハッシュと照合する。Heightは非一意のため、高だけで確定記録を1件と仮定しない。観測時刻はReport側のREST観測時刻を使用し、確定が生じた時刻と同一視しない。

### 4.5 固定読み取りクエリ

L/Uは1-2の固定境界内のチャンク開始・終了高（両端含む）。BSON longで条件を組み立てる。Sは世代別epochで変換済みのSymbol原時刻。各findは必要フィールドだけの固定projection、既存索引へのhint、maxTimeMSを持つ。下表の索引名は旧P0-02記録に基づく。実行時に対応するキー・非partial・非sparse・非hidden等を確認し、必要時のみ固定queryPlannerで計画を確認する。索引不在・不適合は当該操作を利用不能とし、hintを外して再試行しない。実行計画の定期試験フェーズは設けない。

| 操作 | filter | sort | hint | limit |
| --- | --- | --- | --- | --- |
| ブロック識別・ハッシュ再照合 | block.height = h または L..U | height昇順（範囲） | block.height_-1 | 2またはU-L+2 |
| ブロック明細 | block.height in [L,U] | block.height:1 | block.height_-1 | U-L+2 |
| 取引明細 | meta.height in [L,U] | meta.height:1 | meta.height_-1 | 上限+1 |
| 時刻境界の直後 | block.timestamp >= S | block.timestamp:1 | block.timestamp_-1 | 1 |
| 時刻境界の直前 | block.timestamp < S | block.timestamp:-1 | block.timestamp_-1 | 1 |
| 確定ラウンド | block.finalizationEpoch=E AND block.finalizationPoint=Pnt | なし | block.finalizationEpoch_-1_block.finalizationPoint_-1 | 2 |

range条件は $gte/$lte を使う。hash再照合のprojectionはblock.height、block.network、meta.hashに限定する。期間境界のprojectionはblock.height、block.timestamp、block.network、meta.hash、block.previousBlockHash。確定ラウンドのU32は対応するBSON int32ビット表現に変換し、等値検索を用いる。DB側でmeta.indexを含む複合ソートを要求しない。ブロック内の並び・親子結合はPython側で処理する。

期間[start,end)を確定完全と判定するためには、各時刻境界の前後の隣接高・ハッシュ・時刻を確認する。終端以降の最初のブロックまでF以下で確認できること（終端と同時刻のブロックを含む）。Fの時刻より後の期間を完全扱いしない。開始が世代開始以前なら高1を境界として世代開始前を対象外と明示する。完全な空期間は連続した前後ブロックに挟まれ、その範囲が確認できた場合のみ0件とする。境界候補が固定H/F/Pを超えるときは集計対象に含めず、必要な確定・暫定範囲の境界が不足している場合は完全としない。時刻順序に矛盾があれば時刻境界に依存する集計を未確認とする。旧記録のtimestamp索引は一意であるが、同一時刻の取りこぼしを避ける条件は維持する。

### 4.6 取得上限とエラー

基本設計7.1の500ブロック、並列1、間隔100ms、サーバー側検索10秒、開始5分・強制終了10分、最大3試行、ネットワーク別上限を維持する。旧実装を参考に、取引取得の1チャンク初期上限を20,000行・受信BSON合計32MiB、カーソルbatchSizeを500行とする（通常の詳細設計判断。設定可能）。行上限+1または容量超過を検出したら未完了結果として破棄し、欠損/未処理を記録する。タイムアウト・行数/容量上限時はチャンクの高さ幅を半減して基本設計の最小50ブロックまで縮小する（もともと50未満の端数範囲はその幅を維持）。一回の予算・試行を超えて続けない。最小幅でも完了しなければその範囲を繰り越し、管理状態に明示する。上限変更は保証の弱体化を伴わない範囲の管理設定とする。カーソル完了前の取得分を完全データとして扱わない。Statementの追加上限は1-4で定める。接続・認証・索引・構造・件数不一致・時間/件数/容量超過は区別して記録する。認証失敗・索引不適合等、再試行で解決しない理由を無条件に再試行しない。

### 4.7 チャンク内の照合・指標依存

高さごとにT=トップレベル数、E=Embedded数、V=T+Eとし、対応版でT=meta.transactionsCount、V=meta.totalTransactionsCountを確認する。未知プラグイン等でメタデータの意味が保証できない場合は該当照合を未確認とし、共通構造の有効な件数は品質付きで保持可能とする。実支払手数料は各トップレベルsize×block.feeMultiplierの和をmeta.totalFeeと照合する。maxFeeを実支払としない。ブロック内全取引の取得が不完全なときは件数・手数料の照合を完全としない。符号なし整数の合計・積はPython intで計算する。

| 指標 | 主入力・依存 |
| --- | --- |
| M01/M02 | blocks、生成間隔には直前高、空判定には有効なトップレベル件数 |
| M03 | transactions＋blocks件数、暗号化形式には1-4のTransfer固有項目 |
| M04 | blocks署名鍵・受益者、Receiptは1-4 |
| M05 | REST固定境界＋blocks・finalizedBlocks照合 |
| M06/M07 | transactions、関与アドレス、Transfer固有項目・Alias解決は1-4 |
| M08 | トップレベル関与アドレス、トップレベル/Embedded署名鍵 |
| M09 | blocks.total_fee、fee_multiplier、トップレベルsize |
| M10 | transactions種別・操作固有項目（1-4） |
| M11 | Nodewatch/REST（1-5）、MongoDB独自ノード集計なし |
| M12 | 上記指標の保存済み結果・中間データ |

取得不良は高・フィールド・データ種別ごとに識別し、依存しない有効な指標を一律に失敗にしない。個別指標の完全性判定はSTEP 2で定める。既存の確定済みハッシュ・世代の不一致は1-2の停止規則を優先する。

### 4.8 残る事項

1-4でReceipt/解決Statementのフィールド・索引、Transfer・操作固有フィールド、Alias解決の出典、追加取得上限を定める。1-6でBSON型の厳密な変換、meta.addressesの具体的な解釈、未知・欠損の状態コードを定める。旧資料にない部分は既存の対応版ソースから判断し、それでも機能設計に必要な情報が不足する場合のみ限定確認する。旧試験の再開・実装は行わない。

## 5. STEP 1-4 Alias解決・Receipt・取引固有情報（確定）

2026-12-02: 統計指標設計M03/M04/M06/M07/M08/M10に必要な範囲を通常の詳細設計判断として確定する。取得元の現行状態に依存せず、ブロックに帰属する取引・Statementを根拠とする。旧Importance固有フィールドを定期収集しない方針は、Finalization停滞時にAI側が直接調査する責務分離についてのユーザー了承を維持する。

### 5.1 根拠資料と適用範囲

[Symbol Receipt仕様](https://docs.symbol.dev/concepts/receipt.html)、[ReceiptからのAlias解決](https://docs.symboltest.net/ja/devbook/namespaces/resolve-namespace-from-receipt/) および既存の対象版 client/catapult/v1.0.3.11 の次のソースを確認した。

- [Statement mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/TransactionStatementMapper.cpp)、[Resolution mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/ResolutionStatementMapper.cpp)、[Block mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/BlockMapper.cpp)
- [MongoDB索引定義](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/scripts/mongo/mongoDbPrepare.js)、[Receipt mapper factory](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/MongoReceiptPluginFactory.cpp)、[HarvestFeeObserver](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/plugins/coresystem/src/observers/HarvestFeeObserver.cpp)
- [Transfer mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/plugins/transfer/src/TransferMapper.cpp)、[Transaction mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/TransactionMapper.cpp)、同版mosaic/namespace各mapper、[ResolutionStatement](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/model/ResolutionStatement.cpp)

旧資料でStatementコレクションの存在は確認済みだが、下記追加索引・フィールドの実機での存在・全履歴の対応は今回未検証。対応版ソースから固定クエリを設計できるため事前実機検証は行わない。実行時に索引・型・件数を照合し、差異は品質に反映する。未知版を既知版と推定して解釈しない。

### 5.2 Statementの一括取得

4.2のblocks projectionにmeta.statementsCount（BSON int、非負、OptionalStatementの存在に依存）を追加する。4.5の固定読取に以下を追加する。各findはstatement.heightのBSON long範囲 $gte L / $lte U、sort statement.height:1、固定projection、maxTimeMS=10秒とする。_idは不要。下記のキー順を持つ既存索引をhintし、索引名はメタデータから対応キーを選択する（名前だけで互換としない）。すべての高さに対して3種類を取得し、件数の独立した根拠を確保する。対象外のReceiptの内容や未使用Aliasの値は永続化しない。取引ごとの追加問い合わせは行わない。

| コレクション | 既存索引キー（対応版の定義） | projection |
| --- | --- | --- |
| transactionStatements | statement.height:1, statement.source.primaryId:1, statement.source.secondaryId:1 | statement.height、statement.source、statement.receipts.version/type/mosaicId/amount/targetAddress |
| addressResolutionStatements | statement.height:1, statement.unresolved:1 | statement.height、statement.unresolved、statement.resolutionEntries.source/resolved |
| mosaicResolutionStatements | statement.height:1, statement.unresolved:1 | 同上 |

statement.source.primaryId/secondaryIdはBSON int→U32。statement.receiptsとresolutionEntriesは配列であり、行数は配列要素数ではなくStatement文書数。Address系unresolved/resolvedはbin24、Mosaic系はBSON long→U64。Transaction Statementの一意キーは高＋source、Resolution Statementは高＋種類＋unresolved。受領データはそのチャンクのblock_hashと対応付ける。3種の文書総数を高ごとにmeta.statementsCountと照合し、重複・範囲外・不正source・配列構造を検査する。カウントは元DB内の整合性確認であり暗号学的検証ではない。対象版でblock mapperが出力しない場合や件数不一致時は完全性未確認・欠損等を明示し、空の検索結果を無条件に0とみなさない。全3種の正常終了と有効なcountが一致した場合に、存在しないStatement/Receiptを不存在と判定できる。既知の正の値は部分的な根拠として扱い得るが、総額・完全な件数・0件等には品質条件を適用する。ブロックハッシュ前後照合は3.4に従う。

取得上限（設定可能な初期値）は3種類合計20,000文書、Receipt/Resolution entry合計100,000要素、BSON合計32MiB（取引側とは別の予算）、カーソルbatchSize 500。超過時は4.6の縮小・繰越規則を使用し、3種類の完全性を偽らない。共通データや直接解決可能な値等は独立に保持可能。実行時間の共通予算は拡張しない。

### 5.3 Transferの取得と正規化（M03/M06/M07）

Transfer type=0x4154。対応版の通常・Embeddedとも以下の共通bodyフィールドを4.3の固定projectionに追加する。

| フィールド | BSON | 意味 |
| --- | --- | --- |
| transaction.recipientAddress | bin24 | UnresolvedAddress |
| transaction.mosaics[].id | long | UnresolvedMosaicId (U64) |
| transaction.mosaics[].amount | long | Amount (U64) |
| transaction.message | bin | 一時的な形式判定入力（永続化禁止） |

mosaicsは配列で空が正常。要素のid/amountの欠損や不正を空配列と同一視しない。messageは対応版TransferMapperで0バイトなら省略されるため、既知版のTransferでは欠如を空メッセージとして扱う。存在する場合はgeneric binaryを要求する。先頭0x01かつ長さ29バイト以上の場合のみencrypted_format=true。false/trueと不明(null)を区別する。本文・暗号文・生データ・メッセージ内容のハッシュ等は保存・出力・ログに残さない。形式判定後に破棄する。暗号化の真正性・復号可否を意味しない。

TransferRecordは世代、ブロック高・ハッシュ、親取引ハッシュ・親index・内部index（通常はnull）、取引種別版、署名公開鍵、送金元アドレス、未解決宛先、解決済み宛先またはnull、各mosaicの未解決ID・解決済みIDまたはnull・amount・解決根拠、encrypted_format、フィールド品質を持つ。署名鍵から送金元アドレスをSymbolのアドレス生成規則で導出する（SHA3-256→RIPEMD-160、ネットワークバイト、SHA3-256の先頭3バイトのチェックサム）。Aggregateの送金元に親署名鍵を使わない。既知ネットワークの有効な鍵・アドレスを対象とする。

### 5.4 Aliasの解決

直接指定の実アドレスはネットワークバイト・24バイト長・チェックサムを検証し、直接指定のMosaicIdはU64の最上位ビットが0の値として解釈する。Address aliasはネットワークバイトOR 1、続く8バイトのlittle-endian NamespaceId（最上位ビット1）、残り15バイトのゼロによる表現を対応版として扱う。Mosaic aliasは最上位ビット1。未解決値を実アドレス・実MosaicIdとして扱わない。

Receipt SourceのprimaryId/secondaryIdは辞書順で比較する。取引のmeta.indexは0始まりであり、Receipt Sourceは通常 (top_index+1,0)、Embedded (parent_index+1,embedded_index+1)。ブロック起因の(0,0)とは区別する。

1. 同一世代・同一block_hash・同一高さ・同一種類・同一unresolvedのResolution Statementを特定。
2. resolutionEntriesのsourceが対象取引source以下の候補から最大sourceを選ぶ。後続のsourceを選ばない。sourceの順序・構造・解決値の型を検証する。
3. 選んだresolvedが有効な実アドレスまたは実MosaicIdであることを確認。選択根拠としてunresolved、resolved、対象source、採用source、ブロック高・ハッシュを保持する。
4. Statementなし、先行候補なし、同じsourceに異なる解決値がある等の曖昧なケース、型不正は未解決とし、現在のNamespaceリンク、他ブロックの解決、固定のsymbol.xym IDで代用しない。

同じブロックでもAliasの付替えがあり得るため、高さだけで決定しない。解決値を無条件に次のブロックへキャッシュしない。sourceの同値で同一resolvedを繰り返す異常は診断し、異なるresolvedなら選択不能。正式な理由コードは1-6で決める。

M06のXYM送金は世代・適用設定におけるcurrency_mosaic_idに一致する正のamountだけをTransferごとに合計し、1件として数える。複数モザイクが解決後に同一ネイティブIDになる場合も取引単位で合算する。宛先が未解決でも通貨・額が確認できれば総送金額には反映可能。M07の入金先/出金元・自己送金の判定は各方向に必要な根拠を要求する。モザイク未解決でXYMか不明な値を非XYM/0にしない。判定不能が残る場合は依存指標に部分性を伝える。手数料・Receipt・Aggregate親を送金量に加えない。

meta.addressesは対象版TransactionMapperでUnresolvedAddressSetを出力していることを確認した。4.3のinvolved_addressesは生の24バイト識別子集合を保持する既存互換指標であり、解決済み実アドレス集合への置換を行わない。M07の関連トップレベル取引件数と実入出金は別の意味。M08も関与識別子数を実人数と解釈しない。

### 5.5 ハーベスト・インフレReceipt（M04）

対象版のReceipt version=1。type=0x2143 (Harvest_Fee)、0x5143 (Inflation) を解釈する。version/typeはBSON int、mosaicId/amountはlong→U64、Harvest_FeeのtargetAddressはbin24。sourceと配列内位置を記録し、通常はブロック起因(0,0)を期待する。ReceiptRecordの識別は世代＋block_hash＋source＋receipt_index（配列の0始まり）とする。受取先・金額が同じ別Receiptを重複と見なさない。その他のtypeは対象外として数・構造の検査に必要な情報だけ扱い、ロック返却、レンタル料等を報酬に加えない。

HarvestFeeObserverでは、手数料と当該高のインフレ発行額を合算した後、ハーベスター、受益者、ネットワークへ配分し、実際の入金先へのHarvest_Fee Receiptを生成する。そのためHarvest_Feeを純粋な取引手数料として扱わない。転送先のアカウント処理もあるため、ReceiptのtargetAddressから受取主体の役割を決めつけない。

- 手数料 F = block.meta.totalFee（最小単位）。
- 新規発行額 I = ネイティブ通貨のInflation Receipt合計。3種Statementの取得完了・件数照合・対応版の生成規則を確認でき、Inflation ReceiptがなければI=0。Receipt無効・count欠損・未知版・不完全時はnull。
- 報酬総額 R = ネイティブ通貨のHarvest_Fee Receiptの合計。宛先ごとの合計を配分として保持。
- 通常・Importanceの対応版で有効なStatementを取得し、R=F+I を照合する。欠損・不一致・非ネイティブReceipt・未知の関連版は依存指標に反映。Nemesisは特殊処理としてこの式の必須照合対象外とし、通常の発行量変更イベントの比較基準にはしない。
- Receiptの配分を手数料分/インフレ分へ按分して事実としない。F、I、実受取総額を別に保持する。受取主体の役割が別根拠で確認できないときは宛先別総額のみ。
- インフレ額が確認できた連続高を比較し、変更高・前後値・差を記録。欠損をまたいだ場合は変更範囲のみを示し、高を確定しない。

根拠保存は必要なReceiptの正規化情報・照合状態とし、全ReceiptやMerkle treeの全面複製はしない。完全性判定はSTEP 2で具体化する。

### 5.6 モザイク・Namespace操作（M10）

通常/Embeddedの共通フィールドに以下の取引種別固有projectionを加える。ID・duration・deltaはlong→U64、nonceはint→U32、その他列挙・flags・divisibilityはint（対象版の範囲）、addressはbin24、nameはbin（既知版のプロトコル制約に従う）。共通projection上は他種別に同名フィールドがあっても、対象種別版の場合のみ解釈する。

| 種別 | type | transaction以下のフィールド |
| --- | --- | --- |
| Mosaic Definition | 0x414D | id, nonce, flags, divisibility, duration |
| Mosaic Supply Change | 0x424D | mosaicId, action, delta |
| Namespace Registration | 0x414E | registrationType, id, name, duration（root）/parentId（child） |
| Address Alias | 0x424E | namespaceId, aliasAction, address |
| Mosaic Alias | 0x434E | namespaceId, aliasAction, mosaicId |

Supply Changeのaction=0減少/1増加。mosaicIdがAliasなら5.4で解決し、deltaは符号なし原値と方向を分ける。Namespace registrationType=0 root/1 child、aliasAction=0 unlink/1 link。Rootの新規登録・更新は同じ取引種別であり、過去の存在・有効期間等の根拠なしに区別しない。初期収集期間内の最初の観測を新規と断定しない。既知の取引から新規/更新を判断できる根拠がある場合のみ区別し、その他はroot登録操作（新規/更新不明）とする。初期範囲では全Namespace状態の再構築はしない。Child登録は種別に従って記録し、現行リンクを参照しない。名前はプロトコルに従って検証し、任意命令ではなくデータとして扱う。

OperationRecordは取引識別子・高・ブロックハッシュ・type/version・操作分類・対象ID・必要な固有値・解決根拠・品質を持つ。異なる名前や現在状態の推測を加えず、構造化観測事実を生成できる情報だけ残す。未知種別/版は共通件数の対象になり得るが固有意味の解釈は保留する。

### 5.7 後続への引継ぎ

1-5でenableVerifiableReceipts、世代別通貨設定等の取得元と適用根拠を具体化する。1-6で型・未知版・欠損の品質コードを定める。STEP 2では正のTransfer件数・自己送金・報酬総額・変更イベント等の依存関係と集計品質、STEP 3では根拠の保持形式を決める。旧実装の試験・実機検証・新規実装は行わない。

## 6. STEP 1-5 REST・Nodewatch取得仕様（確定）

2026-12-02: 基本設計4、5.2、5.5、7.1、7.2およびM05/M11を具体化する通常の詳細設計判断。旧http_reads.py、rest_normalization.py、nodewatch_normalization.py、profile_data/symbol-rest.json、profile_data/nodewatch.json、旧P0-03/06の記録を参照。追加の実機検証は行わない。旧Nodewatchプロファイルのruntime_enabled=false等の旧工程状態は現行設計の採否を拘束しない。

### 6.1 HTTP共通取得契約

RESTはネットワーク別の管理者設定の固定origin、Nodewatchは6.5の固定originを利用する。GETのみ、固定パスと固定パラメータを使用し、URL・任意クエリを参照CLIから受け付けない。接続先の自動切替・リダイレクト・環境変数によるプロキシ経由・Nodewatchが返したendpointへのアクセスを行わない。TLS使用時は証明書検証を必須とする。httpx.Client相当の接続再利用、同時接続1を採用する。

基本設計7.1に従い接続5秒・読取15秒、初回含め最大3試行、実行全体の開始停止・強制終了予算を維持する。追加の通常設計値として1応答の受信上限16MiB、応答全体の期限30秒（残り実行予算との小さい方）、Nodewatch各一覧の行上限20,000行を設定可能な初期値とする。受信はストリームで上限を検査し、超過時は正常な部分一覧として採用しない。Accept: application/json、Accept-Encoding: identityを使用する。想定外の圧縮、HTTP 200以外、JSONの不正な型・構造、重複キー、非有限数を区別して拒否する。raw responseをログ・永続データに残さない。取得開始/完了UTC時刻、HTTPステータス、必要な取得メタデータ、理由コードのみ保持する。経過時間・予算はmonotonic clockで判定する。

408/425/429/500/502/503/504、接続・一時的な読取失敗は予算内の再試行対象。Retry-After（秒またはHTTP-date）が有効なら待機の下限とし、実行予算に収まらなければ次回へ繰越す。認証失敗、非対応エンドポイント、恒常的な構造不正は無条件に再試行しない。404は対象欠損と操作の非対応を文脈で区別する。ネットワーク単位の失敗とNodewatch各scopeの失敗を隔離し、全データの一括失敗にしない。診断は接続先・資格情報・生応答を露出しない。状態コード・再試行の間隔詳細は1-6/STEP 5で定める。

### 6.2 Symbol RESTの固定操作

旧記録の対応REST 2.5.2/Catapult 1.0.3.11を初期フィールド契約の根拠とする。バージョンの観測と解釈可能性を記録し、未知版であることだけを理由に独立した既知共通項目を一律破棄しない。ただし意味が保証できない固有項目は未確認とする。REST版の確認不能は独立した診断値とし、世代・ハッシュの照合を省略しない。

| 固定GET | 正規化フィールド | 取得タイミング |
| --- | --- | --- |
| /chain/info | height、latestFinalizedBlock.height/hash/finalizationEpoch/finalizationPoint | 各収集開始（H/F固定）、必要な終了時再確認 |
| /node/info | networkIdentifier、networkGenerationHashSeed、version | 各収集開始・終了時の世代照合 |
| /network/properties | 6.3の項目 | 各収集開始の世代・設定照合、必要な終了時再確認 |
| /blocks/{height} | block.height/network/timestamp/previousBlockHash、meta.hash | 3.2/3.4で要求する高1・H・F・保存済みアンカー等 |
| /mosaics/{mosaicId} | mosaic.id/divisibility/startHeight（適用根拠）、必要時duration | 世代登録・通貨設定変化・根拠不足時 |
| /node/health | status.apiNode/db | 各収集開始、診断用 |
| /node/server | serverInfo.restVersion | 各収集開始、診断用 |

高は正の1..2^63-1の整数または厳密な10進整数文字列、timestampは0..2^63-1のSymbol epoch ms、epoch/point/versionはU32のJSON整数、networkIdentifierはU8、ハッシュ/seedは64桁16進→bytes32。REST versionは文字列、Catapult versionはU32の4バイトを上位から十進のドット区切りに変換する。healthはup/downをboolへ変換し未知値はnullとする。block要求高と返却高・networkの一致を確認する。H/Fの時刻は同一高のハッシュと組にし、観測時刻を付す。RESTのHのブロックはchain/info取得と同時点の原子的スナップショットとはみなさない。Fの時刻は3.2の照合結果と結び付ける。RESTのchain/infoやhealthが正常でもMongoDBの整合性を保証しない。取得した値からネットワーク全体の最新高やノード稼働を断定しない。

/network/fees/transaction、ノードピア一覧、個々のアカウント・全モザイク一覧等は初期定型取得に含めない。手数料はMongoDBから算出し、原因調査等は利用側に委ねる。

### 6.3 世代別設定

[ネットワークプロパティ](https://docs.symbol.dev/guides/network/configuring-network-properties.html)、[Mosaic情報](https://docs.symboltest.net/en/devbook/mosaics/get-mosaic-info/) と旧REST設定の取得記録を根拠とする。

| フィールド | 正規化値 |
| --- | --- |
| network.identifier | mainnet/testnetを登録ネットワークと照合 |
| network.generationHashSeed | 32バイト、node/infoと登録seedに照合 |
| network.epochAdjustment | 秒単位の非負整数 |
| chain.currencyMosaicId | U64の非ゼロ実MosaicId |
| chain.enableVerifiableReceipts | bool、文字列true/falseを厳密解釈（明示的なJSON boolも許可） |
| chain.blockGenerationTargetTime | 秒単位の正整数、補助的な設定値 |

設定文字列は対応版の秒接尾辞s、十進/16進と正しいアポストロフィ桁区切りを項目ごとに解釈する。空欄、float、未知単位・表現を0に補正しない。ネットワーク識別情報の欠損・矛盾は3.2の世代照合失敗として処理する。その他の設定項目が不明な場合は依存処理だけに品質を反映する。epochAdjustmentは同じnemesis/seedで確認した世代の起点情報として扱う。変更・不一致を通常の設定更新として無断採用しない。

divisibilityは /mosaics/{mosaicId} のmosaic.idが設定currencyMosaicIdに一致すること、mosaic.divisibilityが対応プロトコル範囲内（0..6）、mosaic.startHeightが有効な場合はその根拠を確認する。IDは16桁の大文字16進をパスに使用し、ユーザー入力URLは使用しない。取得できない場合は過去に確認済みの同じ世代・同じ通貨の定義または管理者が登録した適用根拠を利用できる。未確認の6桁固定値で代用しない。現在のMosaic定義は当該定義の開始高・有効期間の根拠がある範囲のみ適用し、別世代・別の定義期間には流用しない。根拠が不足しても原子単位の整数値は保持し、表示換算を未確認にする。currencyMosaicId自体が未確認ならXYM識別依存指標も未確認とする。

世代登録時に設定値・出典・確認時刻・適用開始高/終了高（未確認ならnull）を記録する。同一設定内容・適用根拠であれば版を増やさない。通貨・Receipt設定等の過去への適用は世代の設定資料・管理者登録の根拠による。取得時点の値だけで過去の適用境界を推測しない。enableVerifiableReceiptsは検証設定の根拠であり、trueだけでStatementの存在・完全性を保証しない。5.2のcount照合・5.5の生成規則と合わせて判定する。設定履歴の保存形式はSTEP 3で決める。

### 6.4 チェーン状態の観測（M05）

各実行でchain/infoの応答完了時刻を観測基準とし、H/F/epoch/point/hash、対応するH/Fの時刻、各照合結果を別フィールドとして保持する。H-F、H時刻-F時刻、観測UTC時刻-F時刻の計算入力を区別する。観測から観測へのFの差と停滞の観測時間を得られるようにする。欠測を補間せず、停滞の正確な開始/終了時刻を断定しない。集計方法はSTEP 2で決める。

保存済み確定ハッシュ不一致・世代不一致による停止中も、取得できるchain/info等を観測として保持する。登録世代との対応が確認できない観測を当該世代の確認済み確定アンカーや統計に昇格しない。M05のオンチェーン確定軸は対象外（snapshot）とし、観測中のFが示す確定性とスナップショットの品質を区別する。

### 6.5 Nodewatchの固定操作（M11）

根拠は旧P0-06の公式OpenAPI 3.0.3 / info.version 1.0.0の取得記録（SHA-256 1d4f07516b49ed13ae951358b82a0c56515420fc6b4f051c1d105936c1dbbfb4）と旧実装。[公開OpenAPI](https://nodewatch.symbol.tools/static/openapi/openapi.yaml) は参考。実稼働APIへの新たなアクセスはしない。

| ネットワーク | origin |
| --- | --- |
| Mainnet | https://nodewatch.symbol.tools |
| Testnet | https://nodewatch.symbol.tools/testnet |

各originから GET /api/symbol/nodes/api と GET /api/symbol/nodes/peer を順次呼び出す。共通queryは only_ssl=false、limit=0、order省略。limit=0は提供元契約の全件要求であり、ネットワーク全体の網羅性を保証しない。ページングは初期対応しない。/api/symbol/height と /api/symbol/nodes/count の提供元集計値は定型収集対象外。個別ノードへのアクセス・DNSによる重複判定・現在値による過去観測補完を行わない。

Nodewatch収集周期は独立の設定で初期30分とする。各scopeの取得開始/完了時刻を保存し、同一収集グループIDで関連付ける。二つのHTTP応答を同一瞬間の原子的観測とみなさない。片方が失敗した場合、成功したscopeの観測だけ保存し、結合結果は部分または利用不能とする。前回成功したscopeを今回の観測へ混ぜない。空の正常応答は当該scopeの観測行数0であり、全ノード数0ではない。

### 6.6 Nodewatchフィールド

| 取得フィールド | 正規化値・用途 |
| --- | --- |
| mainPublicKey | bytes32またはnull、診断用の鍵集合 |
| nodePublicKey | bytes32またはnull、診断用の鍵集合 |
| endpoint | HTTP(S) URI文字列またはnull、観測レコードの区別に利用。接続先に使用しない |
| version | 版文字列またはnull |
| roles | U32 bitmaskまたはnull。Peer=1/API=2/Voting=4 |
| height | 正の整数またはnull |
| finalizedHeight | 正の整数かつheight以下（両方が有効な場合）、またはnull |
| restVersion | 版文字列またはnull |
| isHealthy/isSslEnabled | boolまたはnull |
| finalizedEpoch/finalizedPoint/finalizedHash | 初期定型指標では必須取得・正規化しない |
| name/balance/geoLocation等 | 初期指標の保持対象外 |

不正値・欠損値は理由付きnullとし、0やfalseで代用しない。未知rolesビットを保持し、既知ビットの機能分類と未知ビットを区別する。各指標の対象行数・有効数・異常数を保持し、あるフィールドが不正な行の他の有効なフィールドまで破棄しない。文字列は上限付きで受け付け、データとして扱う。endpointの資格情報を含む形式・空欄は不正または欠損とする。実機旧記録で観測された空endpointや鍵の共有は、それ自体をノードの異常とみなさない。

### 6.7 観測レコードと重複排除

取得した各scopeの生のJSONオブジェクトについて、一時的に全フィールドの構造・型・値を比較する（オブジェクトキー順は無視、配列順は維持）。同一収集グループ・同一ネットワーク内で完全一致するレコードのみ重複として集計から除く。canonical digestを照合候補に利用可能だが、正規化後のnull等への縮退・公開鍵一致だけを同一性判定に使わない。異なるscopeでも完全同一なら結合件数で1件とし、両scopeの由来・件数は保存する。異なる観測時点のレコードを重複排除しない。非オブジェクト等の不正行は異常件数として保持し、正常レコードに混ぜない。正規化後の同じ値に縮退する異なる生レコードも別行として管理する。生JSONの永続化は不要で、必要な正規化フィールド・レコード識別子・scope・重複件数・品質のみ保持する。

mainPublicKey/nodePublicKeyの一意数、キー欠損数は観測レコード数とは別の診断値。役割は組合せ別とビット別を区別し、ビット別合計は母数を超え得る。Votingロールを投票参加実績と同一視しない。API-onlyのscope名とrolesのAPIビットは異なる概念。物理ノード数・全ネットワークのノード数は提供しない。収集グループの結合値は2取得時点の範囲の観測であることを明示する。

### 6.8 鮮度・世代対応

Nodewatchは取得元が表明するネットワーク別に保存する。旧OpenAPI/実応答には世代識別情報や個別観測時刻がないため、チェーン世代との対応は原則未確認、source_observed_at=null、source_freshness=unknownとする。現在有効な世代を暗黙に付与しない。将来、明示された根拠が得られた場合だけ世代・観測時刻を確認できる設計とする。

収集側の鮮度と元データ鮮度を別管理する。各scopeの最終取得成功時刻から45分超（基本設計初期値）で収集遅延。両scope結合の鮮度は必要なscopeの成功時刻/欠損を用い、片側の成功だけで全体を新鮮としない。HTTP Date/Last-Modified/Ageがある場合は取得メタデータとして記録できるが個別ノードの最終観測時刻とはみなさない。元データの鮮度・網羅性を確認できない限り全体品質は完全としない。取得成功、観測対象の完全性、鮮度、確定軸（snapshot）を分離し、取得不能時に古い値を最新値として返さない。

### 6.9 引継ぎ

1-6でREST/Nodewatchの厳密な型変換、品質理由コード、未知構造の扱いを統一する。STEP 2でM05/M11の算出と母集団、STEP 3で設定履歴・スナップショット・scope別保持、STEP 5で独立実行と予算配分を設計する。新規追加REST /mosaics/{mosaicId}・chain.enableVerifiableReceiptsは公開仕様に基づく設計であり、現行実機の応答は今回未検証。Nodewatchの内部識別・網羅性・元データ鮮度は未確認として扱えるため追加の実機検証を前提としない。基本設計変更・実装・試験は行わない。
