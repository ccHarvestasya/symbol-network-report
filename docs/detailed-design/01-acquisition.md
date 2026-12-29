# STEP 1 — 取得・正規化

- 状態: 改訂中（2026-12-29着手。前版は2026-12-02に確定・凍結）
- 正本: [基本設計](../basic-design/basic-design.md) 4〜4.4、5.2〜5.4、7〜7.4、8.1、8.2、8.7、10.5.4、[統計指標設計](../basic-design/metrics-design.md)、[参照契約設計](../basic-design/reference-contract.md)
- 参考: [旧実装](../../archive/2026-12-01/src/symbol_network_report/)

## 1. 設計項目

| 項目 | 内容 | 状態 |
| --- | --- | --- |
| 1-1 | 取得層の構造・正規化モデル | 確定 |
| 1-2 | チェーン世代の識別・取得境界 | 確定 |
| 1-3 | MongoDBフィールド対応・取得クエリ | 確定 |
| 1-4 | Alias解決・Receipt・取引固有情報 | 確定 |
| 1-5 | REST・Nodewatch取得仕様 | 確定 |
| 1-6 | 型変換・取得品質・異常データ | 確定 |

## 2. STEP 1-1 取得層の構造と正規化モデル（確定）

2026-12-02ユーザー承認: C案（統計に必要なデータだけを型付きモデルに正規化）。取得元の構造を直接統計処理に持ち込むA案、全取得元を包括する汎用モデルを構築するB案は採用しない。

### 2.1 構造

MongoReader、RestReader、NodewatchReaderが固定の読み取り操作を提供し、NodeSelector（3.8）が照会するノードを、CrossChecker（3.3・3.4）が採用境界とノード間照合の結果を決める。取得結果を正規化し、型変換、世代・境界・親子関係の整合性、Alias解決、品質を確認して型付きデータを統計処理・観測事実抽出へ渡す。保存はSQLiteとし、内部モデルをDBテーブル構造へ直接結合しない。

- 取得元固有のBSON・JSON構造や接続オブジェクトを統計処理へ持ち込まない。
- 取得元の操作を固定の読み取りに限定し、任意クエリ、書込、索引追加を行わない。別ノードの利用は3.8の選出と3.11の補完に限り、未知のMongoDBへ接続しない。
- 元データを全面複製しない。全取引種別の完全なオブジェクトモデルは作らず、共通情報と指標に必要な固有フィールドのみ正規化する。
- メッセージ本文・暗号文は永続化しない。
- 取得した事実、照合の判断、採用を分ける。取得層は採用を行わず、照合結果と品質を付けて引き渡す。
- 未知の取引種別でも共通情報が有効なら件数集計を継続する。一部の異常は依存する指標に限定して反映する。ただしチェーン世代・確定済みハッシュ不一致等の停止条件は基本設計7.2に従う。
- 取得不能・欠損と正常な0件を区別する。

### 2.2 正規化モデル（名称は仮称）

| モデル | 内容 |
| --- | --- |
| ChainIdentity | ネットワーク・チェーン世代の識別 |
| ChainSettings | epochAdjustment・通貨設定等 |
| NodeObservation | ノードごとの報告値（最新高・確定高・ハッシュ・Epoch/Point・スコア）と観測時刻 |
| ChainObservation | 採用境界H/F/P、ハッシュ、時刻、根拠としたNodeObservation |
| CrossCheckResult | 照合の対象高、比較した項目、一致・不一致・根拠不足、使用ノード |
| Contradiction | 矛盾の種類、対象、双方の値と根拠、影響範囲（3.10） |
| BlockRecord | ブロック明細。ヘッダ全項目を含む |
| TransactionRecord | トップレベル取引 |
| EmbeddedTransactionRecord | Aggregate内部取引 |
| TransferRecord | 解決済み送金先・モザイク・数量。未解決は明示 |
| ReceiptRecord | Receipt。M04の集計用と残高復元用（5.8） |
| ResolutionRecord | 取引時点のAlias解決根拠 |
| OperationRecord | モザイク・Namespace等の操作情報 |
| KeyLinkRecord | VotingKeyLinkの登録・解除（5.8） |
| AccountStateRecord | アカウント状態とMerkle経路（5.9） |
| FinalizationProofRecord | Proof（6.11） |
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

2026-12-02: 基本設計4.1、5.2、5.4、7、7.1、7.2、8.1を具体化する通常の設計判断。旧chain_identity.pyの照合手順を参考とし、旧工程は再開しない。

### 3.1 世代識別と設定

世代ID（generation_id）は SHA-256(network_identifierの1バイト || nemesis_block_hashの32バイト) の32バイトとする。旧実装のseedを含むchain_idとは別契約であり、旧IDを新IDとして流用しない。Mainnet=0x68、Testnet=0x98。seedは32バイトで別管理し、整合性確認に用いる。接続先、時刻、設定版をIDに含めない。世代の登録・切替は管理者が行い、接続先の変更だけで新世代を作らない。

ChainIdentityは network_identifier、nemesis_block_hash、generation_hash_seed、generation_id を持つ。ChainSettingsは generation_id、設定版、適用開始高（根拠がある場合）、取得時刻、epoch_adjustment_seconds、currency_mosaic_id、currency_divisibility と根拠を持つ。数値の具体的な入力形式は1-5/1-6で決める。原時刻はSymbol epochからのミリ秒、正規化UTC時刻は epoch_adjustment_seconds × 1000 + timestamp_ms。時間帯の変換は統計・参照側で行う。整数演算とする。設定履歴を世代別に保持し、現在の設定を根拠なく過去に適用しない。適用設定が不明な範囲の依存指標は未確認・算出不能とする。epoch・通貨等の登録済み設定に説明できない差異がある場合は依存処理を保留して理由を記録し、無断で既存設定を上書きしない。

### 3.2 収集開始時の照合

ネットワーク単位に、選出したノード（3.8）を使って次を行う。通常は主ノード（管理者設定のMongoDB所属ノード。そのRESTを含む）と照合ノード（公開REST 1台）の2台とし、手順1〜3は両ノードへ同時に照会する。

1. 有効な登録世代・接続設定・保存済み設定を読む。各ノードのREST /node/info から識別子とseed、/blocks/1 からnetworkとmeta.hashを取得し、登録済み世代と照合する。主ノードはMongoDB blocksの高1も照合する。/network/properties は6.3.1の条件に該当する場合だけ主ノードから取得し、識別子・seedも照合する。
2. 各ノードのREST /chain/info の1応答から、最新高、確定高、確定hash、Epoch/Point、チェーンスコア（scoreHigh/scoreLow）を取得し、応答完了時刻とともに**ノード報告値**として記録する。各ノードで 1 <= 確定高 <= 最新高 を要求する。
3. 保存済みの最新確認済み確定アンカーA（高・hash）を、各ノードの同じ高のブロックと照合する。
4. 3.3の規則で採用境界H/F/Pを決めて固定する。固定したH・Fのブロックは両ノードからヘッダ全項目を取得し、3.4のヘッダ検査を行う。
5. 主ノードのMongoDBについて、固定したFのblocks、およびfinalizedBlocksを照合する。Fが主ノードの報告した確定高なら、その報告のEpoch/Pointに一致する1行を求める。それ以外なら最新確定ラウンド（4.5）の高がF以上であることを確認する。F=1ならnemesisと一致すること。
6. ノード報告値、照合結果、採用境界、使ったノードの識別子（3.8のnode_ref）を実行単位で記録し、オンチェーン取得を開始する。実行中に各ノードの高が進んでも境界を拡張しない。

照合結果に応じた処理は次のとおり。停止と復帰は基本設計7.2に従う。

| 事象 | 処理 |
| --- | --- |
| 公開RESTの候補が他ネットワーク・他世代 | 候補を除外し別の候補を選ぶ。ネットワークは停止しない |
| 主ノードの識別が登録世代と不一致 | 当該ネットワークのオンチェーン処理を停止 |
| 照合ノードだけがアンカーAと異なるhashを返す | そのノードを除外し3台目へ照会する |
| 主ノードがアンカーAと異なるhashを返す | 確定チェーンの矛盾として停止する。他ノードの一致で上書きしない |
| 主ノードを使わない実行で、照会した2台以上がAと異なる同じhashを返す | 確定チェーンの矛盾として停止する |
| 根拠の取得失敗、ノードの最新高がAに満たない | そのノードを当該実行で使わない。不一致とは区別する |
| 主ノードのMongoDBだけがH・Fに未到達 | 未到達の高を未取得とし、別世代・不一致と判断しない |

主ノードのRESTが使えない場合は、公開REST 2台で境界を決める。主ノードのMongoDBが使えるなら、採用境界とhashが一致する範囲の明細をMongoDBから取得してよい。MongoDBも使えない場合は3.11の範囲でRESTから取得する。

照会に応じるノードが1台だけの場合は、ノード報告値と、暫定・確定の対象範囲のブロックヘッダを**未照合の候補**として保存する（保存設計3.5）。採用、coverage、カーソルの更新は行わない。取引等の明細は取得しない。2台目の復帰後は、候補のhashとヘッダを採用境界へ照合し、一致したものだけを通常のチャンク処理の入力に使う。

### 3.3 境界の決定と固定

ノード報告値と採用境界を別に扱う。2ノードをX・Y、報告された最新高をH_x・H_y、確定高をF_x・F_yとする。

**最新高H**

1. h0 = min(H_x, H_y) のhashを両ノードで比較し、一致すればH = h0とする。
2. 一致しなければ3台目に照会する。次をすべて満たす2台がある場合は、その2台を選出し直して1からやり直す（やり直しは1回まで）。
   - 2台がアンカーAのhashに一致する。
   - 2台のh0付近のhashが互いに一致する。
   - 2台とも、同じ照会時点のチェーンスコアが残る1台以上である。
   - 2台が同一ノード・同一運営者と判明していない。
3. 満たさない場合は、照会した全ノードでhashが一致する最も高い高をHとする。探索は max(A, h0−4096) からh0までの二分探索（各ノード最大13回）とし、この範囲に一致がなければ暫定部分を保留する。

**確定高F**

1. f0 = min(F_x, F_y) とする。報告の低いノードの確定hashが、もう一方のノードの同じ高のブロックhashと一致し、両方のアンカー照合が成立している場合に、Fの候補をf0とする。報告の高い側だけが確定と示す範囲は、ブロックhashが一致しても確定としない。
2. f0がA未満なら、Aの高で両ノードのhash一致を確認できた場合に限りF = Aとし、新しい確定範囲なしとして続ける。報告の後退は`finalization_regressed`として記録し、保存済みの確定範囲を未確定に戻さない。
3. hashが一致しない場合は確定根拠の矛盾とし、3台目に照会する。3台目と、アンカーから連続する一方の確定hashが一致する場合だけ、その2台で1をやり直す。それ以外は当該実行の新規確定処理を保留する。
4. Epoch/Pointは、Fを報告したノードの値を使う。同じ高を異なるEpoch/Pointで報告した場合は、両方を記録し、小さい組を採用境界に使う。

**同期差**: 最新高の差が20ブロックを超える、または確定高の差が40ブロックを超える場合は3台目に照会する。進んでいる側と3台目が互いに差の範囲内で一致するなら、その2台へ選出し直し、遅い側に`node_sync_lag`を記録する。範囲内の差は正常であり、不一致としない。判定値は設定可能な初期値とする。

P = max(0, H − 5) とする。高の範囲は両端を含む。

| 系統 | 対象 |
| --- | --- |
| 確定 | 1..Fの未処理・欠損・補完・再取得対象 |
| 暫定部分 | F+1..P（P <= Fなら空） |
| 先端除外 | 未確定かつPより大きい高 |
| 最新観測 | ノード報告値、採用境界、各ブロックの時刻等（取得できたもの） |

既にファイナライズ済みのブロックは確定系として扱い、確定系・暫定系の高を重複させない。確定部分を含む暫定統計もPを上限とし、全体を暫定とする。

実行中にノードを替える場合は、新しいノードについて手順1〜3（識別、アンカー）と固定H・Fのhash一致を確認する。成立しなければその範囲を保留し、固定境界は変えない。**処理しなかった実行、保留した実行は、既存の採用境界と、それに基づく現行の暫定結果を変更しない。**

初回補完の目安は実行時のJST当日開始から120暦日前以降とし、ジェネシスからの一括取得は行わない。期間から高さへの検索は開始候補を探すためだけに使い、対象時間と固定した高さ境界の両方で制限する。同一時刻のブロックを取りこぼさず、生成間隔に必要な直前高のブロックを別途取得する。

### 3.4 取得チャンクの整合性

基本設計7.1の取得単位・予算に従う。1チャンク[L, U]について次を確認する。

1. 対象高の存在・一意性、network、previousBlockHashによる連続性。Lの直前高のhashが採用済み、または今回確認した範囲と接続すること。
2. **ヘッダ検査**: ヘッダ全項目からブロックhashを再計算し、取得したhashと一致すること。直列化は[パッケージ詳細設計](../../packages/symbol-balance-reconstruction/docs/detailed-design.md)5.1と同じ定義を使う。Reportは独自に実装し、M01〜M12をパッケージに依存させない。
3. **ノード間照合**: Uのhashを、採用境界に使ったもう一方のノードの同じ高のhashと比較する。1・2と合わせ、チャンク内の全ヘッダ項目（時刻を含む）が照合済みのhashに結び付く。チャンクが採用済み範囲と採用境界の双方に連続するなら、同じ照合を省略できる。
4. 取引・Receipt・解決Statement等を取得した後、採用前に主ノードから同じ高のhashを再取得し、変化・欠損がないこと。
5. 明細の照合（4.7、5.2、5.8）。

ヘッダ項目の欠損や未知のブロック版で2を実施できない場合は、チャンク内の各高のヘッダを照合ノードと比較できた範囲だけを採用し、できない高は`header_unverified`として採用しない。4は取得中の変化を見つけるための確認であり、元DBの内容の証明とはしない。

| 結果 | 処理 |
| --- | --- |
| 暫定チャンク内のhash変化・欠損 | 採用せず、予算内の再取得または次回へ繰り越す |
| 未保存の確定チャンクのhash不一致 | 採用せず、範囲を保留し3台目へ照会する。当該ネットワークのほかの確定範囲の採用も当該実行では進めない |
| 保存済み確定ブロックのhash相違 | 3.2の確定チェーンの矛盾として停止 |
| 同一hashで時刻・ヘッダ項目・明細が異なる | 3.10の矛盾として記録し、依存範囲を不一致とする。正常なロールバックとして扱わない |

欠損区間を超えたデータを保存する場合は、個別区間の連続性と照合できた境界を記録し、未確認の接続部分を明示する。連続処理済みカーソルを欠損越しに進めない。

実行終了時に登録済み世代・固定Fのhashを再確認し、失敗は実行状態に反映する。既に原子的に保存した整合チャンクは一律削除しない。矛盾が検出された場合は停止状態から既存結果を参照できるようにする。

### 3.5 暫定差分・再取得

暫定対象は新しい側から最大2,000ブロック（基本設計7.1）。保存済み暫定と取得元の高別hashを照合し、相違・未取得・過去に不完全だった高だけ必要明細を再取得する。hashが同じでも品質不良や未取得フィールドは再取得対象となる。

同一高で異なる有効なhashが採用境界と連続して確認された場合は、旧暫定値・事実を取消/置換し、旧版と新しい根拠を保持する。低いHや一時的な欠損だけでは取消を確定しない。以前の暫定高が今回のPを超えた場合は今回の統計対象外とし、旧観測の履歴を保持して再確認待ちとする。F以下へ移った暫定高は確定系で独立して取得・品質確認し、旧暫定との対応と差を記録する。単なる暫定値の昇格は行わない。予算超過範囲は部分・未取得として明示する。

暫定統計に入れるのは、**現在の採用境界を決めた実行で照合が成立した暫定ブロック**だけとする。過去の実行で保存され、今回の境界と照合していない暫定ブロックは入力に使わず、未照合の高として不足に数える。照合は、同じhashが今回の範囲の連続に含まれることの確認で足り、明細の再取得を必要としない。

### 3.6 取得層の引継ぎ契約

ChainObservation/AcquisitionResultには少なくとも run_id、network_identifier、generation_id（未確認時はnullまたは候補と区別）、設定版、node_ref、観測・照合時刻、ノード報告値（最新高・確定高・hash・Epoch/Point）、採用境界H/F/Pとそのhash・時刻、取得要求高範囲、実取得高範囲、連続性・ヘッダ検査・ノード間照合の結果、依存データ別品質、理由コードを持たせる。ノード報告値、採用境界、確認済みアンカー、取得済み高、採用済み高を別管理する。確認できない値は補完しない。フィールド名・状態コードは7章、保存キーは保存設計で定める。

世代不一致・確定チェーンの矛盾では当該ネットワークの確定・暫定集計を停止する。元の識別・hashに再一致し、必要な照合が揃った場合のみ自動復帰する。異なる世代や保存済み確定記録の変更は管理者承認が必要。チェーン状態・Nodewatchは世代未確認の観測として独立継続し、既存確定値は無断で変更しない。

### 3.7 残る確認事項

照合・探索の動作は公開仕様と既存実装から設計しており、実機での動作・所要時間は確認していない。実装時に固定データとテストダブルで3.12の条件を確認する。

### 3.8 ノードの選出・除外・復帰

ノードは、内部で発行した不透明なID（node_ref、UUID）で識別する。origin・名前解決結果はnode_refの内部属性とし、参照結果・ログに出さない。由来は次の二つに分け、混在させない。

| 由来 | 接続先 | アドレスの制限 |
| --- | --- | --- |
| configured | 管理者が設定した主ノードのREST・MongoDB、および任意設定の照合用REST | 設定値に従う。非公開アドレスを許可する |
| discovered | 自動探索した公開REST | 6.10の制限を常に適用する |

**候補の収集**: 保存済みの最新のNodewatch api scope（6.5）を使い、探索専用の追加取得は、24時間以内の成功した観測がない場合だけ行う。次をすべて満たす行を候補とする。

- endpointが6.10の形式を満たす。HTTPSを優先し、HTTPは不足時だけ使う。
- rolesにAPIビットがあり、isHealthyがfalseでない。
- heightが同じscopeの有効なheightの中央値から20ブロック以内にある。
- node公開鍵・main公開鍵が主ノードと一致しない（主ノードの/node/infoの公開鍵と比較する）。

候補からは無作為に選ぶ。同じ条件で高い順に選ぶことはしない。

**適格確認**: /node/info（network、seed）、/blocks/1（nemesis hash）、/chain/info、アンカーAのブロックhash、/node/healthを確認し、すべて成立したノードを適格とする。取得能力はREST版と必要な固定操作の応答で判定する。

**運営者の独立性**: 登録可能ドメイン、main公開鍵、名前解決したアドレスの範囲（IPv4は/24、IPv6は/48）のいずれかが一致する候補は、同じ運営者の可能性があるものとして同時に選ばない。候補が不足する場合は選んでよいが`operator_shared_suspected`を記録する。一致しないことは独立の証明ではないため、独立性は、管理者が設定で示した場合を除き`unverified`とする。

**実行ごとの選出**: 適格ノードを最大8台保持し、実行ごとに無作為に1台（主ノード不能時は2台）を照合ノードとする。適格が3台以上あるときは、前回の照合ノードを避ける。管理者設定の照合用RESTも同じ母集団に加える。

**除外と復帰**

| 理由 | 除外する条件 | 除外期間（初期値） |
| --- | --- | --- |
| identity | network・seed・nemesisの不一致 | 7日 |
| anchor | 保存済み確定アンカーと不一致 | 24時間 |
| failure | 連続3回の取得失敗 | 1時間から倍増し最大24時間 |
| lag | 連続3回の`node_sync_lag` | 1時間 |
| minority | 3台照会で採用されなかった側 | 6時間 |

- 除外期間が過ぎたノードは、適格確認に再び成功した場合だけ復帰する。正常な照合が成功すると連続回数を0に戻す。
- 主ノードは除外せず、当該実行で使わないだけとする。
- 選出・除外・復帰は、理由、判定時刻、判定に使った観測とともに記録する。

**探索の予算**: 適格ノードが4台未満、または最後の探索から6時間を超えた場合に、ネットワークごとに1回の実行で最大4候補・合計15秒まで適格確認を行う。通信は接続5秒・読取5秒とし、全体の実行予算に含める。3台目の照会は1回の実行・ネットワークにつき最大2台とする。

既存symbol-nem-node-pickerの評価: Nodewatchの観測からAPIノードを高さとSSLで絞り、無作為に選ぶ考え方を採用する。TypeScript製で実行環境が異なること、接続先の安全性・世代・独立性・除外を扱わないことから、実行時の依存には加えない。最大高以上だけに絞る条件は、正常な同期差を排除するため採用しない。

### 3.9 時刻順の判定

高さiのブロック時刻をt(i)とする。i < j なら t(i) < t(j) でなければならない。判定の対象は、同じ世代について保持する次のすべての時刻とする。

- 採用済みブロック（確定・現行暫定）。隣接高に限らず、欠損を挟んだ離れた高を含む。
- 現在の採用境界H・Fと、保存済みの過去の境界の観測。
- 未解決の矛盾（3.10）が保持する観測。

新しいチャンク[L, U]については、チャンク内の隣接高に加え、保持する時刻のうち高がL未満のものの最大値がt(L)未満、Uを超えるものの最小値がt(U)を超えることを確認する。境界の観測を記録するときも同じ確認を行う。

逆転を見つけた場合は`time_order`の矛盾を登録する。影響範囲は次の和とし、時刻に依存する結果を完全としない。

- 逆転した各ブロックの時刻が属する基礎窓。
- 逆転した組より低い側で最後に整合する高の時刻から、高い側で最初に整合する高の時刻までと重なる全基礎窓。整合する高がない側は、取得済み範囲の端までとする。
- これらに依存する合成・比較・観測事実。

時刻を必要としない高さ基準の件数・連続性には影響させない。

### 3.10 矛盾の種類と解消

欠損（根拠がない）、矛盾（根拠が食い違う）、停止（ネットワークの処理を止める）を区別する。矛盾は次の単位で登録し、保存設計6.6の台帳で持続させる。

| 種類 | 内容 | 解消の条件 |
| --- | --- | --- |
| fork | 未確定の同一高に異なるhash | 採用境界と連続する一方が照合で定まる |
| anchor | 保存済み確定hashと異なるhash | 主ノードを含む2ノードで保存値との再一致。記録の訂正は管理者 |
| identity | 登録世代との不一致 | 元の識別に戻る。新世代は管理者が登録 |
| same_hash | 同一高・同一hashで時刻・ヘッダ項目・明細が異なる | ヘッダ項目は、hash再計算に一致する値が一つに定まり、別ノードでも同じ値を確認する。明細は、同じhashについて全照合に成功した再取得が得られ、食い違う値が誤りだった根拠が残る |
| time_order | 3.9の逆転 | 逆転した両側の時刻をヘッダ検査で確認し直し、順序が正常になる |
| details | 件数・親子・手数料・Statement・Merkle根の不一致 | 同じhashの再取得で、当該照合を含む関係する照合がすべて成功する |
| settings | 設定の適用根拠の食い違い | 6.3.1の再確認で根拠が一意になる。適用範囲の訂正は管理者 |

- 検出した矛盾は、値を採用しなかった場合も登録する。双方の値、取得元のnode_ref、観測時刻、対象の高・hash、影響範囲を残す。
- 実行境界の変更、固定Fの更新、再取得の失敗、値の欠落、該当ブロックが今回の取得範囲から外れたことでは解消しない。
- 一部のデータ種別だけの再取得では、その種別に関係する照合だけを再評価する。例えば取引だけを再取得した場合も、手数料総額（ヘッダ・Receiptを含む）の照合を再評価し、不一致なら登録し、すべて一致した場合だけ解消する。
- 解消時は、解消根拠と時刻を記録し、影響範囲を再計算待ちにする。登録と解消の履歴は消さない。
- 管理者の訂正は運用設計4.3に従う。

### 3.11 REST補完

取得失敗または照合不一致は、同じノードで有限回再試行した後、原因と予算に応じて選出済みの別ノードのRESTで補完する。論理的な取得1件の試行は、補完を含めて最大3回とする。3.3のノード間照合と3台目の照会はこの回数に数えない。

| データ | RESTでの補完 |
| --- | --- |
| ブロックヘッダ・件数・手数料 | 可。3.4の検査を適用する |
| 取引（Embeddedを含む）、送金、操作 | 可。6.2の操作で1高ずつ全ページを取得し、4.7の照合が揃った場合に限る |
| Receipt・解決Statement | 可。`height`を1高ずつ指定し、返却された全件の高を確認する |
| 元の`meta.addresses`（M07の関連件数、M08の関与識別子） | 不可。RESTの応答から同じ集合を得られないため欠損とする |
| finalizedBlocks | 不可。REST /chain/infoの報告値と区別する |
| M13・残高復元の取引内容の保証 | 不可（基本設計10.5.1）。通常統計に採用できても復元用の保証には使わない |

- 1ブロックの明細を複数のノードから組み合わせる場合は、すべてのデータ種別が同じ高・hashに帰属し、必要な照合が揃うことを要する。揃わないデータ種別だけを欠損または矛盾とする。
- 補完は1回の実行・ネットワークにつき最大50ブロック・200要求とし、チャンク間隔100msと並列1を守る。使ったノードと照合結果をデータ種別ごとの根拠に残す。
- 現在の状態を過去の値の代わりに使わない。

### 3.12 検証条件（取得境界・照合）

固定データとテストダブルで確認する。基本設計8.7に対応する。

| 条件 | 期待結果 |
| --- | --- |
| 高さの差が正常範囲、確定高だけが異なる | 低い側までを採用し、不一致としない |
| 一方の確定高がアンカー未満 | F=Aで継続し、確定範囲を戻さない |
| 先端のフォーク、2対1の一致、3台すべて不一致 | 条件を満たす2台の範囲、または全ノード共通の範囲だけを採用する |
| 2対1の多数派がアンカーと不一致、またはスコアが低い | 多数派を採用しない |
| 1台だけ応答し、後に2台目が復帰 | 候補だけを保存し、復帰後に照合できた範囲だけを採用する |
| 候補ノードの世代不一致 | 候補だけを除外し、ネットワークを停止しない |
| 固定Fと後から取得した同じ高・hashの明細で時刻が異なる。その後にFを更新 | 矛盾が残り、解消条件を満たすまで依存窓を完全としない |
| 欠損を挟んだ離れた高との時刻逆転 | 影響範囲の全窓を完全としない |
| 取引だけの再取得で手数料照合が不一致、次の再取得で一致 | 登録され、関係する照合がすべて成功した時点だけで解消する |
| 保留した実行の後の参照 | 既存の境界と暫定結果が変わらない |
| RESTで補完した取引 | M07の関連件数・M08の関与識別子は欠損、他の指標は照合に応じて採用する |

## 4. STEP 1-3 MongoDBフィールド対応・取得クエリ（確定）

2026-12-02: 基本設計4.1、7.1、8.2と統計指標設計M01〜M12を具体化する通常の設計判断。参照資料は旧実装mongo_reads.py、mongo_normalization.py、profile_data/mongodb.json、旧P0-02/04/05の記録。旧P0-02ではMainnet/Testnet双方の主要3コレクションの索引と主要BSON型を確認済み。旧P0-04では件数・手数料・親子対応と対象版ソースの照合を実施済み。既存記録は全履歴・全バージョンの保証ではない。新たな実機検証は行わない。

### 4.1 取得対象と責務

DBはcatapultを対象とする。blocks、transactions、finalizedBlocksは本節で取得契約を具体化する。transactionStatements、addressResolutionStatements、mosaicResolutionStatementsはM04/M06/M07等に必要な取得対象とするが、具体的なフィールド・索引・Receipt Source・解決規則は1-4で定める。accountsはM13の候補の絞り込みと起点（5.9）に限り、アドレスを指定して取得する。現行mosaics/namespacesの状態、unconfirmedTransactions、partialTransactions、その他のコレクションは定型収集対象外。現在のリンクや残高を過去の取引・統計の根拠にしない。

MongoReaderは固定の読み取りメソッドのみを提供し、MongoClient/Database/Collectionを外部に渡さない。無認証は同一ホストのloopbackへ固定し、認証時は読取専用アカウントを使用する。MongoDBの接続先は管理者設定の1台だけとし、自動発見・自動切替を行わない（別ノードによる補完はRESTに限る。3.11）。設定値は管理者の設定からのみ受け付ける。固定find、必要な索引メタデータ・接続確認の読み取りだけを許可し、全件走査・書込・索引追加・任意コマンド・任意集約を行わない。

### 4.2 blocksのフィールド対応

BSON longは64bit符号付き、intは32bit符号付き、binはgeneric binary subtype 0を指す。U64/U32は対象フィールドに限って符号なしビット復元し、Python intとする。高さ・時刻は索引の符号付き範囲を超えないこと。詳細な型検証は1-6で定める。

| MongoDBフィールド | BSON | 正規化名・型 | 依存 |
| --- | --- | --- | --- |
| block.height | long | height: int (1..2^63-1) | 共通 |
| block.timestamp | long | timestamp_ms: int (Symbol原時刻、0..2^63-1)、timestamp_utc_ms: intまたはnull（適用epoch未確認時） | M01〜M10 |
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

ヘッダ検査（3.4）と残高復元（5.8）のため、次の項目を追加で取得・保存する。上表の項目の意味と、既存指標での使い方は変えない。

| MongoDBフィールド | BSON | 正規化名・型 | 用途 |
| --- | --- | --- | --- |
| block.signature | bin64 | signature: bytes | ヘッダ検査 |
| block.proofGamma / proofVerificationHash / proofScalar | bin32 / bin16 / bin32 | 同名のsnake_case: bytes | ヘッダ検査 |
| block.transactionsHash / receiptsHash / stateHash | bin32 | 同名のsnake_case: bytes | ヘッダ検査、明細・状態の照合 |
| block.votingEligibleAccountsCount | int | U32。Importance・Nemesisだけ | ヘッダ検査、M13の網羅性確認 |
| block.harvestingEligibleAccountsCount | long | U64。同上 | ヘッダ検査 |
| block.totalVotingBalance | long | U64。同上 | ヘッダ検査、M13の網羅性確認 |
| block.previousImportanceBlockHash | bin32 | bytes。同上 | ヘッダ検査 |
| meta.stateHashSubCacheMerkleRoots | array of bin32 | bytesの順序付き配列 | 状態証明（5.9） |

NormalブロックでImportance固有項目がないことは正常とし、欠損としない。meta.generationHashは取得必須としない（世代のgenerationHashSeedとは別のフィールドである）。meta.transactionMerkleTree・statementMerkleTreeは、明細から再計算するため取得しない。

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
| meta.merkleComponentHash | bin32 | merkle_component_hash: bytes | トップレベル、取引集合の照合（4.7） |
| transaction.size | int | size: int (正の値) | トップレベル |
| transaction.maxFee | long | max_fee: U64 | トップレベル、実支払と区別 |
| meta.addresses | array of bin24（既存関与アドレスの意味に従う） | involved_addresses: set[bytes] | トップレベル、M07/M08 |
| meta.aggregateId | ObjectId | 一時親結合キー | Embedded |
| meta.aggregateHash | bin32 | aggregate_hash: bytes | Embedded |

トップレベルはmeta.aggregateIdが存在しない行、Embeddedは存在し有効なObjectIdを持つ行。null/不正値をトップレベルとみなさない。Aggregate Complete=0x4141、Bonded=0x4241。親子関係の確認は同一チャンク内で行い、ObjectId・親の種別・高・ハッシュの一致を要求する。トップレベルのmeta.indexと親ごとのEmbedded meta.indexは対象版の0始まり連続性を確認する。トップレベルのキーは(generation_id, block_hash, transaction_hash)、Embeddedは親キーと内部index。ブロック高のみを永続キーとしない。Cosignatureは独立Txではない。連署者はM08の署名鍵集合に含めないため、cosignaturesの内容は初期必須projectionに含めず、Aggregateのsizeは連署を含む保存済みサイズを使用する。

meta.addressesは既存日次集計における関与アドレスの意味を維持する。バイナリ幅・配列型・個々のアドレスの解釈は対応版の資料で1-6までに確認する。不正・欠損の配列は空集合とみなさず、M07/M08に反映する。親の関与アドレスをEmbeddedの実際の送金先に転用しない。必要なTransfer・操作の追加projectionは1-4で定め、原則同一の高さ範囲のfindに統合する。メッセージは形式判定のための一時入力に限り、本文・暗号文は永続化しない。

### 4.4 finalizedBlocks

block.height (long→正のint)、block.finalizationEpoch (int→U32)、block.finalizationPoint (int→U32)、block.hash (bin32→bytes) のみ。RESTの固定Epoch/Pointと一致する1行を取得し、固定F・ハッシュと照合する。採用境界Fが別ノードの報告による場合は、最新確定ラウンドの高がF以上であることを照合する（3.2）。Heightは非一意のため、高だけで確定記録を1件と仮定しない。観測時刻はReport側のREST観測時刻を使用し、確定が生じた時刻と同一視しない。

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
| 最新確定ラウンド | なし（上位1件だけ） | block.finalizationEpoch:-1, block.finalizationPoint:-1 | 同上 | 1 |
| アカウント状態 | account.address in [最大100件] | なし | account.address_1 | 件数+1 |

range条件は $gte/$lte を使う。hash再照合のprojectionはblock.height、block.network、meta.hashに限定する。期間境界のprojectionはblock.height、block.timestamp、block.network、meta.hash、block.previousBlockHash。確定ラウンドのU32は対応するBSON int32ビット表現に変換し、等値検索を用いる。DB側でmeta.indexを含む複合ソートを要求しない。ブロック内の並び・親子結合はPython側で処理する。

期間[start,end)を確定完全と判定するためには、各時刻境界の前後の隣接高・ハッシュ・時刻を確認する。終端以降の最初のブロックまでF以下で確認できること（終端と同時刻のブロックを含む）。Fの時刻より後の期間を完全扱いしない。開始が世代開始以前なら高1を境界として世代開始前を対象外と明示する。完全な空期間は連続した前後ブロックに挟まれ、その範囲が確認できた場合のみ0件とする。境界候補が固定H/F/Pを超えるときは集計対象に含めず、必要な確定・暫定範囲の境界が不足している場合は完全としない。時刻順序は3.9に従い、保持する離れた高と固定境界の時刻を含めて判定する。矛盾があれば、影響範囲の時刻境界に依存する集計を完全としない。旧記録のtimestamp索引は一意であるが、同一時刻の取りこぼしを避ける条件は維持する。

### 4.6 取得上限とエラー

基本設計7.1の500ブロック、並列1、間隔100ms、サーバー側検索10秒、開始5分・強制終了10分、最大3試行、ネットワーク別上限を維持する。旧実装を参考に、取引取得の1チャンク初期上限を20,000行・受信BSON合計32MiB、カーソルbatchSizeを500行とする（通常の詳細設計判断。設定可能）。行上限+1または容量超過を検出したら未完了結果として破棄し、欠損/未処理を記録する。タイムアウト・行数/容量上限時はチャンクの高さ幅を半減して基本設計の最小50ブロックまで縮小する（もともと50未満の端数範囲はその幅を維持）。一回の予算・試行を超えて続けない。最小幅でも完了しなければその範囲を繰り越し、管理状態に明示する。縮小時は未処理範囲と次回の許容幅を保存設計6.1/運用設計2.2に従い永続化し、次回runで初期幅へ自動復帰させない。上限変更は保証の弱体化を伴わない範囲の管理設定とする。カーソル完了前の取得分を完全データとして扱わない。Statementの追加上限は1-4で定める。接続・認証・索引・構造・件数不一致・時間/件数/容量超過は区別して記録する。認証失敗・索引不適合等、再試行で解決しない理由を無条件に再試行しない。

### 4.7 チャンク内の照合・指標依存

高さごとにT=トップレベル数、E=Embedded数、V=T+Eとし、対応版でT=meta.transactionsCount、V=meta.totalTransactionsCountを確認する。未知プラグイン等でメタデータの意味が保証できない場合は該当照合を未確認とし、共通構造の有効な件数は品質付きで保持可能とする。実支払手数料は各トップレベルsize×block.feeMultiplierの和をmeta.totalFeeと照合する。maxFeeを実支払としない。ブロック内全取引の取得が不完全なときは件数・手数料の照合を完全としない。トップレベル取引のmerkleComponentHashをindex順に並べたMerkle根を計算し、block.transactionsHashと照合する（計算規則はパッケージ詳細設計5.2と同じ）。不一致は3.10のdetailsの矛盾とする。merkleComponentHashが取得できず照合できない場合は根拠に未実施と残すが、件数・親子・手数料の照合が成立する既存指標の品質は下げない。取引が0件なら根が32バイトの0であることを確認する。符号なし整数の合計・積はPython intで計算する。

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

取得不良は高・フィールド・データ種別ごとに識別し、依存しない有効な指標を一律に失敗にしない。個別指標の完全性判定はSTEP 2で定める。手数料総額の照合は、ブロックヘッダ、全トップレベル取引、およびReceipt（5.5）に依存する。いずれかを再取得したときは再評価する（3.10）。既存の確定済みハッシュ・世代の不一致は1-2の停止規則を優先する。

### 4.8 残る事項

1-4でReceipt/解決Statementのフィールド・索引、Transfer・操作固有フィールド、Alias解決の出典、追加取得上限を定める。1-6でBSON型の厳密な変換、meta.addressesの具体的な解釈、未知・欠損の状態コードを定める。旧資料にない部分は既存の対応版ソースから判断し、それでも機能設計に必要な情報が不足する場合のみ限定確認する。旧試験の再開・実装は行わない。

## 5. STEP 1-4 Alias解決・Receipt・取引固有情報（確定）

2026-12-02: 統計指標設計M03/M04/M06/M07/M08/M10に必要な範囲を通常の詳細設計判断として確定する。取得元の現行状態に依存せず、ブロックに帰属する取引・Statementを根拠とする。Importanceブロック固有の項目は、ヘッダ検査とM13のために収集する（4.2）。Finalization停滞の原因を利用側が直接調査する責務分離は変えない。

### 5.1 根拠資料と適用範囲

[Symbol Receipt仕様](https://docs.symbol.dev/concepts/receipt.html)、[ReceiptからのAlias解決](https://docs.symboltest.net/ja/devbook/namespaces/resolve-namespace-from-receipt/) および既存の対象版 client/catapult/v1.0.3.11 の次のソースを確認した。

- [Statement mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/TransactionStatementMapper.cpp)、[Resolution mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/ResolutionStatementMapper.cpp)、[Block mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/BlockMapper.cpp)
- [MongoDB索引定義](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/scripts/mongo/mongoDbPrepare.js)、[Receipt mapper factory](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/MongoReceiptPluginFactory.cpp)、[HarvestFeeObserver](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/plugins/coresystem/src/observers/HarvestFeeObserver.cpp)
- [Account state mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/AccountStateMapper.cpp)、[EntityHasher](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/model/EntityHasher.cpp)、[Block.h](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/model/Block.h)、[KeyLink mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/KeyLinkTransactionMapper.cpp)、[Finalization proof route](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/rest/src/routes/finalizationRoutes.js)
- [Transfer mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/plugins/transfer/src/TransferMapper.cpp)、[Transaction mapper](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/TransactionMapper.cpp)、同版mosaic/namespace各mapper、[ResolutionStatement](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/model/ResolutionStatement.cpp)

旧資料でStatementコレクションの存在は確認済みだが、下記追加索引・フィールドの実機での存在・全履歴の対応は今回未検証。対応版ソースから固定クエリを設計できるため事前実機検証は行わない。実行時に索引・型・件数を照合し、差異は品質に反映する。未知版を既知版と推定して解釈しない。

### 5.2 Statementの一括取得

4.2のblocks projectionにmeta.statementsCount（BSON int、非負、OptionalStatementの存在に依存）を追加する。4.5の固定読取に以下を追加する。各findはstatement.heightのBSON long範囲 $gte L / $lte U、sort statement.height:1、固定projection、maxTimeMS=10秒とする。_idは不要。下記のキー順を持つ既存索引をhintし、索引名はメタデータから対応キーを選択する（名前だけで互換としない）。すべての高さに対して3種類を取得し、件数の独立した根拠を確保する。M04・M06・M07では、対象外のReceiptの内容や未使用Aliasの値を使わない。残高復元のための保存は5.8に従う。取引ごとの追加問い合わせは行わない。

| コレクション | 既存索引キー（対応版の定義） | projection |
| --- | --- | --- |
| transactionStatements | statement.height:1, statement.source.primaryId:1, statement.source.secondaryId:1 | statement.height、statement.source、statement.receipts.version/type/mosaicId/amount/targetAddress/senderAddress/recipientAddress/artifactId |
| addressResolutionStatements | statement.height:1, statement.unresolved:1 | statement.height、statement.unresolved、statement.resolutionEntries.source/resolved |
| mosaicResolutionStatements | statement.height:1, statement.unresolved:1 | 同上 |

statement.source.primaryId/secondaryIdはBSON int→U32。statement.receiptsとresolutionEntriesは配列であり、行数は配列要素数ではなくStatement文書数。Address系unresolved/resolvedはbin24、Mosaic系はBSON long→U64。Transaction Statementの一意キーは高＋source、Resolution Statementは高＋種類＋unresolved。受領データはそのチャンクのblock_hashと対応付ける。3種の文書総数を高ごとにmeta.statementsCountと照合し、重複・範囲外・不正source・配列構造を検査する。カウントは元DB内の整合性確認であり暗号学的検証ではない。全Statementのhashから求めたMerkle根をblock.receiptsHashと照合できる場合（5.8）は、その結果も根拠に残し、不一致は3.10のdetailsの矛盾とする。対象版でblock mapperが出力しない場合や件数不一致時は完全性未確認・欠損等を明示し、空の検索結果を無条件に0とみなさない。全3種の正常終了と有効なcountが一致した場合に、存在しないStatement/Receiptを不存在と判定できる。既知の正の値は部分的な根拠として扱い得るが、総額・完全な件数・0件等には品質条件を適用する。ブロックハッシュ前後照合は3.4に従う。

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

対象版のReceipt version=1。type=0x2143 (Harvest_Fee)、0x5143 (Inflation) を解釈する。version/typeはBSON int、mosaicId/amountはlong→U64、Harvest_FeeのtargetAddressはbin24。sourceと配列内位置を記録し、通常はブロック起因(0,0)を期待する。ReceiptRecordの識別は世代＋block_hash＋source＋receipt_index（配列の0始まり）とする。受取先・金額が同じ別Receiptを重複と見なさない。その他のtypeはM04の対象外とし、ロック返却、レンタル料等を報酬に加えない。

HarvestFeeObserverでは、手数料と当該高のインフレ発行額を合算した後、ハーベスター、受益者、ネットワークへ配分し、実際の入金先へのHarvest_Fee Receiptを生成する。そのためHarvest_Feeを純粋な取引手数料として扱わない。転送先のアカウント処理もあるため、ReceiptのtargetAddressから受取主体の役割を決めつけない。

- 手数料 F = block.meta.totalFee（最小単位）。
- 新規発行額 I = ネイティブ通貨のInflation Receipt合計。3種Statementの取得完了・件数照合・対応版の生成規則を確認でき、Inflation ReceiptがなければI=0。Receipt無効・count欠損・未知版・不完全時はnull。
- 報酬総額 R = ネイティブ通貨のHarvest_Fee Receiptの合計。宛先ごとの合計を配分として保持。
- 通常・Importanceの対応版で有効なStatementを取得し、R=F+I を照合する。欠損・不一致・非ネイティブReceipt・未知の関連版は依存指標に反映。Nemesisは特殊処理としてこの式の必須照合対象外とし、通常の発行量変更イベントの比較基準にはしない。
- Receiptの配分を手数料分/インフレ分へ按分して事実としない。F、I、実受取総額を別に保持する。受取主体の役割が別根拠で確認できないときは宛先別総額のみ。
- インフレ額が確認できた連続高を比較し、変更高・前後値・差を記録。欠損をまたいだ場合は変更範囲のみを示し、高を確定しない。

M04の根拠は必要なReceiptの正規化情報・照合状態とする。完全性判定はSTEP 2で具体化する。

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

### 5.8 残高復元とM13のための明細

基本設計10.5.4の追加項目を次のとおり取得する。4.5と5.2の読み取りに含め、同じ範囲を別に読み直さない。

**Receipt**: version・type・sourceと、種別ごとの次の全項目を正規化する。

| 種別の系統 | type | 項目 |
| --- | --- | --- |
| BalanceTransfer | 0x124D、0x134E | senderAddress、recipientAddress、mosaicId、amount |
| BalanceChange | 0x2143、0x3148、0x2248、0x2348、0x3152、0x2252、0x2352 | targetAddress、mosaicId、amount |
| Inflation | 0x5143 | mosaicId、amount |
| ArtifactExpiry | 0x414D、0x414E、0x424E | artifactId |

解決Statementは、unresolvedと、resolutionEntriesのsource・resolvedの全件を順序どおり正規化する。未知のtype・versionは識別情報を残し、残高復元には非対応として渡す。

**取引**: 5.3と5.6に加え、通常・Embeddedの両方で次を取得する。全トップレベル取引のsize・signer_public_key・merkle_component_hash（4.3）も復元の入力とする。

| 種別 | type | transaction以下の項目 | 用途 |
| --- | --- | --- | --- |
| Hash Lock | 0x4148 | mosaicId、amount、duration、hash | Receiptとの照合 |
| Secret Lock | 0x4152 | mosaicId、amount、recipientAddress、secret、hashAlgorithm、duration | Receiptとの照合 |
| Secret Proof | 0x4252 | recipientAddress、secret、hashAlgorithm | Receiptとの照合。proofは取得しない |
| Mosaic Supply Revocation | 0x434D | sourceAddress、mosaicId、amount | 残高変動 |
| Voting Key Link | 0x4143 | linkedPublicKey、startEpoch、endEpoch、linkAction | M13の鍵履歴 |

linkActionは0=解除、1=登録。startEpoch・endEpochはU32。Embeddedの署名者は、親ではなくEmbedded自身のsignerPublicKeyを使う。

**検査**: 全Statementのhashとその順序からMerkle根を計算し、block.receiptsHashと照合する（規則はパッケージ詳細設計5.3と同じ）。Transferを含む各種の取引内容について、基本設計10.5.1の保証条件を高さごとに評価し、`content_assurance`として次を残す。

| 条件 | 成立の判定 |
| --- | --- |
| source_registered | 取得元の登録（運用設計4.6）が有効で、観測したノード版が登録とパッケージの対応表に一致する |
| complete_read | 取得元が主ノードのMongoDBで、4.6の上限で打ち切られず、カーソルが正常に完了した |
| block_bound | 取引集合のMerkle根、ヘッダ検査、Embeddedの親の両キーが一致した |
| fields_complete | 種別・版が既知で、上記の全項目が正しい型で存在し、Embeddedの番号と総数が一致した |

四つすべてが成立した高さだけを保証の対象とする。取引のない高さは、transactionsHashが空を示すことを確認できれば保証を必要としない。成立しない高さは理由とともに欠損または矛盾として渡す。M01〜M12の採否には、この保証を使わない。

### 5.9 アカウント状態と状態証明

M13の候補の絞り込みには、MongoDB accountsの現在状態をアドレス指定で最大100件ずつ取得する。この値は証明されていないため、絞り込み以外に使わない。

起点には次の三つを組で取得する。

1. アカウント状態の全項目: address、addressHeight、publicKey、publicKeyHeight、accountType、supplementalPublicKeys（linked、node、vrf、voting.publicKeysのpublicKey/startEpoch/endEpoch）、importances（value、height）、activityBuckets（startHeight、totalFeesPaid、beneficiaryCount、rawScore）、mosaics（id、amount）。配列の順序を保持する。
2. REST `/accounts/{address}/merkle` のraw（Merkle経路）。解析済みのtreeは使わない。
3. 起点候補のブロックのヘッダ全項目とstateHashSubCacheMerkleRoots。

取得は1アカウントずつ、1、2の順に行う。経路の根が、直近10ブロックのいずれかのルート一覧の先頭と一致する高さを起点高Hとする。一致する高がない、または状態のhashが葉と一致しない場合は、取得中にブロックが進んだものとして組の全体を取り直す（最大3回）。成立しなければ`state_proof_unmatched`とし、起点にしない。

照合そのものはパッケージの検査層が行う。Reportは入力を欠かずに渡し、結果を保存する。起点の3項目は、証明で採用ブロックに結び付くため、主ノードのほか選出済みの公開RESTからも取得できる。起点として使うのは、Hが採用境界P以下になり、そのhashが採用済みの連続に含まれることを確認した後とする。取得時にPより上であれば、3項目を保存して次回以降の実行で確認する。

## 6. STEP 1-5 REST・Nodewatch取得仕様（確定）

2026-12-02: 基本設計4、5.2、5.5、7.1、7.2およびM05/M11を具体化する通常の詳細設計判断。旧http_reads.py、rest_normalization.py、nodewatch_normalization.py、profile_data/symbol-rest.json、profile_data/nodewatch.json、旧P0-03/06の記録を参照。追加の実機検証は行わない。旧Nodewatchプロファイルのruntime_enabled=false等の旧工程状態は現行設計の採否を拘束しない。

### 6.1 HTTP共通取得契約

RESTの接続先は3.8で選出したノードのoriginに限り、管理者が設定したものと自動探索したものを区別する。自動探索したoriginには6.10を適用する。Nodewatchは6.5の固定originを利用する。GETのみ、固定パスと固定パラメータを使用し、URL・任意クエリを参照CLIから受け付けない。リダイレクト・環境変数によるプロキシ経由の接続を行わない。Nodewatchが返したendpointは、3.8と6.10の確認を通ったものだけを接続先に使う。認証情報・Cookieを公開ノードへ送らない。TLS使用時は証明書検証を必須とする。httpx.Client相当の接続再利用を採用する。明細の取得は同時接続1とし、3.2・3.3の軽量な照合だけは、異なるノードへ各1接続の同時照会を認める。

基本設計7.1に従い接続5秒・読取15秒、初回含め最大3試行、実行全体の開始停止・強制終了予算を維持する。追加の通常設計値として1応答の受信上限16MiB、応答全体の期限30秒（残り実行予算との小さい方）、Nodewatch各一覧の行上限20,000行を設定可能な初期値とする。受信はストリームで上限を検査し、超過時は正常な部分一覧として採用しない。Accept: application/json、Accept-Encoding: identityを使用する。想定外の圧縮、HTTP 200以外、JSONの不正な型・構造、重複キー、非有限数を区別して拒否する。raw responseをログ・永続データに残さない。取得開始/完了UTC時刻、HTTPステータス、必要な取得メタデータ、理由コードのみ保持する。経過時間・予算はmonotonic clockで判定する。

408/425/429/500/502/503/504、接続・一時的な読取失敗は予算内の再試行対象。Retry-After（秒またはHTTP-date）が有効なら待機の下限とし、実行予算に収まらなければ次回へ繰越す。認証失敗、非対応エンドポイント、恒常的な構造不正は無条件に再試行しない。404は対象欠損と操作の非対応を文脈で区別する。ネットワーク単位の失敗とNodewatch各scopeの失敗を隔離し、全データの一括失敗にしない。診断は接続先・資格情報・生応答を露出しない。状態コード・再試行の間隔詳細は1-6/STEP 5で定める。

### 6.2 Symbol RESTの固定操作

旧記録の対応REST 2.5.2/Catapult 1.0.3.11を初期フィールド契約の根拠とする。バージョンの観測と解釈可能性を記録し、未知版であることだけを理由に独立した既知共通項目を一律破棄しない。ただし意味が保証できない固有項目は未確認とする。REST版の確認不能は独立した診断値とし、世代・ハッシュの照合を省略しない。

| 固定GET | 正規化フィールド | 取得タイミング |
| --- | --- | --- |
| /chain/info | height、latestFinalizedBlock.height/hash/finalizationEpoch/finalizationPoint | 各収集開始（H/F固定）、必要な終了時再確認 |
| /node/info | networkIdentifier、networkGenerationHashSeed、version、publicKey、nodePublicKey | 各収集開始・終了時の世代照合 |
| /chain/info（追加項目） | scoreHigh、scoreLow（U64の十進文字列） | 同上。3.3の比較に使う |
| /network/properties | 6.3の項目 | 24時間ごと（最終確認成功から）、初回・変更等の6.3.1の条件成立時 |
| /blocks/{height} | meta.hashと、4.2のヘッダ全項目・件数・手数料・stateHashSubCacheMerkleRoots | 3.2〜3.4の照合、3.11の補完、5.9の起点 |
| /mosaics/{mosaicId} | mosaic.id/divisibility/startHeight（適用根拠）、必要時duration | 世代登録・通貨設定変化・根拠不足時 |
| /node/health | status.apiNode/db | 各収集開始、診断用 |
| /transactions/confirmed | height=1高、embedded=true、pageSize=100、pageNumber=1から順に、order=asc。4.3・5.3・5.6・5.8の項目 | 3.11の補完だけ |
| /statements/transaction | height=1高、pageSize=100、pageNumber、order=asc。5.8の項目 | 同上 |
| /statements/resolutions/{address,mosaic} | height=1高、pageSize=100、pageNumber、order=asc。5.8の項目 | 同上 |
| /accounts/{address}、/accounts/{address}/merkle | 5.9の項目 | M13の起点取得 |
| /finalization/proof/epoch/{epoch} | 6.11の項目 | M13のProof取得 |
| /node/server | serverInfo.restVersion | 24時間ごと、初回・変更等の6.3.1の条件成立時、診断用 |

高は正の1..2^63-1の整数または厳密な10進整数文字列、timestampは0..2^63-1のSymbol epoch ms、epoch/point/versionはU32のJSON整数、networkIdentifierはU8、ハッシュ/seedは64桁16進→bytes32。REST versionは文字列、Catapult versionはU32の4バイトを上位から十進のドット区切りに変換する。healthはup/downをboolへ変換し未知値はnullとする。block要求高と返却高・networkの一致を確認する。H/Fの時刻は同一高のハッシュと組にし、観測時刻を付す。RESTのHのブロックはchain/info取得と同時点の原子的スナップショットとはみなさない。Fの時刻は3.2の照合結果と結び付ける。RESTのchain/infoやhealthが正常でもMongoDBの整合性を保証しない。取得した値からネットワーク全体の最新高やノード稼働を断定しない。

ページ取得は、返却件数がpageSize未満になるまで続け、全件の高さが要求と一致することを確認する。解決Statementはheightを必ず指定する（fromHeight/toHeightは無視され全履歴が返る）。/finalization/proof/height/{height}は使わない。

/network/fees/transaction、ノードピア一覧、アカウント一覧の検索・全モザイク一覧等は初期定型取得に含めない。手数料はMongoDBから算出し、原因調査等は利用側に委ねる。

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
| chain.maxTransactionsPerBlock | U32の正整数。適用高・設定版とともに保存。M03容量使用率用（2026-12-02追加） |
| network.nemesisSignerPublicKey | bytes32。残高復元用 |
| chain.harvestingMosaicId | U64の非ゼロ実MosaicId。M13・残高復元用 |
| chain.enableVerifiableState | bool。同上 |
| chain.importanceGrouping、chain.votingSetGrouping | U64の正整数。M13用 |
| chain.minVoterBalance、chain.maxMosaicAtomicUnits | U64、最小単位。M13・残高復元用 |
| fork_heights.* | 項目名ごとのU64の列（1項目に複数の高さがあり得る）。応答にある全項目を、未知の名前も含めて保持する。残高復元の対応範囲の判定用 |

M13・残高復元用の項目は、M13が有効なときだけ必須とする。欠損・不正・未知の項目があっても、M01〜M12の設定確認の成否を変えない。finalization設定（Size、Threshold、除外条件）はこの応答に含まれないため、管理者の登録（運用設計4.5）から得る。

設定文字列は対応版の秒接尾辞s、十進/16進と正しいアポストロフィ桁区切りを項目ごとに解釈する。空欄、float、未知単位・表現を0に補正しない。ネットワーク識別情報の欠損・矛盾は3.2の世代照合失敗として処理する。その他の設定項目が不明な場合は項目別にnullと理由を付し、登録世代が確認できる部分設定を候補として保存できる型とする。設定項目の値確認・対象高への適用確認は別に記録し、既知の項目を一括して破棄しない。保存設計3.1のNULL・品質・適用範囲の契約に従う。epochAdjustmentは同じnemesis/seedで確認した世代の起点情報として扱う。変更・不一致を通常の設定更新として無断採用しない。

divisibilityは /mosaics/{mosaicId} のmosaic.idが設定currencyMosaicIdに一致すること、mosaic.divisibilityが対応プロトコル範囲内（0..6）、mosaic.startHeightが有効な場合はその根拠を確認する。IDは16桁の大文字16進をパスに使用し、ユーザー入力URLは使用しない。取得できない場合は過去に確認済みの同じ世代・同じ通貨の定義または管理者が登録した適用根拠を利用できる。未確認の6桁固定値で代用しない。現在のMosaic定義は当該定義の開始高・有効期間の根拠がある範囲のみ適用し、別世代・別の定義期間には流用しない。根拠が不足しても原子単位の整数値は保持し、表示換算を未確認にする。currencyMosaicId自体が未確認ならXYM識別依存指標も未確認とする。

世代登録時に設定値・出典・確認時刻・適用開始高/終了高（未確認ならnull）を記録する。同一設定内容・適用根拠であれば版を増やさない。通貨・Receipt設定等の過去への適用は世代の設定資料・管理者登録の根拠による。取得時点の値だけで過去の適用境界を推測しない。enableVerifiableReceiptsは検証設定の根拠であり、trueだけでStatementの存在・完全性を保証しない。5.2のcount照合・5.5の生成規則と合わせて判定する。設定履歴の保存形式はSTEP 3で決める。

### 6.3.1 設定確認の周期と保存済み設定の利用（2026-12-02ユーザー承認）

ネットワークプロパティはチェーン状態の観測とは別周期で取得する。/network/properties と /node/server はネットワークごとに最終確認成功から24時間経過した最初の収集実行で再取得する（設定可能な初期値）。専用常駐処理・別timerは追加せず、既存の収集実行で期限と変更条件を判定する。/chain/info、/node/info、/node/health、必要な /blocks/{height} は6.2および3.2/3.4のとおり。/node/info の識別子・seed・Catapult version、nemesis・確定アンカー等の照合は毎回維持する。設定確認周期の変更で世代照合の保証を弱めない。

次の条件では24時間を待たず設定を再取得する。

- 初回起動（当該世代・接続設定に確認済み設定がない場合）、世代登録時。
- /node/info でCatapult versionの変更を検出した場合。
- 管理者の接続先設定変更、明示的な設定再取得要求。
- 保存済み設定と取得結果の矛盾、適用根拠の不足が発見された場合（原因が設定再取得で確認可能なとき）。
- /node/server の定期確認でREST版変更を検出した場合も、必要な設定・取得契約を再確認する。

/mosaics/{mosaicId} は初回の通貨定義確認、通貨設定変更時、根拠不足時に限る。通常の収集ごとに取得しない。

SQLiteに世代別の確認済み設定、設定版、適用範囲と根拠、最終確認成功時刻、最終試行時刻と結果を保持する。接続設定・観測された版との関連を記録する。通常の収集では当該世代に対応する保存済み設定を利用する。同一の正規化設定内容・適用根拠であれば設定版を増やさず、確認成功時刻だけ更新する。現在の観測値を過去の適用範囲に無条件で遡及しない。

再取得失敗時は成功時刻を更新せず、次回の収集実行で再確認対象とする。一部項目だけ取得できた場合は成功した項目と未確認項目を区別して記録し、必要な項目が未確認のままなら確認全体の成功時刻・明示再取得要求を完了扱いにしない。既存の有効な根拠で補える項目および取得条件に該当しない任意項目は、未取得だけを理由に無期限の再試行対象としない。予算内の再試行は6.1に従い、同一実行内で際限なく再取得しない。同一世代の照合が正常で、保存済み設定の適用根拠が有効かつ矛盾がない範囲は利用を継続できる。最終確認時刻・再取得失敗を設定品質として明示する。24時間は再確認の周期であり、確認済み過去設定の有効期限ではない。初回取得不能・世代/接続先/版の変更等で既存設定の適用根拠を確認できない場合、または設定矛盾がある場合は、未確認の範囲の依存指標を保留する。依存しない指標・観測は継続する。世代/確定ハッシュの不一致は従来の停止規則を優先する。実行中に版変更・設定矛盾を検出した場合はその実行に固定した設定を黙って変更せず、影響範囲を記録して再確認する。

変更値は新設定版の候補として保存し、適用高の根拠がない範囲を推定で確定しない。採用済み設定の適用範囲・優先関係は保存設計3.1、設定訂正の入力・承認は運用設計4.3に従う。過去の採用結果は無断で上書きせず、必要に応じて再集計候補とする。設定再取得に成功しても、過去の適用根拠が確認できない指標を完全に昇格させない。設定履歴の物理スキーマはSTEP 3、期限・明示再取得・再試行の運用はSTEP 5へ引き継ぐ。

### 6.4 チェーン状態の観測（M05）

観測はノードごとに記録する。M05の系列は主ノードの報告値から作り、照合ノードの観測は照合の根拠として別に保存する。主ノードが使えない実行では、公開RESTの観測を別系列とし、主ノードの系列につなげない（統計設計5.2）。

各実行でchain/infoの応答完了時刻を観測基準とし、H/F/epoch/point/hash、対応するH/Fの時刻、各照合結果を別フィールドとして保持する。H-F、H時刻-F時刻、観測UTC時刻-F時刻の計算入力を区別する。観測から観測へのFの差と停滞の観測時間を得られるようにする。欠測を補間せず、停滞の正確な開始/終了時刻を断定しない。集計方法はSTEP 2で決める。

保存済み確定ハッシュ不一致・世代不一致による停止中も、取得できるchain/info等を観測として保持する。登録世代との対応が確認できない観測を当該世代の確認済み確定アンカーや統計に昇格しない。M05のオンチェーン確定軸は対象外（snapshot）とし、観測中のFが示す確定性とスナップショットの品質を区別する。

### 6.5 Nodewatchの固定操作（M11）

根拠は旧P0-06の公式OpenAPI 3.0.3 / info.version 1.0.0の取得記録（SHA-256 1d4f07516b49ed13ae951358b82a0c56515420fc6b4f051c1d105936c1dbbfb4）と旧実装。[公開OpenAPI](https://nodewatch.symbol.tools/static/openapi/openapi.yaml) は参考。実稼働APIへの新たなアクセスはしない。

| ネットワーク | origin |
| --- | --- |
| Mainnet | https://nodewatch.symbol.tools |
| Testnet | https://nodewatch.symbol.tools/testnet |

各originから GET /api/symbol/nodes/api と GET /api/symbol/nodes/peer を順次呼び出す。共通queryは only_ssl=false、limit=0、order省略。limit=0は提供元契約の全件要求であり、ネットワーク全体の網羅性を保証しない。ページングは初期対応しない。/api/symbol/height と /api/symbol/nodes/count の提供元集計値は定型収集対象外。M11の観測のために個別ノードへアクセスせず、DNSによる重複判定・現在値による過去観測補完も行わない。照合ノードの候補としての利用は3.8に従い、M11の値に影響させない。

Nodewatch収集周期は独立の設定で初期30分とする。各scopeの取得開始/完了時刻を保存し、同一収集グループIDで関連付ける。二つのHTTP応答を同一瞬間の原子的観測とみなさない。片方が失敗した場合、成功したscopeの観測だけ保存し、結合結果は部分または利用不能とする。前回成功したscopeを今回の観測へ混ぜない。空の正常応答は当該scopeの観測行数0であり、全ノード数0ではない。

### 6.6 Nodewatchフィールド

| 取得フィールド | 正規化値・用途 |
| --- | --- |
| mainPublicKey | bytes32またはnull、診断用の鍵集合 |
| nodePublicKey | bytes32またはnull、診断用の鍵集合 |
| endpoint | HTTP(S) URI文字列またはnull、観測レコードの区別に利用。照合ノードの候補には3.8・6.10の確認後だけ使う |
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

### 6.10 自動探索した接続先の安全性

自動探索したorigin（discovered）には、管理者設定の接続と別のHTTPクライアントを使い、次を常に適用する。

| 段階 | 規則 |
| --- | --- |
| 形式 | schemeはhttp/https。userinfo・query・fragment・ルート以外のpathを拒否。portは80・443・3000・3001だけ。ホスト名はASCIIの253文字以内で、末尾のドットや単一ラベルを拒否 |
| 名前解決 | 自前で解決し、得られた全アドレスを検査する。1件でも不許可のアドレスがあれば接続しない |
| 不許可のアドレス | グローバルに到達可能でないもの（ループバック、プライベート、リンクローカル、共有アドレス、予約、文書用、マルチキャスト、未指定）。IPv4射影・NAT64・6to4・Teredoは、埋め込まれたIPv4も検査する。IPアドレス表記のホストも同じ検査をする |
| 接続 | 検査したアドレスへ直接接続し、HostとTLSのSNI・証明書検証には元のホスト名を使う。接続後に相手アドレスが検査済みのものと一致することを確認する |
| 再接続 | 新しい接続のたびに名前解決と検査をやり直す。過去の合格を流用しない |
| 要求 | 6.2の固定操作だけ。パスの変数は型検証済みの整数・hash・アドレスから組み立てる。リダイレクト応答は失敗とする |
| 応答 | 照合・適格確認の操作は1応答1MiB、補完の明細は6.1の上限。文字列はデータとして扱い、制御文字を拒否する |
| 記録 | originやアドレスを、参照結果・ログ・例外文に出さない。node_refと理由コードだけを出す |

httpで接続した相手の応答は、経路上で書き換えられ得る。照合に使えるが、TLSを使わなかったことを根拠に残し、同時に選ぶ2台がともにhttpになる場合は採用境界を決めず候補として扱う。

検証条件: 上表の各拒否条件、検査後に名前解決の結果が変わる場合、許可・不許可のアドレスが混在する場合、リダイレクトを返す場合に、不許可の接続が発生しないこと。管理者設定の非公開アドレスには接続できること。

### 6.11 Finalization Proof（M13）

GET /finalization/proof/epoch/{epoch} を使う。epochは正のU32。応答を次のとおり正規化し、原順序を保つ。

| 項目 | 型 |
| --- | --- |
| version | U32。既知版は1 |
| finalizationEpoch、finalizationPoint | U32 |
| height、hash | 正の高、bytes32 |
| messageGroups[].stage | U32。0=Prevote、1=Precommit。それ以外は値のまま残し、評価に使わない |
| messageGroups[].height、hashes[] | 先頭hashの高、bytes32の配列。i番目のhashの高はheight+i |
| messageGroups[].signatures[].root / bottom | parentPublicKey（bytes32）、signature（bytes64） |

- 返却されたepochが要求と異なる場合は`invalid_response`とする。404は当該Epochの未収録・未保持とし、通信失敗と区別する。
- 上限（設定可能な初期値）は1応答4MiB、groups 1,000、署名合計20,000、hash合計20,000とし、超過時は部分値を採用しない。
- 取得元は主ノードのRESTを優先し、失敗時は選出済みの公開RESTで補完できる。取得元のnode_refを記録し、異なるノードのProofを一つに合成しない。
- 構造の検証、採用、評価は[M13詳細設計](07-voting-finalization.md)に従う。

## 7. STEP 1-6 型変換・取得品質・異常データ（確定）

2026-12-02: 1-1〜1-5の取得契約を統一する通常の詳細設計判断。基本設計8.1/8.2、参照契約設計3.1、統計指標設計の整数精度・品質規則を優先する。旧mongo_normalization.py、rest_normalization.py、nodewatch_normalization.pyの型変換処理を流用候補とするが、一律例外でチャンク全体を破棄する旧挙動は現行の指標別品質契約に合わせる。

### 7.1 型と変換規則

Python内部では整数をint、バイナリをbytes、真偽値をbool、不明値をNoneとして表す。取得元の接続オブジェクト・BSON ObjectId・未加工JSON/BSONを統計層へ渡さない。boolを整数として受け付けない。整数の演算は任意精度とし、64bit超の集計値を切り捨てない。

| フィールド分類 | 入力と範囲 |
| --- | --- |
| height、meta.height、statement.height | BSON long / RESTの厳密整数。1..2^63-1 |
| Symbol timestamp | BSON long / RESTの厳密整数。0..2^63-1 |
| timestamp_utc_ms | epoch秒×1000＋Symbol timestamp。非負、対応するUTC暦日時で表現可能な範囲。適用epoch未確認時はnullと理由を保持し原時刻から推測しない |
| difficulty、amount、totalFee、maxFee、mosaicId、namespaceId、duration、delta | 該当するBSON longの符号なし64bit復元。0..2^64-1、項目固有制約を追加 |
| feeMultiplier、epoch、point、Receipt Source、nonce | 該当するBSON intの符号なし32bit復元。0..2^32-1 |
| size、meta.index、各文書count | BSON intの非負符号付き範囲。sizeは正 |
| network、取引version | BSON intでU8範囲。取引versionは正、networkは対象ネットワーク一致 |
| block/transaction/receipt type | BSON intでU16範囲。未知コードは共通件数の対象に残し得る |
| flags、action、registrationType等 | 取得フィールドごとの対応版の列挙・範囲 |
| ハッシュ、seed、公開鍵 | generic binary subtype 0の32バイト、またはREST/Nodewatchの64桁16進 |
| Address、UnresolvedAddress | generic binary subtype 0の24バイト。意味上の区別は5.4 |
| ObjectId | PyMongoのObjectIdのみ。取得層内の一時結合に限定 |

BSON int64はPyMongoのInt64、int32は厳密なintとして区別し、元の符号付き幅を検査する。符号なし対象に限り、負の値vを v+2^bits へ変換する。高さ・時刻・件数等にこの変換を適用しない。浮動小数・数値文字列をBSON整数として許容しない。generic binaryのPyMongo bytes表現とsubtype 0のBinary表現を許可し、他subtype・不正長は拒否する。配列/文書は対象構造に従って個別に検査する。

REST U64項目は厳密なJSON整数またはASCII十進数字1〜20桁（対象項目のみ）。U32/列挙はJSON整数。設定の十進文字列は1〜20桁、または1〜3桁＋3桁区切りのアポストロフィ（合計20桁以内）、16進文字列は0x＋1〜16桁、または1〜4桁＋4桁区切りのアポストロフィ（合計16桁以内）。秒表現は十進＋s。項目ごとの上限と符号なし・正値制約を検査する。符号・空白・指数・小数・区切り誤りは暗黙補正しない。boolはJSON boolまたは6.3の明示文字列のみ。Nodewatchの高さ・rolesはJSON整数のみ。既知のNodewatch版文字列・endpointは最大2048文字、制御文字を含まない文字列とする。URIはHTTP(S)、ホストあり、有効なポート、資格情報なしを要求し、アクセスは行わない。

UTCの実行・取得時刻はtimezone-awareな時刻から整数ミリ秒へ変換し、実行時間の測定はmonotonicで行う。秒→ms変換や数値解析にfloatを介さない。精度・丸め・JSON表現の契約はSTEP 2/4で決める。

実アドレスのチェックサム、ネットワーク、Aliasの識別・解決は5.4を適用する。meta.addressesは対象版TransactionMapperのUnresolvedAddressSetに対応する24バイト識別子集合として扱い、既存指標互換のため値を自動解決しない。有効な実アドレスと有効なAlias表現を区別し、無効な値・欠損を正常な空集合に変換しない。監視アドレスとの関連件数は既存のトップレベル集合との一致であり、実入出金とは独立する。重複集合要素は1識別子として扱い診断する。未知の識別子表現は当該集合指標を未確認にする。

### 7.2 共通状態の機械可読名

参照契約設計3.1の5軸を以下の固定語彙で表す。最初の4軸は取得・データ・集計状態、最後の軸は参照層の処理結果であり、取得関数が問い合わせ結果を決めない。

| 軸 | フィールド名 | 値（日本語対応） |
| --- | --- | --- |
| 取得 | acquisition | acquired=取得済み、not_acquired=未取得、failed=取得失敗、out_of_retention=保持範囲外 |
| 完全性 | completeness | complete=完全、partial=部分、gap=欠損、mismatch=検証不一致、not_computable=算出不能、unverified=未確認 |
| 確定 | finality | finalized=確定、provisional=暫定、revoked=取消（置き換え）、not_applicable=対象外（スナップショット） |
| 鮮度 | freshness | normal=通常、delayed=遅延、unknown=不明 |
| 問い合わせ結果 | outcome | success=成功、partial_result=部分結果、no_matches=該当0件、unknown_metric=未定義指標、unsupported_condition=非対応条件、out_of_retention=保持範囲外、not_acquired=未取得、invalid_input=不正入力、temporarily_unavailable=一時的に利用不能、failed=失敗 |

取得対象が複数の範囲・データ種別で異なる状態を持つ場合は個別範囲の状態を保持する。acquiredは取得の成功を表すだけで、完全・確定・最新を保証しない。失敗した操作から受信途中のデータは完全な取得成功としない。独立して完了した操作は別のacquiredとして保持できる。out_of_retentionはSTEP 3/4の実際の保持状態から決定し、元DBの応答失敗を保持範囲外とみなさない。

完全性は指標・対象範囲に依存する。completeは要求された入力と照合が揃った場合、partialは有効部分を提供できるが不足がある場合、gapは必要なデータの欠損、mismatchは要求される照合が矛盾、not_computableは定義上または入力不足により算出不能、unverifiedは値を得ても必要な根拠を確認できない場合。異常の種類と有効部分の有無を理由・coverageで別に保持する。複数条件が重なる場合は、出力の根拠そのものに不一致があるならmismatch、根拠のある有効部分だけを提供できるならpartial、必要入力がなく欠損ならgap、入力はあるが定義上算出不能ならnot_computable、入力の意味・網羅性が未確認ならunverifiedを基本とする。集約時の指標別適用はSTEP 2で具体化する。Nodewatchの網羅性・元鮮度が不明な場合にcompleteを付与しない。

finalizedはF以下という条件だけで付与せず、世代・ハッシュ・対象入力の確認と採用済み確定結果を必要とする。欠損は確定対象範囲の欠損として記録し、値の確定済み状態とは区別する。まだ結果が存在しない内部状態ではfinalityをnullとし、requested_finality/対象境界を別に保持する。取消は旧版の状態遷移であり、新規取得失敗を意味しない。M05/M11スナップショットはnot_applicable。公開結果でのnullと対象範囲の表現はSTEP 4で定める。

### 7.3 理由コードと異常の局所化

理由コードはlower_snake_caseの固定文字列とし、未知コードを正常として扱わない。取得層は自由文を機械判定に使わせず、必要な位置・種別・件数を付したIssueを返す。初期の共通コードは次の通り。詳細コードの追加は互換性を維持し、意味を変更する場合は契約版を更新する。

| 分類 | 初期コード |
| --- | --- |
| 接続・取得失敗 | connection_failed, authentication_failed, timeout, http_error, rate_limited, invalid_response, source_missing, unsupported_operation |
| 取得制約 | index_unavailable, index_incompatible, row_limit_exceeded, byte_limit_exceeded, element_limit_exceeded, budget_exhausted, deferred |
| 型・構造 | field_missing, field_null, invalid_type, invalid_range, invalid_binary, invalid_address, invalid_structure, duplicate_record, duplicate_index, unsupported_version, unknown_type, unknown_role_bits |
| チェーン整合性 | identity_evidence_missing, network_mismatch, generation_mismatch, seed_mismatch, finalized_evidence_missing, finalized_hash_mismatch, finalization_regressed, anchor_evidence_missing, block_missing, block_link_mismatch, block_hash_changed, timestamp_order_mismatch |
| 依存データ | transaction_count_mismatch, aggregate_parent_mismatch, fee_mismatch, statement_count_missing, statement_count_mismatch, receipt_mismatch, resolution_missing, resolution_ambiguous, settings_unverified, settings_mismatch |
| ノード選出・照合 | node_unavailable, node_sync_lag, node_excluded, node_disagreement, cross_check_missing, single_node_only, operator_shared_suspected, endpoint_rejected, header_hash_mismatch, header_unverified, same_hash_conflict, transactions_hash_mismatch, receipts_hash_mismatch, rest_supplement_unsupported |
| M13・残高復元 | state_proof_unmatched, content_assurance_missing, source_not_registered, proof_not_available, proof_structure_invalid |
| 観測品質 | coverage_unverified, source_observation_time_unknown, source_freshness_unknown, chain_identity_unverified, scope_missing, invalid_node_height |
| 鮮度 | collection_delay, source_delay, awaiting_finalization |

Issueはcode、source（mongo/rest/nodewatch）、node_ref（該当する場合）、operation/data_kind、network、generation_id（確認できた場合）、対象高/範囲またはsnapshot/scope、field（固定フィールドパス）、対象識別子（安全な正規化済み根拠がある場合）、affected_count、severity、dispositionを持つ。severityはdiagnostic/warning/error、dispositionはcontinue/defer/discard/stop_network。生値・接続情報・メッセージ内容・秘密情報を含めない。理由の深刻度だけで停止判断しない。コードと対象範囲・照合段階から1-2の規則を適用する。

| 異常 | 処理単位 |
| --- | --- |
| optionalフィールドの欠損 | 依存指標のみ。未使用フィールドは品質低下の根拠にしない |
| 金額・時刻・鍵・Alias等の不正 | 当該値と依存指標。識別可能な他データは継続 |
| 取引親子・件数・Receipt照合不一致 | 当該ブロックと依存する指標。取得元の矛盾を隠さない |
| ブロック高/ハッシュ/世代を特定不能 | 当該レコードの採用不可、連続性の欠損を記録 |
| 暫定ハッシュ変化 | 該当チャンク再取得、旧暫定の取消判断は3.5 |
| 登録済み世代・保存済み確定ハッシュ不一致 | 該当ネットワークのオンチェーン処理停止（公開RESTの候補だけの不一致は候補の除外。3.2） |
| 同一hashの項目・明細の矛盾、時刻順の逆転 | 矛盾を登録し、影響範囲だけを不一致とする（3.9・3.10） |
| 2台目の照合が得られない | 候補として保存し、採用を保留。既存の採用値は維持 |
| 確定アンカーの根拠不足 | 当該実行のオンチェーン処理保留、保存済み確定値維持 |
| 報告された確定高の後退 | 3.3に従いF=Aで継続できる場合は継続し、診断を記録 |
| Nodewatchの一部不正行・scope失敗 | 行・フィールド・scope別に品質を付与。他取得元を止めない |

異常値を0に置換しない。欠損と仕様で省略可能な空値を区別する（例: 既知版Transferのmessage省略は5.3に従う）。未知種別・未知versionでも共通構造と意味が確認できる件数は保持可能だが、未知の固有bodyを既知版と同一視しない。未知の追加フィールドは使用しない。未取得・不正な型はnullと理由を返し、フィールドごとに有効性を保持する。

### 7.4 鮮度

データの収集鮮度と元データの鮮度を別々に保持する。基本設計5.5の初期値は暫定45分、確定30分窓終端75分、ノード観測45分。閾値を超えた場合をdelayed、判定根拠がない場合をunknownとする。通常は閾値内と確認できた範囲に限る。最新参照の判定は参照時刻に行い、過去期間の古さそのものを収集障害としない。収集遅延、元データ遅延、確定待ちは独立した理由として複数付与可能。取得日時を元の観測日時として代用しない。新しい正常取得がなければ前回成功時刻を更新しない。鮮度判定に必要な境界・時刻・設定値を統計/参照層に渡す。判定の実行タイミングとAPI表現はSTEP 2/4/5へ引き継ぐ。

### 7.5 統計処理への引継ぎ契約

取得層は各固定操作の型付き結果と品質を返す。実行・対象範囲・データ種別を明示する。以下は内部論理名でありSQLiteテーブル・公開JSON Schemaそのものではない。

| 要素 | 主なフィールド |
| --- | --- |
| RunContext | run_id, network_identifier, generation_id, identity_status, settings_version, started_at_ms, H/F/P, H/F hashes・時刻, verified_anchor, boundary_nodes（node_ref）, boundary_status（adopted/held/single_node） |
| AcquisitionResult | run_id, source, operation, requested_range/scope, acquisition, requested_finality, started_at_ms, finished_at_ms, source_observed_at_ms, source_freshness, records, coverage, issues |
| Coverage | data_kind（blocks/transactions/statements/key_links/balance_details）, requested_height_ranges, received_height_ranges, validated_height_ranges, missing_height_ranges, mismatched_height_ranges, expected_count, received_count, valid_count, invalid_count, count_verified, continuity_verified |
| TypedRecord | generation_id, block identityまたはsnapshot identity, 固有の正規化値、field_issues、source evidence |
| CrossCheckResult | node_ref, height, block_hash, compared_fields, result（match/mismatch/evidence_missing）, checked_at_ms |
| Contradiction | kind（3.10）, generation_id, heights, block_hash, field_group, sides（値・node_ref・観測時刻）, affected_scope |
| ContentAssurance | height, block_hash, 5.8の四条件の結果, source_registration_id |
| Issue | 7.3の固定コード・適用対象・件数・処置 |

高さ範囲は両端を含む整数区間の正規化リストとする。未確認のexpected_count等はnull、正常な0件は0。received/validated/集計採用の各範囲を同一視しない。countはdata_kind・対象範囲ごとに意味を明示する。連続性・件数照合が適用外または根拠不足の場合はnullで理由を記録する。Nodewatchは高さ範囲の代わりにsnapshot/scope・行数・有効/不正件数を持つ。field_issuesは必要な欠損・矛盾だけを疎に記録し、全フィールドに同じ品質構造を複製する必要はない。

統計層は型付きレコードとcoverageから指標ごとの必要入力・母数・品質を判定する。取得層が平均・中央値・期間比較・イベント優先度等を算出しない。欠損を飛び越えた範囲の保存と連続カーソルの進捗は分離し、保存・採用改訂・進捗更新の原子性はSTEP 3で定める。公開CLIのoutcome、参照ID、エラー形式はSTEP 4で具体化する。再試行・収集停止・再開はSTEP 5の責務。

### 7.6 STEP 1の完了と残る限定確認

1-1〜1-6の取得・正規化設計は、凍結基本設計、旧実装・資料、対象版ソースで設計できる範囲を定めた。追加Statement索引と実機フィールド、追加RESTモザイク/Receipt設定、過去の設定適用根拠、Nodewatchの網羅性・元観測時刻は現行実機では未確認。これらは取得契約・品質として扱い、情報が実際に必要になった時点で資料から判断不能なものだけ限定確認する。旧Phase 0/1の試験は再開しない。

### 7.7 容量使用率追加に伴う取得契約の追補（2026-12-02）

ユーザー指示（基本設計8.5）によりChainSettingsにmax_transactions_per_blockを追加する。/network/propertiesのchain.maxTransactionsPerBlockを6.3/7.1の十進設定文字列規則で正のU32へ正規化し、設定版・適用高の根拠とともに保持する。旧P0-03記録の2026-11-28時点では両ネットワーク6,000だが固定値としない。現在取得した値だけで過去の適用範囲を断定せず、世代設定資料・確認済み設定履歴等から適用範囲を特定する。適用根拠不足なら容量指標のみsettings_unverifiedとする。BlockRecordのtype、meta.totalTransactionsCount、取引の親子・件数照合は既存取得を利用する。対象版プラグインのDeepCountが確認できない場合は容量用の計数を未確認とする。追加のMongoDB問い合わせ・実機検証は不要。6.3.1の独立した設定再確認周期で設定を確認する。保持中のブロック明細には検証済み容量計数、適用上限・設定版・品質（または同等の再現可能な根拠）を残し、取引明細削除後も容量指標を再計算できるようSTEP 3に引き継ぐ。

### 7.8 変更記録

| 日付 | 内容 |
| --- | --- |
| 2026-12-02 | 初版の確定、容量使用率の取得契約（7.7）の追加 |
| 2026-12-29 | 再確定した基本設計4.2〜4.4、5.3、7.2、7.4、8.7、10.5.4・10.9に合わせて改訂。3章を2ノード照合・採用境界・ノード選出・時刻順・矛盾・補完へ再構成し、4.2・4.3・5.8・5.9・6.10・6.11の取得項目を追加した。既存指標の取得項目の意味、取得上限、型変換規則は変えていない |
