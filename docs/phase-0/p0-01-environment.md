# P0-01 — 実行環境・接続権限の確認

- 状態: 調査手順確定・実機結果待ち
- 基本設計: [basic-design.md](../basic-design.md) 3-1、3-6、9、10、12-2、13-2
- 調査計画: [phase-0-investigation-plan.md](../phase-0-investigation-plan.md)
- 順序: Testnet、Mainnet。別々に結果を記録する。

## 1. ホストで実行する初回確認

ノードホストで以下を実行する。追加インストール、サービス起動、設定変更、MongoDBへの接続は行わない。コマンド未導入は未導入として記録する。Docker以外の構成では該当箇所を読み替える。

```bash
echo '=== OS ==='
grep -E '^(NAME|VERSION_ID)=' /etc/os-release
uname -m

echo '=== CPU ==='
nproc
lscpu | grep 'Model name:'

echo '=== Memory ==='
free -h

echo '=== Storage ==='
df -h /

echo '=== Runtime ==='
python3 --version
mise --version
uv --version
systemctl --version | head -n 1

echo '=== Docker ==='
docker --version
docker compose version

echo '=== Containers ==='
docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'

echo '=== Host load ==='
cat /proc/loadavg
vmstat 1 5
```

ノードデータが別ファイルシステムにある場合は、その空き容量も確認する。Dockerの権限がなければ無理に変更しない。ノード運用ツール（shoestring/bootstrap等）と想定するReport実行場所（同居/別ホスト）も記録する。コンテナ名や画像名に内部情報がある場合は共有前に伏せる。

## 2. REST稼働状況の限定確認

自前のRESTの接続先を運用者が確認し、以下のように実行する。URLは例であり、実環境で変更する。既存のTestnet接続先と一致することを確認し、外部ノードへ自動切替しない。応答原本ではなく高さ・版・健康状態の必要項目のみを出力する。異常なHTTP応答やJSON型は成功扱いしない。各GETは1回のみ、接続5秒・全体15秒以内。プロキシ経由を避ける。

```bash
REST_URL=http://127.0.0.1:63000  # 例: 実際の接続先に変更
set -o pipefail
curl --noproxy '*' -fsS --connect-timeout 5 --max-time 15 "$REST_URL/chain/info" |
  python3 -c 'import json,sys; d=json.load(sys.stdin); f=d["latestFinalizedBlock"]; print(json.dumps({"height":d["height"],"finalizedHeight":f["height"],"finalizationEpoch":f["finalizationEpoch"],"finalizationPoint":f["finalizationPoint"]}))'
curl --noproxy '*' -fsS --connect-timeout 5 --max-time 15 "$REST_URL/node/info" |
  python3 -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps({k:d.get(k) for k in ("version","networkIdentifier","roles")}))'
curl --noproxy '*' -fsS --connect-timeout 5 --max-time 15 "$REST_URL/node/health" |
  python3 -c 'import json,sys; d=json.load(sys.stdin); s=d.get("status",{}); print(json.dumps({k:s.get(k) for k in ("apiNode","db")}))'
curl --noproxy '*' -fsS --connect-timeout 5 --max-time 15 "$REST_URL/node/server" |
  python3 -c 'import json,sys; d=json.load(sys.stdin); s=d.get("serverInfo",{}); print(json.dumps({k:s.get(k) for k in ("restVersion","sdkVersion")}))'
```

RESTの実フィールドや型はP0-03で確定する。ここでは上記候補に欠損や異常があれば未確認として記録する。REST高さと確定高さの差は確定遅延の参考であり、ネットワーク先端との同期状況そのものではない。ノード運用者が既存の同期状況・既存監視の情報も確認する。

## 3. MongoDB接続前の安全確認

コンテナ一覧から実際のMongoDBコンテナを特定した後、運用者が次を確認する。下記の変数には実際のコンテナ名を設定する。

```bash
MONGO_CONTAINER='実際のMongoDBコンテナ名'
docker exec "$MONGO_CONTAINER" mongod --version
docker port "$MONGO_CONTAINER"
```

ポート出力は共有前に具体的な内部アドレスを伏せ、バインド分類（loopback/非公開ネットワークのみ/全インターフェース/未公開）を記録する。全インターフェースへの公開や認証状態不明の場合はDB接続を保留し、既存運用設定を確認する。ポート未公開でもDocker内部接続は可能な場合がある。実機の構成・経路に応じて読取接続手順を確定する。Imageタグだけで稼働バージョンを保証しない。

MongoDBについては、次の情報を運用者が確認する。

- Report専用の読み取り専用ユーザーの有無、認証の有効性。
- 対象DBに対するread権限（または必要操作に限定した同等のカスタム権限）。書込・管理権限を併せ持たないこと。
- 接続方式（ローカルバインド、Docker内部、管理された非公開経路等）。

既存の読み取り専用ユーザーがある場合のみ、確認後に認証済み接続で connectionStatus と実際の有効権限、ping を限定確認する。具体接続コマンドは環境判明後に提示する。管理者アカウントをReportに流用しない。書込試験、権限作成、設定変更は行わない。必要な読取ユーザーが未作成なら保留し、運用者の管理手順で対応する。URI、パスワード、実アカウント名、具体アドレス、認証設定原本は共有しない。

## 4. 基準負荷

初回のvmstatは短い基準サンプルに留まる。初行は起動以来の平均値であるため、後続行と区別する。平常時にノードの同期・CPU・メモリ・I/Oを確認し、既存監視があれば活用する。必要なコンテナが特定できたら docker stats --no-stream の対象を限定して取得する。Report実行場所が別ホストならその資源も別途確認する。同期中や逼迫時は負荷試験を保留する。具体的な閾値は実機測定後に判断する。

## 5. 調査結果の記録

| 項目 | Testnet | Mainnet |
|---|---|---|
| 実機調査日 | 未実施 | 未実施 |
| OS/CPU/RAM/空き容量 | 未確認 | 未確認 |
| ノード構築方式・Report実行場所 | 未確認 | 未確認 |
| Python/mise/uv/systemd | 未確認 | 未確認 |
| Catapult/REST/MongoDBの実版 | 未確認 | 未確認 |
| REST健康状態・高さ・同期状況 | 未確認 | 未確認 |
| MongoDBの非公開接続経路 | 未確認 | 未確認 |
| 認証・有効な読み取り専用権限 | 未確認 | 未確認 |
| 平常時の基準負荷 | 未測定 | 未測定 |
| P0-02開始判定 | 保留 | 保留 |

初回はTestnetのホスト情報とRESTの限定情報、MongoDBの非公開経路/認証/読取ユーザーの有無を取得する。結果から接続手順を具体化し、必要な読取権限と運用条件が確認できたネットワークからP0-02へ進む。Mainnetに関しては同じ手順を独立に行う。実機の情報が得られるまでは本記録を検証済みとしない。
