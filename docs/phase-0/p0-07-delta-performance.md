# P0-07 — 差分取得・性能

- 状態: Testnetの直前基準負荷・直接接続確認待ち
- 基本設計: [basic-design.md](../basic-design.md) 3-6、10-1、11-1、12-2
- 調査計画: [phase-0-investigation-plan.md](../phase-0-investigation-plan.md) 4-1〜4-3
- 前段: [P0-06](p0-06-nodewatch.md) 主要API調査完了（制約あり）

## 1. P0-07-1 直前の基準負荷と接続経路

範囲拡大前に、現時点の同期・資源状況を確認する。P0-01の短時間サンプルは取得済みだが、今回の負荷測定の直前基準として再確認する。既存の同期監視で再同期中でないことも運用者が確認する。以下はTestnetの既存Docker操作権限を持つ運用者が実施する。変数は以前の実機結果に基づく。出力にノード固有情報があれば公開記録から除外する。

```bash
echo '=== Host memory / load ==='
free -h
cat /proc/loadavg
vmstat 1 6

echo '=== Container baseline ==='
timeout 15s docker stats --no-stream \
    --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}} {{.BlockIO}}' \
    testnet-db-1 testnet-client-1 testnet-broker-1 testnet-rest-api-1

echo '=== Data filesystem ==='
db_dir=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data/db"}}{{.Source}}{{end}}{{end}}' testnet-db-1)
if [ -n "$db_dir" ]; then
    df -h --output=size,used,avail,pcent "$db_dir"
else
    echo 'DB filesystem not identified'
fi

echo '=== REST local chain ==='
curl --noproxy '*' -fsS --connect-timeout 5 --max-time 15 \
    http://127.0.0.1:63000/chain/info |
python3 -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps({"height":d["height"],"finalizedHeight":d["latestFinalizedBlock"]["height"]}))'

echo '=== REST health ==='
curl --noproxy '*' -fsS --connect-timeout 5 --max-time 15 \
    http://127.0.0.1:63000/node/health |
python3 -c 'import json,sys; d=json.load(sys.stdin)["status"]; print(json.dumps({k:d.get(k) for k in ("apiNode","db")}))'
```

Docker statsのBlockIOは累積値であり、単発値を転送速度として扱わない。vmstat初行は起動以来の平均。RESTのHeight差は同期遅延そのものではない。NodeWatchの中央値は鮮度不明の参考値に留める。

Report実行候補ユーザーでは、Docker権限を使わず次の確認を行う。mongoshがない場合は導入せず保留する。既存のループバック公開・認証なしという承認済み前提に限り、pingだけを実行する。

```bash
if command -v mongosh >/dev/null 2>&1; then
    timeout 15s mongosh --norc --quiet \
      'mongodb://127.0.0.1:27018/?directConnection=true&serverSelectionTimeoutMS=5000&connectTimeoutMS=5000&socketTimeoutMS=5000' \
      --eval 'printjson(db.getSiblingDB("admin").runCommand({ping:1}))'
else
    echo 'mongosh not installed; direct MongoDB ping pending'
fi
```

ping成功は接続可能性であり、DB側の書込拒否や本体取得アダプターの検証ではない。Report実行場所が同一ホストであることは運用者確認が必要。

## 2. 後続の負荷測定

P0-04で1〜10 Heightの限定照合が成功済み。基準負荷・同期状態が許容できる場合に限り100 Height程度へ拡大する。チェーン一致・確定上限固定、既存索引、queryPlanner確認、固定projection、有限カーソルと件数・応答量・時間の上限を維持する。計測中に基準からの資源逼迫、同期状態悪化、REST異常、タイムアウト、想定外実行計画を確認したら停止し拡大しない。具体的閾値は基準結果を踏まえて次段で設定する。

次に実際の時刻境界から10分/30分相当範囲を解決し、低負荷が確認できた段階で500/2000 Height候補を順次試す。通常差分・追いつき・分割一致は別試験とし、週全体や全履歴をまだ取得しない。計測項目は経過時間、取得件数/量、索引効率、ピークRSS、基準と測定中/後のノード負荷、同期・REST状態。正式な本体のPyMongo接続・カーソル、永続チェックポイント、集計・保存・グラフ生成はPhase 1以降の検証に残す。初期30分周期・2000 Heightチャンク・20分予算は暫定候補であり測定前に確定しない。Mainnetは独立検証が必要。
