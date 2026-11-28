# P0-08 — 統合評価・Phase 1移行判定

- 調査日: 2026-11-28
- 状態: Phase 0主要調査完了 / Phase 1の基盤実装へ条件付き移行可
- 正本: [基本設計](../basic-design.md) 2-12、3、9、10、11、12、13
- [調査計画](../phase-0-investigation-plan.md) 6節の完了ゲートに基づく。
- 本記録は対応プロファイル候補・実機調査の判定であり、本体の実装済み・正式対応・本番運用許可を意味しない。

## 1. 証拠と調査判定

| ID | 調査記録 | 判定・制約 |
|---|---|---|
| P0-01 | [環境・接続](p0-01-environment.md) | 両系統の限定読取成功。実行配置・認証設定自体・長期同期監視は未確認 |
| P0-02 | [MongoDB構造](p0-02-mongodb-schema.md) | 主要3コレクションのBSON・23索引・代表queryPlanner確認。全履歴互換ではない |
| P0-03 | [REST・識別](p0-03-rest-chain-identity.md) | 両系統のSeed/Nemesis/確定境界照合、設定・補助GET成功。過去適用設定と独立Seed確認は残る |
| P0-04 | [プロトコル](p0-04-protocol.md) | 代表通常/Importance、単独/Complete/Bonded/Embedded、Cosignature、サイズ・件数・手数料照合。未知版・符号境界・全タイプ未検証 |
| P0-05 | [期間・確定](p0-05-period-finalization.md) | JST週次・半開区間・空期間・模擬確定延期を確認。歴史設定・実障害・履歴中間の完全性は残る |
| P0-06 | [NodeWatch](p0-06-nodewatch.md) | 両系統の一覧/API契約と実応答確認。鮮度・全ロール網羅性・識別・異常値・空履歴に制約 |
| P0-07 | [差分・性能](p0-07-delta-performance.md) | 両系統の限定100/500/2000 Height、10/30分、分割一致、実確定空/非空差分、最終状態確認。取得中ピーク・実カーソル・永続化は残る |

P0-07最終記録: `bdaa89ee617b8edbb6b2804c84186b801b9b3eb2`。実機データの取得と、対象版ソースの確認、模擬上限での試験を独立した証拠として扱う。コード/データの全履歴、すべてのプロトコル版、暗号学的正当性は保証しない。

## 2. 対応プロファイル候補（実行時にはまだ登録・許可しない）

初期は共通のMongoDB/REST正規化候補を両ネットワークで利用し、ネットワーク設定・Chain ID・接続・世代は独立させる。ここで記録する候補IDは詳細設計用の名称であり、正式profile_version/model_versionと実行可能なJSONはPhase 1で契約・テストとともに作成する。版の一致だけで自動対応・世代登録しない。

| 項目 | Mainnet | Testnet |
|---|---|---|
| Network Identifier | 104 | 152 |
| epochAdjustment（取得時点、秒） | 1615853185 | 1667250467 |
| 通貨Mosaic ID（取得時点） | 0x6BED913FA20223F8 | 0x72C0212E67A08BCE |
| importanceGrouping / votingSetGrouping（取得時点） | 720 / 1440 | 180 / 720 |
| 目標間隔 / 最大Tx計数（取得時点） | 30秒 / 6000 | 30秒 / 6000 |
| Catapult報告版 / コンテナタグ | 1.0.3.11相当 / gcc-1.0.3.11 | 同左 |
| MongoDB / REST | 7.0.45 / 2.5.2 | 同左 |

実機は同居ホストUbuntu 26.04、8 vCPU、RAM23 GiB、Python3.14.4、mise導入済み、uv未導入。基本設計のUbuntu24.04系・Python3.12系基準候補は変更しない。実機との差を互換性試験に反映する。実接続先・資格情報・Chain ID/Fingerprintの実値は公開プロファイルに埋め込まない。ネットワークごとの設定値と過去適用根拠を混同しない。デプロイ済みイメージのdigestとソースcommitの同一性は未証明。

### 2-1. MongoDB候補 `mongodb-catapult-1.0.3.11-mongo7`

- DB `catapult`、主要3コレクション `blocks`、`transactions`、`finalizedBlocks` の固定型付き読取アダプター。既存索引 `block.height_-1`、`meta.height_-1`、`block.timestamp_-1`、`block.finalizationEpoch_-1_block.finalizationPoint_-1` 等を使用。具体的な索引名・キー順はP0-02の実測記録を正とする。確定Height索引は非一意、epoch/point組は一意。計画の想定外・欠損・不一致で停止し、索引変更なし。
- blocks: block.height/timestamp/difficulty はBSON long、feeMultiplier/size/type/network/version はint、signerPublicKey/previousBlockHash とmeta.hashは32バイト、beneficiaryAddressは24バイト。meta.transactionsCount/totalTransactionsCount はint、totalFeeはlong。Importance固有4項目を型別に検証し通常ブロックと混同しない。
- transactions: _id ObjectId、meta.height long、meta.index int、transaction.type/version/network int、signerPublicKey 32バイト。トップレベルはmeta.hash、size int、maxFee long。Embeddedはmeta.aggregateId ObjectId・meta.aggregateHashで親と照合、独立hash/size/maxFeeを要求しない。Aggregate cosignaturesの配列（空可）と署名公開鍵を検証。親子は同一チャンク内で結合しN+1取得なし。
- finalizedBlocks: block.height long、finalizationEpoch/Point int、hash 32バイト（正確なパスはP0-02）。履歴は観測保存記録であり全ラウンドや確定時刻ではない。
- BSON binary subtype/長さ、符号付き幅を検証。符号なし復元はP0-04で型・保存方式を確認したフィールドに限定。Height/timestampのsigned索引境界を超えるケースは非対応として停止。通常/Importance/Embeddedの適用対象外を欠損と混同しない。実装時にversion等を含む正式投影・必須/条件付きフィールド表を固定する。
- P0-04で確認した対象版ソースref `client/catapult/v1.0.3.11`。通常ヘッダ376 bytes、Importanceヘッダ424 bytes（確認対象型）。Tx間8バイトalignment、末尾paddingなし。T=S+A、O=S+E、V=T+E。meta件数T/V、実支払fee=トップレベルサイズ×所属Block Fee Multiplier、合計meta.totalFeeを照合。未知タイプは共通構造・計数が解釈可能な場合だけ計上し、解釈不能なら確定不可。
- 認証なしは同一ホストloopback限定、明示設定・固定読取メソッド・最小OS権限。認証ありは専用読取ユーザー。無資格情報の直接限定読取は両ネットで成功、認証設定自体の独立確認は未実施。DB側書込拒否を保証しない。ReportへDocker/管理権限を付与しない。認証モード・本体配置は実運用前に確認。任意コマンド/書込/索引追加/無認証リモート/自動フォールバック禁止。

### 2-2. Symbol REST候補 `symbol-rest-2.5.2`

必須GET /chain/info、/network/properties、/node/info、/blocks/{height}、補助 /node/health、/node/server、/network/fees/transaction。設定文字列の桁区切り、集合、空、明示0を項目別に検証。補助手数料APIのminとlowestを混同しない（窓・算出根拠未検証）。GET固定・接続先許可リスト・TLS検証、任意URL/自動切替なし。
Chain ID=SHA256(network identifier 1 byte || seed 32 bytes || nemesis hash 32 bytes)。保存済み確定Hashも照合する。診断用Fingerprint=SHA256(chain ID 32 bytes || height unsigned big-endian 8 bytes || block hash 32 bytes)。暗号学的独立検証や認証ではない。新世代登録・切替は管理者の明示承認。チェーン矛盾は中止、確定情報不足は延期。

### 2-3. NodeWatch候補 `nodewatch-openapi-1.0.0-observed`

OpenAPI 3.0.3、API版1.0.0。両系統の固定base（Mainnet https://nodewatch.symbol.tools、Testnet https://nodewatch.symbol.tools/testnet）に /api/symbol/nodes/api と /api/symbol/nodes/peer を使用し、only_ssl=false、limit=0、order省略。個別ノード接続・DNS補完・自前REST peersフォールバックなし。両一覧が空でないとは仮定しない。

- 実測2回ともMainnet API一覧0/Peer一覧196、Testnet API一覧0/Peer一覧12。rolesビット1/2/4で観測行を分類するとMainnet Peer196/API184/Voting27、Testnet 12/12/6。これは取得範囲内の観測行で、物理ノード数/全ネットワーク数ではない。
- mainPublicKey、endpoint、version、height、finalizedHeight等の型/値域を検証。roles、nodePublicKey、restVersion、SSL、health等の欠損と型不適合を区別。実応答で空endpoint、geoLocation null、MainnetのHeight異常2行、キー共有・欠損を観測。厳格な仕様適合を未確認のままcompleteにしない。
- 公開鍵共有は冗長化候補であり異常・除外理由にしない。完全同一観測行のみ重複処理候補とし、異なるendpointの行を公開鍵単独で結合しない。共有グループ・キー欠損・ユニークキー・観測行数は分離。同一main key・異なるIPは注意候補だが明示IP根拠なしで断定しない。提供元識別が不明な継続性は比較不能。
- network identifierと元観測時刻が応答にないため、設定済み取得経路と取得時刻を記録するが独立した世代・鮮度確認にはならない。鮮度不明と確認済みstaleを区別し、指標別partial/unavailable。count履歴は両系統空配列でunavailable（ゼロ件系列ではない）。中央値heightは参考であり確定ゲートに用いない。
- ロール/版の高優先指標は維持し、母集団・有効件数・欠損・観測条件を明示した取得を実装する。全一覧網羅性・安定識別・更新周期・制限が不明な比較は保留。NodeWatch異常のみで正常なオンチェーン統計を拒否しない。

## 3. 指標別の取得可能性・採否

「実装可」は限定実機入力と設計根拠が揃ったことを示し、指標計算・出力・全期間の完全性が検証済みという意味ではない。必須入力不一致は確定拒否。条件付き採用は成立条件を満たす実行だけに適用する。

| 領域 / 優先度 | 根拠・依存 | 判定・残課題 |
|---|---|---|
| ブロック生成 / 必須 | Height、timestamp、直前参照、半開区間 | 実装可。分位点・境界・genesis・全期間検証 |
| Difficulty / 必須 | block.difficulty long、timestamp | 実装可。符号幅、時間加重境界と数値精度の試験 |
| Tx数 / 必須 | meta件数、親子・index、T/O/V | 実装可。TPS/OPS分母、Aggregate分布、未知構造の拒否 |
| Txタイプ / 必須 | 数値type、トップ/Embedded区別 | 実装可。全コード分類マスターを対象版ソースで照合、未知保持 |
| ブロック利用 / 必須 | T、連続Height/timestamp | 実装可。連続空区間の境界、中間統計マージ |
| ハーベスト / 必須 | signerPublicKey、beneficiaryAddress、Height | 入力取得可。genesis除外、主体別集合・集中度・連続性をPhase 3検証。過去キーリンクによるmain account解決は既定延期 |
| 手数料 / 高 | size、Fee Multiplier、meta.totalFee | 実装可。無料Tx、分布・加重平均、通貨表示の検証。現在のREST手数料で過去補完しない |
| アカウント活動 / 高 | top/embedded signer、cosigners | 入力取得可。ネットワーク別アドレス変換・重複排除・頻度/集中度は未実装。受信先alias解決は既定延期 |
| ファイナライズ / 必須 | REST確定上限、DB確定記録、観測時刻 | 実装可。観測値と確定時刻を区別、履歴証明分析は既定将来候補 |
| 接続先・設定 / 必須 | REST GET、設定スナップショット | 実装可。設定有効Heightの根拠と履歴管理を別途検証 |
| NodeWatch / 高 | 2一覧、roles、version | 条件付き利用可。観測範囲/鮮度/識別不明の指標は理由付きpartial/unavailable。高優先範囲を縮小しない |
| 期間比較 / 必須 | 正確な中間状態・定義・世代・履歴 | 設計/実装可、実履歴の比較・13週・再集計は未検証。欠損/非互換を補完しない |
| ブロック容量 / 条件付き | C=V（既知対応plugin）、Height別上限L | 条件付き採用。適用設定根拠のあるHeightのみ算出、Nemesis N/A、未知plugin/上限不明はunavailable |
| シリアライズ済みBlockサイズ / 条件付き | block.size、確認型header・Txサイズ・padding | 条件付き採用。構造とサイズ照合可能な対応型/版のみ、未知構造を推測しない |
| Txタイプ別手数料 / 条件付き | トップレベルtype・size×multiplier・総額照合 | 条件付き採用。Embedded独立fee/恣意的按分なし。型/版・必須照合成功を要求 |

条件付き3領域は限定根拠に基づく採用候補を決定し、実装の適用条件を明示した。過去設定の正確な適用履歴は未取得であり、REST現在値を過去に適用して容量等を算出してはならない。必須/高優先を無断縮小しない。

## 4. 性能評価・初期運用候補

| 限定取得 | Mainnet 全体秒 / Tx文書 | Testnet 全体秒 / Tx文書 |
|---|---|---|
| 10分相当 | 1.215252 / 0 | 1.425904 / 0 |
| 30分相当 | 1.400738 / 2 | 1.322674 / 0 |
| 100 Height | 1.542133 / 18 | 1.481199 / 1 |
| 500 Height | 1.676623 / 22 | 1.398323 / 36 |
| 2000 Height | 1.433212 / 72 | 1.895226 / 42 |
| 実確定非空差分 | 1.894508 / 0（20 Height） | 1.194333 / 0（56 Height） |

2000 Height時のPython最大RSSはMainnet43288/Testnet42652 KiB、子プロセス最大RSS244320/236200 KiB（ツリー合計でない）。最終RAM available10 GiB、DB4.477/4.775 GiB（各7 GiB上限表示）、FS52%、vmstat idle94〜96%/wa0%、両REST up。途中のCPU上昇は最終時点で解消、原因・取得中ピークは不明。単発低Tx密度、キャッシュ/時点非統一、単一mongoshバッチのため本体性能を保証しない。

| 項目 | 初期候補 |
|---|---|
| 通常周期 / NodeWatch周期 | 30分 / 独立30分（10分等へ設定可能） |
| チャンク / cursor batchSize | 2000 Height / 500 |
| Mongo pool / 同時実行 | 2 / 1 |
| チャンク間隔 | 100ms |
| Mongo検索 / HTTP接続・読取 | 30秒 / 5秒・15秒 |
| 再試行 | 初回含め最大3、指数バックオフ・ジッター、予算内 |
| 実行予算 | 30分周期なら20分の例 |
| 同居ホスト | Mainnet/Testnet/バックフィルを共通排他・起動時刻分散する候補 |

Phase 0暫定見送り条件はavailable<4GiB、DB上限比>=85%、データFS空き<10%、継続wa>=10%、再同期/健康異常。既存監視・運用者判断を優先し本番閾値として固定しない。実本体では安全なTx件数・バイト量・カーソル/予算制限を設計する。2000超/全週/全履歴の診断追加、本番timer起動はしない。

## 5. Phase 1 v0.1 移行条件・検証計画

独立して進められる範囲はパッケージ/依存管理、型付きモデル、明示設定、プロファイル契約、読取専用アダプター、Chain ID/確定境界、期間解決、チャンク検証、指標レジストリ、永続カーソル・最小差分集計。以下は作業順の候補で、詳細な受入基準はPhase 1設計で定義する。

| 工程 | 実装・検証 |
|---|---|
| P1-01 | mise/uv/pyproject/lock、Python3.12候補とUbuntu24.04/実機26.04互換性、最小依存、ローカルテスト基盤 |
| P1-02 | 型・正規化・取得元プロファイルの正式化、固定許可リスト、モック/隔離DBで禁止操作・接続違反拒否、秘密非混入 |
| P1-03 | REST/Mongo識別・世代・期間境界、旧確定Hash照合、異常/未知版/未確定のfail-closed、genesis・リセット・型境界テスト |
| P1-04 | PyMongo逐次カーソル・有限取得、Tx構造/数/fee/size、実カーソルと高密度/上限/タイムアウト、分類・指標定義の版管理 |
| P1-05 | SQLiteの世代別チェックポイントと中間集計の同一トランザクション更新、整数精度、ロールバック/強制終了・重複加算防止・排他 |
| P1-06 | 模擬/隔離環境の縦断試験、異なるチャンク幅・起動周期、一括と差分一致、Txあり実確定差分・実確定複数差分の照合、両ネット小範囲実機負荷検証 |

本体による実機読取の開始前に配置・認証モード・既存同期監視・資源基準を明示確認する。認証が不明な接続先・未検証の版/構造は保留。異常や障害の再現は隔離環境を原則とし本番ノードに書込・索引変更・故障注入を行わない。Phase 1完了は模擬と両ネット小範囲の取得→検証→集計→保存、世代分離、読み取り限定、確定拒否、原子性が合格した時点。調査コードをそのまま本番化しない。

### 後続に残す事項

- Phase 1: Python/依存版・認証/配置・独立Seed・版/digest根拠、完全なマッピング/符号境界、実カーソル・Tx含有ライブ差分・異常経路・永続原子性。未知版を許可しない。
- Phase 2〜3: 週全体の連続性・基本統計/表示、正確な分布・分位点・集合・集中度・アドレス変換・NodeWatchの品質/識別/鮮度/制限。容量等の過去設定根拠不明部分は算出不能。NodeWatch過去観測を現在値で復元しない。
- Phase 4〜5: 正確な履歴/中間状態マージ・設定履歴・比較・復旧/バックアップ/復元・有限スケジュール・公開契約、長期実機負荷/ピーク・内部走査量・高Tx密度・容量/週次生成/追いつき実測、運用設定の合意。保持削除・公開範囲・重大な費用変更は別承認。

## 6. 基本設計整合性・最終判定

基本設計13-2のPhase 0ゲートを主要限定調査として満たす。未検証の実装前提は該当する実行・指標・正式プロファイルを保留する。取得元はMongoDB主/REST補助/NodeWatch唯一の一覧、チェーン世代分離、読み取り限定、確定のみ、欠損非補完、ノード優先、有限差分バッチ、独立した外部提供を維持。Codex/MCP/独自常駐/個別ノード探索を導入しない。シノノメエンジン側の接続変更はV3後の別工程。v1.0必須/高優先範囲を縮小しない。

**判定: Phase 0主要調査完了。Phase 1（v0.1 データ取得・集計基盤）の設計・実装へ条件付き移行可。** 本番稼働許可やv0.1完了判定ではない。調査時点の不明事項を上記ゲートと依存指標に引き継ぐ。基本設計本文の改訂・実行可能プロファイル登録・ノード変更・定期実行開始は行っていない。


## 後続方針変更（2026-11-29）

上記のUbuntu 24.04基準候補はPhase 0当時の記録。ユーザー指示によりUbuntu 24.04互換性を受入対象外とし、現行Ubuntu 26.04実機を基準とする。現行仕様は基本設計9-1とPhase 1の記録を参照する。
