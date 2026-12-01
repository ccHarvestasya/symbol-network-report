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
