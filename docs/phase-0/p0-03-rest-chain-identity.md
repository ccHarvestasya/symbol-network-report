# P0-03 — REST・チェーン識別の検証

- 状態: 両ネットワーク主要調査完了（設定適用履歴・独立Seed照合等は残る）
- 基本設計: [basic-design.md](../basic-design.md) 3-3、3-8、3-9、10-1
- 前段: [P0-02](p0-02-mongodb-schema.md)
- Mainnetは独立して検証する。

## 1. P0-03-1 RESTネットワーク設定の確認

P0-01でchain/info、node/info、node/health、node/serverの初回応答を確認済み。今回network/propertiesの実フィールド・単位とnode/infoのSeedの一致を確認し、確定上限を再取得する。以下は実機のローカルRESTに対する固定GETのみ。環境変数REST_PORTに実際のローカルポートを指定する（Testnetの初回実機確認値を使用）。生応答・鍵・ハッシュ・Seedを公開記録に含めず、設定候補値・一致判定だけを出力する。既定の接続先以外へリダイレクトしない。失敗時は他ノードへ切り替えない。

```bash
REST_PORT=63000 timeout 60s python3 - <<'PY'
import json
import os
import urllib.request

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

port = int(os.environ["REST_PORT"])
if not 1 <= port <= 65535:
    raise ValueError("invalid port")
base = f"http://127.0.0.1:{port}"
opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), NoRedirect()
)

def get(path):
    with opener.open(base + path, timeout=15) as r:
        data = r.read(1048577)
    if len(data) > 1048576:
        raise ValueError("response too large")
    return json.loads(data)

def hex32(value):
    if not isinstance(value, str):
        return None
    try:
        b = bytes.fromhex(value)
    except ValueError:
        return None
    return b if len(b) == 32 else None

info = get("/chain/info")
node = get("/node/info")
props = get("/network/properties")
network = props["network"]
chain = props["chain"]
final = info["latestFinalizedBlock"]
seed1 = hex32(node.get("networkGenerationHashSeed"))
seed2 = hex32(network.get("generationHashSeed"))

print(json.dumps({
    "height": info["height"],
    "finalizedHeight": final["height"],
    "finalizationEpoch": final["finalizationEpoch"],
    "finalizationPoint": final["finalizationPoint"],
    "nodeNetworkIdentifier": node["networkIdentifier"],
    "nodeVersion": node["version"],
    "network": {
        k: network.get(k) for k in ("identifier", "epochAdjustment")
    },
    "generationHashSeedMatch": (
        seed1 == seed2 if seed1 is not None and seed2 is not None else None
    ),
    "chain": {
        k: chain.get(k) for k in (
            "blockGenerationTargetTime", "blockTimeSmoothingFactor",
            "maxDifficultyBlocks", "maxTransactionsPerBlock",
            "currencyMosaicId", "importanceGrouping", "votingSetGrouping",
            "minHarvesterBalance", "minVoterBalance",
            "defaultDynamicFeeMultiplier"
        )
    },
    "forkHeights": props.get("forkHeights")
}, indent=2))
PY
```

nullは取得候補の欠損または未解釈を表す。Seed一致がfalse/nullなら原因確認までチェーン識別を完了扱いしない。設定値を数値化せず実際の表現を確認し、現在値を過去Heightに遡及適用しない。今回の設定は実機の現時点観測であり、設定適用履歴はP0-05で確認する。

## 2. P0-03-2 MongoDB/RESTチェーン照合（後続）

RESTのchain/infoで取得した確定Heightを固定し、/blocks/1と/blocks/{確定Height}のHeight・network・meta.hashをMongoDBの同じHeightのblock.height/network/meta.hashと照合する。chain/infoの確定hashも当該RESTブロックhashと照合する。MongoDBは既存の一意block.height索引、完全一致の固定クエリ、必要フィールドのprojection、上限2件、実行計画確認・タイムアウトを使用する。確定Heightに文書がなければ同期遅延/欠損を調査し、無断で古いHeightに切り替えない。取得元応答の型とハッシュ長（32バイト）も確認し、比較結果だけを共有する。

Generation Hash SeedはREST node/infoとnetwork/propertiesを比較し、必要に応じ既存のローカルノード設定との一致を確認する。MongoDB meta.generationHashはブロック固有値でありSeedと比較しない。Network Identifier・Seed・Nemesis hashからなるChain IDの符号化は照合成功後に具体化する。自動登録・世代切替は行わない。実機調査での照合は独立した暗号学的証明ではない。

両段階の必須照合が成功するまで統計取得・確定は開始しない。Mainnetの実測とReport実行ユーザーからの直接接続は別途行う。

## 3. P0-03-1 Testnet実機結果（2026-11-28）

運用者提供のローカルREST取得結果。chain/info、node/info、network/propertiesは成功。nodeNetworkIdentifier=152、network.identifier=testnet、nodeVersion=16777995。Generation Hash Seedはnode/infoとnetwork/properties間で32バイト値が一致した。MongoDBとの一致は未確認。Height 3930556、確定Height 3930532、差24、epoch 5461、point 3（取得時点）。ネットワーク先端との比較ではない。

| 設定 | 実際の文字列 | 正規化候補 |
|---|---|---|
| network.epochAdjustment | 1667250467s | 1667250467秒 |
| chain.blockGenerationTargetTime | 30s | 30000 ms |
| chain.blockTimeSmoothingFactor | 3000 | 3000 |
| chain.maxDifficultyBlocks | 60 | 60 |
| chain.maxTransactionsPerBlock | 6'000 | 6000 |
| chain.currencyMosaicId | 0x72C0'212E'67A0'8BCE | 0x72C0212E67A08BCE（整数） |
| chain.importanceGrouping | 180 | 180 |
| chain.votingSetGrouping | 720 | 720 |
| chain.minHarvesterBalance | 10'000'000'000 | 10000000000（最小単位） |
| chain.minVoterBalance | 3'000'000'000'000 | 3000000000000（最小単位） |
| chain.defaultDynamicFeeMultiplier | 100 | 100 |

forkHeightsの確認値（全9項目）:

| 項目 | 実値 |
|---|---|
| totalVotingBalanceCalculationFix | 0 |
| treasuryReissuance | 0 |
| strictAggregateTransactionHash | 0 |
| skipSecretLockUniquenessChecks | 空文字列 |
| skipSecretLockExpirations | 空文字列 |
| forceSecretLockExpirations | 空文字列 |
| uniqueAggregateTransactionHash | 2'742'000 |
| strictVrfPublicKeyCheck | 3'888'648 |
| vrfGammaSubgroupCheck | 3'904'683 |

設定値は原本と正規化値を区別する。十進数、桁区切りアポストロフィ、16進数、時間単位付き文字列を項目別に検証し、許容形式以外は拒否する。epochAdjustmentは秒、Symbol timestamp/経過時間はmsを内部候補とする。空文字列を0とみなさず、項目固有の未指定/リスト等の意味を対象版で確認する。forkHeightsは設定値の存在を確認したのみで、過去Heightへの適用根拠・0の意味・リストの解釈はP0-05で検証する。現時点設定の過去への無条件適用を禁止する。

## 4. P0-03-2 固定照合ツール

[tools/phase0/inspect_chain_identity.py](../../tools/phase0/inspect_chain_identity.py) を使用する。運用者が既存Docker権限で実行する有限の調査専用コード。ローカルRESTのポートとMongoDBコンテナ名を指定し、Testnetのみを許可する。RESTのchain/infoを再取得して確定Height/epoch/pointを固定し、node/infoとnetwork/propertiesのSeed/ネットワークを再確認する。GET /blocks/1 と /blocks/{確定Height}、MongoDB blocksのHeight完全一致検索、finalizedBlocksのepoch/point完全一致検索で、Height、network、ハッシュと確定情報を照合する。MongoDBは対象索引をqueryPlannerで確認してから上限2文書の固定読取を行い、1文書でない場合は失敗とする。ハッシュのBSON型・長さ、RESTの16進文字列を確認する。実値はプロセス内でのみ比較し出力しない。

一致しない場合は統計取得を開始しない。旧確定記録が残っていない場合も原因確認まで停止する（世代不一致と即断しない）。取得結果の不足や想定外のプランでは停止し、他ノード・他Heightに自動切替しない。照合成功時はChain ID候補の入力を得たとみなすが、世代登録は行わない。調査ツールはReport本体ではなくDocker内部の接続成功を確認するもの。Report実行ユーザーのホスト側接続、ローカル設定ファイルからの独立したSeed照合、Mainnet、設定履歴、補助手数料GETは未検証。

## 5. P0-03-2 初回実行失敗と切り分け（2026-11-28）

運用者提供の初回実行では `MongoDB query failed (plan, missing record, or connection)` が返った。コード上、REST側の検証を通過してDocker経由のmongosh起動/実行の非ゼロ終了に達したと判断できる。MongoDBとの照合は未完了。P0-01でDockerソケットへのアクセスが拒否されたOSユーザーで今回実行されており、Docker権限不足を第一候補とするが原因は未確定。既存のDocker操作権限を持つ運用ユーザーで再実行する。Report用OSユーザーへのDocker権限付与やソケット権限変更は行わない。

調査ツールをコミット `06bf483150dba7b7b97c1bbc8d32c6601ed50227` で改訂し、Docker権限、コンテナ状態、接続、クエリ計画、文書欠損/重複の既知エラーを固定診断コードで区別する。生の標準出力/標準エラーを表示しない。修正版の実機再実行は未実施。エラーが解消しない場合は診断コードから原因を切り分け、既定の確定ゲートを緩和しない。

## 6. P0-03-2 Testnet実機照合結果（2026-11-28）

既存のDocker操作権限を持つ運用ユーザーで修正版を実行し、result=passを確認した。初回の失敗は実行ユーザー変更後に解消したが、初回の詳細stderrがないため権限不足は有力推定に留める。

| 確認 | 結果 |
|---|---|
| Network Identifier | 152 |
| REST間Generation Hash Seed | 一致 |
| REST/MongoDB Nemesis Block Hash | 一致 |
| REST chain/infoとblocksの確定Hash | 一致 |
| MongoDB blocksの確定Hash | 一致 |
| MongoDB finalizedBlocksの確定Hash/Height/epoch/point | 一致 |
| 確定Height | 3930872 |
| epoch / point | 5461 / 24 |
| Hash長 | 32 bytes |

基本設計3-8のChain ID符号化を具体化する。Network Identifierの符号なし1バイト（0〜255）、Seedの32バイト、Nemesis Block Hashの32バイトをこの順に連結した65バイトをSHA-256に入力する。内部は32バイトdigest、文字列は小文字16進64文字。RESTの16進表記を検証してバイナリにデコードする。ネットワーク名称・版・現在Heightは含めない。識別入力が同一の履歴分岐を検出するため保存済み確定Hashの照合も必須。Chain IDの実値算出・世代登録・本体実装試験は未実施。これは既存設計の技術的詳細化であり、他の凍結方針を変えない。

P0-04の限定調査に進める。各取得時にチェーン一致と確定上限を再確認する。ローカル設定ファイルによるSeedの独立確認、補助GET /network/fees/transaction、設定適用履歴、Report実行ユーザーからの直接接続、Mainnetは未検証。信頼した取得元の整合性確認であり、チェーンの暗号学的独立検証ではない。

## 7. Mainnet P0-03開始（2026-11-28）

P0-01/02でMainnetのloopback経路、REST報告Network Identifier 104、主要索引・代表BSON型を確認済み。1節の設定取得を確認済みMainnet RESTポートに変更して実施し、設定・Seed一致・単位を独立記録する。

コミット `b81af8d3f116612a53fba6137c548da17527663c` でチェーン照合ツールに明示的な --network mainnet を追加。Mainnetは確認済み直接loopbackポートの組み合わせのみ許可し、Docker経由は許可しない。Testnet既存呼出しはdefault=testnetを維持し、直接接続のMongoDBポートを既存確認値に限定する。RESTの数値Network Identifierとnetwork.identifierを要求し、既存のNemesis・確定Height/Hash・確定記録の照合をすべて維持。自動ネットワーク切替なし。Mainnetモードは実機未検証、設定履歴・独立Seed照合・補助GETは残る。成功まで統計取得を行わない。基本設計変更なし。

## 8. Mainnetチェーン照合実機結果（2026-11-28）

運用者提供結果。明示 --network mainnet、候補OSユーザーの直接loopback接続でresult=pass。Network Identifier=104、Generation Hash SeedのREST間一致、Nemesis Block Hash一致、chain/infoとRESTブロック確定Hash一致、MongoDB blocksおよびfinalizedBlocksの確定Hash/Height/epoch/point一致を確認。確定Height5991944、epoch4163、point5、Hash長32 bytes。Chain IDと境界フィンガープリントの生成成功。既測TestnetのChain IDとは異なる値であることを確認した。識別値の実値は公開記録に保存しない。

Mainnetの明示指定・直接接続で既存照合方式が成立した。6節の65バイト連結SHA-256方式を維持。ネットワーク別世代の自動登録・切替は行わない。信頼した取得元間の整合性確認であり、暗号学的独立検証ではない。ローカルノード設定からの独立Seed照合と過去の設定適用履歴は未確認。

次は1節のREST設定取得をMainnetの確認済みポートに変更して行う。現在のnetwork/chain/forkHeightsの限定候補値・表現を確認し、Testnetとの違いを記録する。両ネットワークの補助GET /network/fees/transaction も固定のloopback接続で確認する。現時点の手数料情報・設定値を過去ブロックへ適用しない。応答の型・取得不能を区別する。設定詳細確認後にP0-04へ移行する。基本設計・調査コード変更なし。

## 9. 両ネットワーク設定・補助手数料API実測（2026-11-28）

運用者提供結果。自前loopback RESTのnode/infoとnetwork/propertiesで識別子104/mainnet、152/testnetの一致を確認。設定値は取得時点の文字列であり過去への適用根拠ではない。

| 設定 | Mainnet | Testnet |
|---|---|---|
| epochAdjustment | 1615853185s | 1667250467s |
| blockGenerationTargetTime | 30s | 30s |
| blockTimeSmoothingFactor | 3000 | 3000 |
| maxDifficultyBlocks | 60 | 60 |
| maxTransactionsPerBlock | 6'000 | 6'000 |
| currencyMosaicId | 0x6BED'913F'A202'23F8 | 0x72C0'212E'67A0'8BCE |
| importanceGrouping | 720 | 180 |
| votingSetGrouping | 1440 | 720 |
| minHarvesterBalance | 10'000'000'000 | 10'000'000'000 |
| minVoterBalance | 3'000'000'000'000 | 3'000'000'000'000 |
| defaultDynamicFeeMultiplier | 100 | 100 |

残高は最小単位のまま記録。ネットワーク別のepoch、通貨ID、周期を固定共通値としない。

| forkHeights | Mainnet | Testnet |
|---|---|---|
| totalVotingBalanceCalculationFix | 528'000 | 0 |
| treasuryReissuance | 689'761 | 0 |
| strictAggregateTransactionHash | 1'690'500 | 0 |
| skipSecretLockUniquenessChecks | 3'191'538 | 空文字列 |
| skipSecretLockExpirations | 3'197'860, 3'197'866 | 空文字列 |
| forceSecretLockExpirations | 3'197'458, 3'197'781 | 空文字列 |
| uniqueAggregateTransactionHash | 4'759'100 | 2'742'000 |
| strictVrfPublicKeyCheck | 5'952'255 | 3'888'648 |
| vrfGammaSubgroupCheck | 5'967'570 | 3'904'683 |

単一Height・集合・空文字列・明示0を区別し、桁区切りとリスト区切りを項目別に解析する。0の意味や実際の適用履歴は独立検証が必要。

GET /network/fees/transaction は両ネットワークで成功。5項目ともJSON整数。

| フィールド | Mainnet | Testnet |
|---|---:|---:|
| averageFeeMultiplier | 99 | 100 |
| medianFeeMultiplier | 100 | 100 |
| highestFeeMultiplier | 103 | 283 |
| lowestFeeMultiplier | 0 | 0 |
| minFeeMultiplier | 100 | 100 |

lowestとminは別項目であり0を欠損とみなさない。取得時の補助観測として保持し、過去の実支払手数料や現在の全ノード共通の最低手数料の証明とはしない。APIの集計窓・minの算出根拠は未検証。過去の手数料は実ブロックとトップレベルTxから照合する。

両ネットワークのP0-03主要調査完了。独立ローカルSeed照合、設定適用履歴、異常応答分岐、正式な世代登録は残る。Mainnet P0-04へ移行する。基本設計変更なし。
