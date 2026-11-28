# P0-03 — REST・チェーン識別の検証

- 状態: Testnetの調査開始・実機結果待ち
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
