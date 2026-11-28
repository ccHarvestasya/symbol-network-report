# P0-07 — 差分取得・性能

- 状態: Mainnet・Testnet主要調査完了（限定取得・分割照合・実確定空/非空差分・最終負荷確認済み、未測定・後続検証あり）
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

## 3. P0-07-1 実機結果（2026-11-28）

運用者提供結果。ホストメモリ23 GiB、available 10 GiB、swapなし。load average 0.77/0.60/0.50、8論理CPU。vmstat初行を除く5サンプルのidleは95〜96%、I/O waitおよびstealは0%。

| コンポーネント | Docker CPU | メモリ使用/上限表示 | 累積BlockIO read/write |
|---|---:|---|---|
| MongoDB | 0.66% | 4.772/7 GiB | 163/20.6 GB |
| Catapult client | 6.66% | 566.7 MiB/23.46 GiB | 43.3/53.5 GB |
| Catapult broker | 0.40% | 24.43 MiB/23.46 GiB | 229/290 MB |
| REST | 0.16% | 109.3 MiB/23.46 GiB | 181/74.9 MB |

MongoDBの上限表示に対する使用率は約68.2%。ホスト空きメモリとは独立に監視する。累積I/Oは丸め済み表示であり、小さい変化は検出できない。ホスト側データFSのdfはPermission denied。権限変更せず既存運用ユーザーがコンテナ内部でdf -h /data/dbを確認する。

REST height=3931136、finalizedHeight=3931112、差24、apiNode/dbともup。直前のNodeWatch観測中央値3931128/3931112と整合する方向だが、異時点かつ鮮度不明で同期状態の独立証明ではない。再同期中でないことは運用者の既存監視で確認する。

Report実行候補ユーザーのホストmongoshによる固定loopback pingはok:1。直接接続が成立し、Docker権限付与不要。アプリケーションの取得操作、PyMongo、DB側読取強制の確認とは別である。

## 4. P0-07-2 100 Height限定取得・整合性・簡易計測

コミット 7b468d3fc937a5aa7b9838b51dd522f5c498dfff でチェーン照合に直接接続モード、74f68ea3d36b9a5374f14a23d5ac65de6257a775 でブロックTx調査に直接接続および固定100 Heightモードを追加。既存Dockerモードは維持。直接モードは既知のTestnet loopbackポート27018のみ、RESTは固定loopback、任意URIや別接続先への自動切替なし。

対象3930175〜3930274（100 Height）と直前3930174。P0-04で単独Tx確認済みの3930224を含む既知確定範囲。負荷拡大前にデータFS容量を確認し、同期正常・REST正常・基準資源状況と大きな乖離がない場合に限り実施する。調査用暫定保守ガード: ホストavailable 4 GiB未満、MongoDB表示メモリ上限の85%以上、データFS空き10%未満、継続的なI/O wait 10%以上、再同期/健康異常があれば開始または次の拡大を見送る。これは運用の確定閾値ではなく、既存監視・運用者の判断を優先する。単発のvmstat/docker statsだけではピークは測れない。

既存P0-04検証を再使用し、取得前にチェーン照合、確定上限を固定。blocks/transactionsを順次、各findのqueryPlannerを先行確認し、5秒maxTimeMS、100+1ブロック、Tx上限1000（1001で停止）、必要projection、単一バッチ。件数/サイズ/手数料/連続性/Hash/親子/index等を検証。上限超過またはメタデータとの件数不一致は失敗として停止。全件走査・書込・新索引なし。限定取得なので単一バッチとし、後続の本体はbatchSize500等の逐次カーソルで別途検証する。

取得経過時間（チェーン照合/外部mongoshプロセス/検証/全体）、MongoDBコマンドのクライアント計測時間（explain/find別）、行数、EJSON出力バイト数、PythonピークRSSと子プロセスのru_maxrssを出力。EJSONはBSON転送量・ディスク読取量と異なる。子プロセスのRSSはプロセスツリーの合計ピークではない。16 MiBのEJSONチェックは取得後の診断ガードであり、メモリの強制上限ではない。単一バッチ/件数上限で限定する。executionStatsによる二重読取は行わず、keysExamined/docsExaminedは未測定。実機未検証。

```bash
# 既存運用ユーザー
docker exec testnet-db-1 df -h /data/db

# Report実行候補ユーザー
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --rest-port 63000 --mongo-port 27018 --range-100
```

測定直後にP0-07-1のホスト/コンテナ/RESTの基準確認を繰り返す（データFSは上記のコンテナ内確認に置き換え）。短時間実行で測定中のピークを捕捉できない場合は未測定とする。100 Heightの結果確認まで500/2000等に拡大しない。実行予算・定期周期・PyMongo実装は未確定。

## 5. P0-07-2 実機結果（2026-11-28）

運用者提供結果。コンテナ内df: 1.2 TiB級、579G使用、550G空き、52%使用（表示丸めあり）。データFSの容量確認成功。候補OSユーザーから直接取得し、固定確定上限3931112、対象3930175〜3930274、100ブロックでresult=pass。直前参照を含むblocks101行、Tx文書1行（単独Tx）。空ブロック99、Importance0、総ブロックサイズ37817 bytes、手数料19964最小単位。

| 対象 | explain ms | find ms | 行数 |
|---|---:|---:|---:|
| blocks / block.height_-1 | 24 | 15 | 101 |
| transactions / meta.height_-1 | 5 | 7 | 1 |

チェーン照合0.808068秒、取得プロセス0.664917秒、検証0.008209秒、全体1.481199秒。EJSON79321 bytes、Python最大RSS26408 KiB、子プロセス最大RSS216152 KiB。find時間はクライアント計測でありサーバ実行時間そのものではない。単一低Tx密度サンプルでキャッシュ状態不明。DB内部走査量、測定中ピーク、測定後ホスト・コンテナ負荷・REST健康の再確認は未提供。負荷無影響、100 Height以上の安全性、完成版性能を保証しない。

## 6. P0-07-3 実時刻の10分/30分範囲

P0-05で確認した完了済み週の終了時刻2026-11-22 00:00 JSTを共通終点とし、同じ区間に包含される10分・30分を比較する。目標生成間隔からHeightを推定しない。コミット de36bb1d53de78c9aa6d98892309451becaacdaf で日時境界ツールに直接接続、26b34cdf0abcb8af4bcc51e3709c9fcc673bc353 で取得ツールに明示的な閉Height範囲（最大100件）を追加。各試験は既存のチェーン照合、固定確定上限、5秒maxTimeMS、固定投影・索引確認、Tx1000文書上限を維持。100件超や空期間の場合は別途判断し、自動拡大しない。

最初に100 Height試験後の状態・既存同期監視を確認し、3〜4節の暫定見送り条件を満たさないことを確認する。以下は候補OSユーザーで実行。まず日時境界のみ解決する。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_period_boundary.py --rest-port 63000 --mongo-port 27018 --start 2026-11-21T23:50:00+09:00 --end 2026-11-22T00:00:00+09:00
timeout 200s python3 tools/phase0/inspect_period_boundary.py --rest-port 63000 --mongo-port 27018 --start 2026-11-21T23:30:00+09:00 --end 2026-11-22T00:00:00+09:00
```

両方passで非空・各100 Height以内なら、得られたresolvedHeightRangeを使い、それぞれ `inspect_block_tx.py --rest-port 63000 --mongo-port 27018 --height-range LO HI` を個別実行する。LO/HIは実測値のみ。各取得の直前後に資源・REST状態を確認し、異常や失敗時は次段へ進まない。日時境界解決と範囲取得は別実行・別確定上限となるため、実装時の一貫した世代・確定境界チェックは別途必要。今回の追加モードは実機未検証。分割差分の一致、空差分、追いつき、永続原子性は後続に残す。基本設計変更なし。

## 7. P0-07-3 日時境界の実機結果（2026-11-28）

運用者提供結果。候補OSユーザーのloopback直接接続で両試験result=pass、boundaryRestMatch=true、boundaryAdjacencyMatch=true、simulated=false。epochAdjustment=1667250467秒、実確定上限は両試験3931128、最新観測確定epoch=5461/point=40。

| 対象（JST、終了除外） | Symbol timestamp範囲 ms | 開始直前 | 開始Height | 終了Height | 終了直後 | 期待件数 |
|---|---|---:|---:|---:|---:|---:|
| 2026-11-21 23:50〜翌00:00 | [128022133000,128022733000) | 3911491 | 3911492 | 3911510 | 3911511 | 19 |
| 2026-11-21 23:30〜翌00:00 | [128020933000,128022733000) | 3911448 | 3911449 | 3911510 | 3911511 | 62 |

開始以上の最初の時刻は10分側23:50:13.110 JST、30分側23:30:03.953 JST。共通の最後は23:59:24.372 JST、終了直後は翌00:00:02.241 JST。両範囲は確定済みで、30分側は前半43 Height（3911449〜3911491）と後半19 Height（3911492〜3911510）に分割可能。期待件数は実範囲の全件取得検証前の値であり、30秒目標値による件数推定とは区別する。日時境界ツールの直接接続モードは実機確認済み。

### P0-07-3 範囲取得の実行

直前の資源状況・REST健康状態・既存同期監視が正常であり4節の暫定見送り条件に該当しない場合のみ、候補OSユーザーで以下を順に実施する。明示範囲モードは初回実機試験。各試験最大100 Height・Tx1000文書上限の既存ガードを維持。先行試験の失敗時は停止。取得直後の基準負荷比較を行う。これらの範囲は固定日時の過去サンプルであり、ライブの永続差分取得ではない。

```bash
timeout 200s python3 tools/phase0/inspect_block_tx.py --rest-port 63000 --mongo-port 27018 --height-range 3911492 3911510 &&
timeout 200s python3 tools/phase0/inspect_block_tx.py --rest-port 63000 --mongo-port 27018 --height-range 3911449 3911510
```

比較項目: 全体/チェーン照合/取得プロセス/検証時間、各queryPlanner/find時間、行数、EJSON量、RSS、Tx密度、件数・手数料・サイズ整合性。100 Height測定後の資源状況と両試験の性能・ノードへの影響は未提供。結果確認まで500/2000 Heightの試験には進まない。前半43 Heightを使った分割一致の検証は次段で実施する。基本設計変更なし。

## 8. P0-07-3 範囲取得実測（2026-11-28）

運用者提供結果。明示Height範囲モードの直接取得は両方result=pass、確定上限3931128。10分側3911492〜3911510の19件、30分側3911449〜3911510の62件が期待件数と一致。両方全ブロック空・通常型、Tx文書0、手数料0、padding0。総ブロックサイズ7144/23312 bytes。

| 測定 | 10分 | 30分 | 既測100 Height |
|---|---:|---:|---:|
| 対象ブロック | 19 | 62 | 100 |
| blocks explain ms / find ms / rows | 21 / 9 / 20 | 28 / 7 / 63 | 24 / 15 / 101 |
| transactions explain ms / find ms / rows | 5 / 6 / 0 | 4 / 4 / 0 | 5 / 7 / 1 |
| identitySeconds | 0.772125 | 0.682987 | 0.808068 |
| queryProcessSeconds | 0.650296 | 0.633901 | 0.664917 |
| validationSeconds | 0.003478 | 0.005779 | 0.008209 |
| totalSeconds | 1.425904 | 1.322674 | 1.481199 |
| EJSON bytes | 15930 | 49341 | 79321 |
| Python max RSS KiB | 25892 | 26048 | 26408 |
| children max RSS KiB | 215520 | 214348 | 216152 |

既存索引の範囲取得、正常なTx空集合、ブロック件数・サイズ・Hash連鎖・Timestamp・手数料照合が成立。短周期取得候補の低Tx密度サンプルでは約1.3〜1.5秒で完了。10分側より30分側が速いことを周期固有の優位性とみなさない。単発・キャッシュ/負荷変動の影響あり。サーバCPU/RAM/IOピーク、測定後負荷、keysExamined/docsExamined、実PyMongo/保存/出力性能、高Tx密度は未測定。周期・チャンク・予算は暫定のまま。

## 9. P0-07-4 分割取得と簡易加算一致（小範囲）

30分側を前半43 Heightと既測後半19 Heightに分割する。既存ツールの前半取得を追加し、既測の一括/後半の集計結果と比較する。期待値は43ブロック、16168 bytes、他のTx/fee/padding/Importanceは0、空43（差分から算出した期待値であり実測ではない）。加算項目の一致のみを確認する初回試験であり、全中間統計・境界Hashの実行間同一性・永続チェックポイント・再開の原子性を保証しない。別途非空範囲、同一確定上限での比較・境界統合の試験が必要。

4節の見送り条件に該当せず、既存監視で正常同期・REST正常を確認した場合、候補OSユーザーで次を実行する。

```bash
timeout 200s python3 tools/phase0/inspect_block_tx.py --rest-port 63000 --mongo-port 27018 --height-range 3911449 3911491
```

この後、ホスト/コンテナ/RESTの状態を再取得し、基準負荷との比較を記録する。前回から測定後の状態が未提供であるため、500/2000 Heightへの拡大は保留。データFS確認は完了済みで、同一状態で再度のdfは不要。必要な測定のみ実行し、追加試験・基本設計の変更は行わない。

## 10. P0-07-4 分割取得および測定後負荷の実測（2026-11-28）

前半3911449〜3911491の43 Heightを直接取得。result=pass、確定上限3931128（既測一括・後半と同じ）。空ブロック43、通常型43、Tx文書0、手数料0、padding0、ブロック総サイズ16168 bytes。後半19 Heightとの加算結果は一括62 Heightの全出力加算項目と一致（サイズ16168+7144=23312）。別実行間のChain ID/境界Hashの実値は比較していない。実際の差分カーソル、非空Txの分割、Difficulty・連続空ブロック・主体別中間統計の統合、再開原子性は未検証。

blocks explain/find=20/11 ms、44行（直前参照を含む）、transactions=4/3 ms、0行。identitySeconds=0.786832、queryProcessSeconds=0.635259、validationSeconds=0.005007、totalSeconds=1.427104、EJSON34579 bytes、Python最大RSS25896 KiB、子プロセス最大RSS215532 KiB。

取得後の短時間負荷:

| 項目 | 基準 | 取得後 |
|---|---|---|
| ホストavailable | 10 GiB | 10 GiB |
| ホストfree / buff/cache | 10 GiB / 615 MiB | 7.9 GiB / 2.9 GiB |
| vmstat後続5サンプル idle / wa / steal | 95〜96% / 0% / 0% | 95〜96% / 0% / 0% |
| MongoDB CPU / メモリ | 0.66% / 4.772 GiB | 1.17% / 4.775 GiB |
| Client CPU / メモリ | 6.66% / 566.7 MiB | 6.59% / 566.9 MiB |
| Broker CPU / メモリ | 0.40% / 24.43 MiB | 0.40% / 24.91 MiB |
| REST CPU / メモリ | 0.16% / 109.3 MiB | 0.18% / 109.3 MiB |
| REST health | apiNode/db up | apiNode/db up |

MongoDBの7 GiB上限表示は不変、取得後使用率約68.2%。累積BlockIO read/writeはDB163/20.6→164/20.7 GB、Client43.3/53.5 GB不変、Broker229/290 MB不変、REST181/74.9→182/74.9 MB（丸め表示）。間隔中の通常ノード活動を含み、Reportの寄与は分離不能。取得中ピーク・取得後のchain/info・既存同期監視の状態は未提供。観測された資源とhealthは暫定ガード内。同期正常を運用者が確認する条件で500 Heightへ進む。試験後に負荷無影響を保証するものではない。

## 11. P0-07-5 500 Height限定取得・性能測定

コミット `2e196bb3609723aeff4aad17bc8a6fe744689f80` で固定範囲3926301〜3926800（500 Height）を追加。P0-04で既知のAggregate Complete3926457、Bonded3926542を含むため、空ブロック主体だった既測範囲とは異なりAggregate/EmbeddedとImportanceを含むサンプルを選択する。実際のTx密度・Importance件数は未確認。500は拡大試験であり新たな本番チャンクの確定ではない。

既存の確定上限・チェーン照合、固定読取投影、索引queryPlanner、5秒maxTimeMS、順次取得、Tx上限1000（1001で検出停止）を維持。ブロック上限501（直前1を含む）。今回も単一バッチで、500件の逐次カーソルの性能とは異なる。既存のEJSON16 MiB診断ガード、外部プロセスtimeoutを維持。上限超過・件数照合失敗で拡大しない。cosignatureCount、maxDocumentsPerBlock、aggregateTypeCountsを追加出力し、Tx密度と構造の確認に使用する。既存の明示範囲モードは最大100件のまま。

実行前に既存同期監視・資源・REST健康を確認し、4節の見送り条件に該当しない場合のみ候補OSユーザーで実行する。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --rest-port 63000 --mongo-port 27018 --range-500
```

実行後、9節の負荷測定とREST chain/infoを取得する。異常や失敗で停止。2000 Heightへの拡大は結果確認後とする。今回の追加モードは実機未検証。高Tx密度上限、実カーソル、DB内部走査量、計測中ピーク、永続状態の容量/原子性は引き続き未確認。基本設計変更なし。

## 12. P0-07-5 500 Height実機結果（2026-11-28）

運用者提供結果。候補OSユーザーの直接接続で、確定上限3931128、対象3926301〜3926800、500 Height、result=pass。空485、非空15、Importance3。単独10、Aggregate Complete6/Bonded1、Embedded19、T17/O29/V36、連署数1、最大Tx文書数4/ブロック。ブロックサイズ合計193637 bytes、Tx間padding10 bytes、手数料8574377最小単位。既知のAggregate2種・Embedded・非ゼロpaddingを含む範囲で件数/手数料/サイズの照合が成立。高Tx密度試験ではない。

| 対象 | explain ms | find ms | 行数 |
|---|---:|---:|---:|
| blocks / block.height_-1 | 20 | 21 | 501 |
| transactions / meta.height_-1 | 5 | 6 | 36 |

identitySeconds=0.707441、queryProcessSeconds=0.664666、validationSeconds=0.026209、totalSeconds=1.398323、EJSON406943 bytes、Python最大RSS29952 KiB、子プロセス最大RSS224376 KiB。単発の低Tx密度範囲の測定であり、キャッシュ状態や実行時負荷は統一されていない。500 Height試験後のホスト・コンテナ負荷、REST health/chain/infoは未提供。次の拡大前に確認する。測定中ピーク、keysExamined/docsExamined、PyMongoカーソル・永続保存の性能は未測定。

## 13. P0-07-6 2000 Height限定取得

コミット `588132b6d15c963a0d9f75891c741b664de18399` で固定範囲3926001〜3928000（2000 Height）を追加。既測500 Height範囲全体を含む。取得は同じ固定投影、索引先行確認、5秒maxTimeMS、順次実行、ブロック上限2001（直前1含む）、Tx上限1000（1001で検出停止）、EJSON16 MiB診断ガードを維持。今回も単一バッチ診断であり、batchSize500の実カーソル試験ではない。明示範囲モードは最大100件のまま。2000 Heightモードは実機未検証。上限超過や不一致は停止し、自動的な上限緩和や範囲拡大は行わない。

500 Height試験後の資源状況・REST health/chain/info・既存同期監視を確認し、4節の暫定見送り条件に該当せず正常同期である場合だけ実行する。取得後も同じ確認を行う。試験中ピークは既存監視で捕捉できる場合に限り記録する。候補OSユーザーで実行:

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --rest-port 63000 --mongo-port 27018 --range-2000
```

既測範囲と取得時間・データ量・RSS・Tx密度を比較し、暫定初期チャンク/周期/実行予算の判断材料とする。週全体の取得・大量Tx・永続差分/非空分割の厳密な一致・実カーソル・Mainnetは引き続き未確認。基本設計変更なし。

## 14. P0-07-6 2000 Height実機結果（2026-11-28）

運用者提供結果。候補OSユーザーの直接接続、固定確定上限3931128、対象3926001〜3928000、2000 Height、result=pass。空1980、非空20、Importance11、単独14、Aggregate Complete6/Bonded2、Embedded20、T22/O34/V42、Cosignature2、最大Tx文書数4/ブロック。ブロックサイズ759160 bytes、Tx間padding10 bytes、手数料8783049最小単位。

| 項目 | 100 Height | 500 Height | 2000 Height |
|---|---:|---:|---:|
| Tx文書数 | 1 | 36 | 42 |
| blocks explain/find ms / rows | 24/15/101 | 20/21/501 | 24/48/2001 |
| transactions explain/find ms / rows | 5/7/1 | 5/6/36 | 8/6/42 |
| identitySeconds | 0.808068 | 0.707441 | 0.912257 |
| queryProcessSeconds | 0.664917 | 0.664666 | 0.856291 |
| validationSeconds | 0.008209 | 0.026209 | 0.126669 |
| totalSeconds | 1.481199 | 1.398323 | 1.895226 |
| EJSON bytes | 79321 | 406943 | 1577483 |
| Python最大RSS KiB | 26408 | 29952 | 42652 |
| 子プロセス最大RSS KiB | 216152 | 224376 | 236200 |

2000 Heightの限定取得・照合は成立。10分/30分相当の実測も約1.3〜1.5秒であり、既定の初期候補（30分周期、2000 Height、batchSize500、pool2、逐次1ジョブ、チャンク間100ms、20分実行予算）を維持する判断材料とする。これは本番設定の確定ではない。最大Tx文書数4/ブロックの低密度サンプルであり、単一バッチのmongosh診断に限る。高Tx密度・実カーソル・永続保存・レポート生成・Mainnet・長期運用の性能は未確認。500/2000 Height実施後の資源・health・chain/infoおよび試験中ピークは未提供。取得成功を負荷無影響とみなさない。2000超および週全体への拡大は行わない。

## 15. P0-07-7 非空分割・模擬確定上限の照合

コミット `994ae62a85d685a0531891392931747e8aa8cffd` で限定 `--split-check` を追加。既知のAggregate Complete3926457とBonded3926542を別々の分割に含むよう、対象100 Heightを選択した。一括3926451〜3926550、前半3926451〜3926500、後半3926501〜3926550。実際の確定上限は接続時に照合し、全範囲が確定済みの場合のみ実行する。各試験の模擬確定上限は一括/後半3926550、前半3926500。模擬上限は検証条件として使い、実際の確定状態を変更しない。

同じmongoshプロセスで既存の索引先行確認・固定projection・5秒maxTimeMS・各範囲Tx上限1000のもと順次取得する。対象ブロックは合計200（参照行込み203）、出力は集計件数・真偽値のみ。直前参照の二重加算なし、分割間の境界参照、取得した投影済みblock文書とTx文書（ObjectId単位の非重複集合）、各Heightの検証行、親子/indexの整合性を一括結果と比較する。実機未検証。模擬確定上限・非空分割の試験であり、異時点の実確定上限取得、空差分、永続カーソルの重複防止/原子性、中間統計マージの全指標を検証するものではない。

拡大後の資源状況とREST健康・chain/info、既存同期監視を確認し、4節の暫定見送り条件に該当しない場合のみ候補OSユーザーで実行する。結果不一致・異常時は停止する。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --rest-port 63000 --mongo-port 27018 --split-check
```

実確定上限の変化を使った差分取得・空差分・再取得条件は残課題。正式な永続カーソル・原子性はPhase 1以降。Mainnetの独立実機調査も残る。基本設計変更なし。

## 16. P0-07-7 非空分割の実機結果（2026-11-28）

運用者提供結果。実確定上限3931144、模擬上限は一括3926550、前半3926500、後半3926550。対象100 Height（一括）と50+50 Height（分割）。Tx文書27=24+3。全7条件（allProtocolChecks、blockProjectionMatch、boundaryReferenceMatch、transactionProjectionMatch、perHeightStatisticsMatch、indexContinuityMatch、nonemptyBothParts）がtrue、result=pass。全体1.436134秒。投影文書・境界参照・Height別検証結果が一致した。実際の確定上限の進行に従った処理、全中間統計マージ、永続カーソル/原子性はまだ検証していない。500/2000 Height以降のホスト/コンテナ負荷とREST health/chain/infoの記録は未提供。

## 17. P0-07-8 実確定上限による差分・空差分

コミット `dec12f4273c2af17ec33c54f1c6d7cca7877f551` でチェーン照合に任意のフィンガープリント出力と旧HeightのREST/MongoDB照合を追加。Chain IDはP0-03の定義、境界識別値はSHA-256(Chain IDの32バイト || Heightの8バイトunsigned big-endian || ブロックHashの32バイト)。生の公開鍵・ブロックHash・接続情報を出力しない。フィンガープリントは診断上の同一性比較用であり署名/認証ではない。

コミット `abbd907b830250040894fc0714ced1a3fddf3548` で `--live-delta PREVIOUS_HEIGHT FINGERPRINT` を追加。毎回実確定上限をREST/DBで照合し、旧境界を照合したうえで固定。旧Heightと現上限が同じなら範囲検索なし（同一性確認の点検索のみ）、empty_deltaとして終了。上限進行時は旧Height+1〜今回上限を取得し、既存の件数/親子/サイズ/fee/連続性検証と直前・末尾のフィンガープリント照合を行う。100 Height超はdeferred、逆行や旧境界の不一致はfail。Tx上限1000、索引確認、5秒maxTimeMS、有限実行を維持し、自動再試行や範囲拡大なし。成功結果だけを次回の診断チェックポイント候補とする。

500/2000 Height以降の負荷・健康・同期を運用者が確認し、暫定見送り条件を満たさない場合のみ実施する。候補OSユーザーで以下。実機未検証。

```bash
git pull --ff-only
timeout 120s python3 tools/phase0/inspect_chain_identity.py \
    --rest-port 63000 --mongo-port 27018 --fingerprints
```

出力のfinalizedHeightとanchorFingerprintを使い、以下を実行する（PREVIOUS_HEIGHT/FINGERPRINTは実測値に置き換える）。

```bash
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --rest-port 63000 --mongo-port 27018 \
    --live-delta PREVIOUS_HEIGHT FINGERPRINT
```

最初の実行でempty_deltaなら、通常運用の中で実確定上限が進行した後に同じ旧境界で再実行し、非空差分を観測する。最初に非空差分が得られた場合は、その成功結果のfinalizedHeightとcheckpointFingerprintを次の旧境界として再実行し、空差分を確認する機会とする。上限が動き続ける等で空差分を観測できない場合は未確認として記録し、ループや無限待機を行わない。旧境界が変化しない場合の再取得は診断範囲に限り同じ入力で比較可能だが、永続DBの二重加算防止は未実装・未検証。診断は手動で、永続状態の書き込みや本番タイマー開始は行わない。Mainnetの独立検証とP0-08の判定は残る。基本設計変更なし。

## 18. P0-07-8 実確定空差分の実機結果（2026-11-28）

運用者提供結果。候補OSユーザーによる直接接続で、networkIdentifier=152、確定Height3931144、epoch5461/point41。Generation Hash Seed・Nemesis・REST確定Hash・MongoDB確定ブロック/確定記録の全照合が成立し、Chain IDと境界フィンガープリントを取得した。プレースホルダーをそのまま指定した初回試行はinvalid previous heightで拒否された。実測引数での再試行はresult=pass、status=empty_delta、simulated=false。previousHeight=finalizedHeight=3931144、blocks=0、rangeQueries=0、checkpointFingerprintは前回anchorFingerprintと一致。

実確定上限が進行しない場合、旧境界の照合後にblocks/transactionsの範囲検索を省略できることを確認した。点検索やREST取得も省略する意味ではない。チェックポイント値の保存・更新や重複加算防止の永続原子性は未実装であり、今回の結果からその成立を主張しない。生のHash等は記録せず、識別値の一致結果のみを保持する。

次は同じ実測旧境界3931144・対応するフィンガープリントを指定し、実確定上限の進行後の非空差分を確認する。差分が100 Height超の場合は既存ガードでdeferredとなるため、自動拡大しない。空差分が再度観測されても失敗ではない。500/2000 Height以降の資源・REST health/chain/infoの実測記録は依然未提供。同期・負荷の既定確認条件は維持する。基本設計と調査コードの変更なし。

## 19. P0-07-8 実確定非空差分の実機結果（2026-11-28）

運用者提供結果。候補OSユーザーの直接接続。前回空差分で使用した実測旧境界3931144を再使用し、実確定上限3931200への進行を確認。simulated=false、result=pass、対象3931145〜3931200の56 Height、boundaryFingerprintsMatch=true、rangeQueries=2。新境界フィンガープリントを生成した（識別値そのものは公開記録に保存しない）。

空56、Importance1、Tx文書0、T/O/V=0、手数料0、padding0、総ブロックサイズ21104 bytes。blocks explain/find=20/12 ms、57行（直前参照1含む）、transactions=4/4 ms、0行。identitySeconds=0.630072、queryProcessSeconds=0.559781、validationSeconds=0.004474、totalSeconds=1.194333、EJSON44955 bytes、Python最大RSS26676 KiB、子プロセス最大RSS217328 KiB。

実確定上限の進行に対する旧境界+1からの限定差分取得、旧・新境界の一致、取得範囲の連続性・プロトコル照合、新境界識別値の生成が成立。18節の実確定空差分と合わせて通常差分の取得条件を確認した。今回の差分にはTxがないためTxを含む実確定差分は未観測。ただし16節の非空分割試験および12/14節の非空範囲取得は合格済み。実確定上限を使った一括/複数差分の直接比較、逆行・不一致・上限超過の実機分岐、永続カーソルによる再実行/原子的更新は未検証。実環境に故障注入はしない。永続化・障害系とマージ中間統計の検証はPhase 1以降へ引き継ぐ。

### Testnet P0-07の残り

主要な限定取得・性能・分割・実確定空/非空差分の試験は完了。既定の初期設定候補を維持する。500/2000 Height試験後のホスト・コンテナ資源、REST health/chain/infoの記録を最終確認する。現時点の再測定は過去の瞬間的ピークや各試験直後の負荷を復元しない。取得中ピーク等が得られなければ未測定として残す。さらなる範囲拡大・繰り返し性能試験は行わない。

最終の状態確認は既存運用ユーザーで実施する。free -h、vmstat 1 6、4コンテナのdocker stats --no-stream、REST healthとchain/infoのHeight/確定Heightのみ、既存同期監視。ノードの健康・負荷に異常があれば原因確認まで後続の負荷試験を中止する。

この後は調査計画の順序に従いMainnetのP0-01から独立検証する。Mainnetのホスト・版・接続経路・認証状態は未確認であり、Testnetの接続設定や検証済みプロファイルを流用しない。未確認の接続先へのアクセスや認証なしのリモートMongoDB接続は行わない。P0-08の全体移行判定は両ネットワークの結果を揃えてから行う。基本設計と調査コードの変更なし。

## 20. Testnet最終状態確認・P0-07判定（2026-11-28）

運用者提供結果。全限定取得・分割・実確定差分試験後の短時間観測。

| 項目 | 初回基準 | 分割試験後 | 最終確認 |
|---|---|---|---|
| ホストavailable | 10 GiB | 10 GiB | 10 GiB |
| ホストfree / buff/cache | 10 GiB / 615 MiB | 7.9 GiB / 2.9 GiB | 7.3 GiB / 3.5 GiB |
| vmstat後続5サンプル idle / wa / steal | 95〜96% / 0% / 0% | 95〜96% / 0% / 0% | 94〜96% / 0% / 0% |
| MongoDB CPU / メモリ | 0.66% / 4.772 GiB | 1.17% / 4.775 GiB | 0.70% / 4.781 GiB |
| Client CPU / メモリ | 6.66% / 566.7 MiB | 6.59% / 566.9 MiB | 4.25% / 568.8 MiB |
| Broker CPU / メモリ | 0.40% / 24.43 MiB | 0.40% / 24.91 MiB | 0.35% / 24.92 MiB |
| REST CPU / メモリ | 0.16% / 109.3 MiB | 0.18% / 109.3 MiB | 0.15% / 109.3 MiB |
| REST health | apiNode/db up | apiNode/db up | apiNode/db up |

MongoDBの上限表示7 GiBに対し最終約68.3%、Swapなし。最終累積BlockIO read/writeはDB165/20.7 GB、Client43.3/53.5 GB、Broker229/291 MB、REST182/75.3 MB。丸め済み累積値であり、通常ノード活動と調査の寄与を分離できない。REST height=3931231、finalizedHeight=3931200、差31。初回3931136/3931112から進行し、直前の差分結果とも整合する。ネットワーク先端との同期差や既存同期監視の状態は独立確認していない。最終状態の資源・healthには暫定ガードに該当する観測なし。各拡大試験直後の状態・実行中ピークを遡及して確認したものではない。

### 判定

TestnetのP0-07主要調査を完了とする。初期設定候補は30分周期（10分等に変更可能）、Heightチャンク2000、batchSize500、pool2、1ジョブ・順次処理、チャンク間100ms、20分実行予算を維持。実機診断の低Tx密度サンプルで得た根拠であり、本番値の確定や性能保証ではない。2000超・全週・全履歴等への追加拡大は行わない。

未確認事項は高Tx密度・逐次カーソル・接続再利用・DB内部走査量・計測中ピーク・各拡大試験直後の資源・時間遅延/長期代表性・中間統計マージ・複数実確定差分と一括の直接比較・障害分岐・永続原子性・保存/出力負荷。Phase 1以降の検証計画とP0-08の判定に引き継ぐ。Mainnetは独立してP0-01から確認する。Phase 0全体完了ではない。基本設計・調査コード変更なし。

## 21. Mainnet P0-07開始・事前負荷確認（2026-11-28）

P0-01〜06のMainnet主要調査完了。P0-01で候補OSユーザーの直接loopback接続、共通ホストとMainnetデータFS（52%使用）、MongoDB上限表示7 GiB・使用4.585 GiBを確認済み。負荷試験前に現在の資源状況を再確認する。同居Testnetへの影響も評価対象とするため、既存運用者権限で両系統のDB/client/broker/RESTの短時間サンプルを取得する。Report用ユーザーへDocker権限は追加しない。

```bash
free -h
cat /proc/loadavg
vmstat 1 6
timeout 15s docker stats --no-stream \
    --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}} {{.BlockIO}}' \
    symbol-db-1 symbol-client-1 symbol-broker-1 symbol-rest-api-1 \
    testnet-db-1 testnet-client-1 testnet-broker-1 testnet-rest-api-1
docker exec symbol-db-1 df -h /data/db
for port in 53000 63000; do
    echo "=== REST port ${port} ==="
    curl --noproxy '*' -fsS --connect-timeout 5 --max-time 15 \
        "http://127.0.0.1:${port}/node/health"
    echo
    curl --noproxy '*' -fsS --connect-timeout 5 --max-time 15 \
        "http://127.0.0.1:${port}/chain/info" |
    python3 -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps({"height":d["height"],"finalizedHeight":d["latestFinalizedBlock"]["height"]}))'
done
```

既存監視で両ネットワークの同期状態を運用者が確認する。4節の暫定ガードを共通ホストと両DBに適用し、異常時は拡大を見送る。基準結果確認後、既存 --height-range 5991741 5991840（100 Height、既確認のStandalone、Complete、Padding、Importanceを含む）を最初の測定候補とする。実確定上限の再確認と既存のTx1000文書上限を維持し、負荷に応じて順次10/30分相当・500/2000 Height候補・分割・実確定差分へ進む。500/2000等の固定モードは現時点でTestnet専用のため、後段でMainnetの範囲を明示して対応させる。未確認の性能を保証せず、全週・全履歴取得なし。基本設計・調査コード変更なし。

## 22. Mainnet P0-07-1 基準負荷の実測・100 Height開始条件（2026-11-28）

運用者提供結果。共通ホストRAM23 GiB、used13 GiB、free9.4 GiB、buff/cache1.4 GiB、available10 GiB、swapなし。load average 0.52/0.47/0.46。vmstat初行を除く5サンプルはidle96%、wa0%、steal0%。データFSは1.2 TiB級、579G使用、550G空き、52%使用。

| コンポーネント | CPU | メモリ使用/上限表示 | 累積BlockIO read/write |
|---|---:|---|---|
| Mainnet DB | 0.63% | 4.477/7 GiB | 191/26.9 GB |
| Mainnet Client | 5.16% | 1.308/23.46 GiB | 146/155 GB |
| Mainnet Broker | 0.31% | 177.6 MiB/23.46 GiB | 23.8/190 MB |
| Mainnet REST | 0.19% | 102.6 MiB/23.46 GiB | 70.9/34.6 MB |
| Testnet DB | 1.37% | 4.777/7 GiB | 165/20.8 GB |
| Testnet Client | 5.76% | 568.4 MiB/23.46 GiB | 43.3/53.5 GB |
| Testnet Broker | 0.36% | 24.92 MiB/23.46 GiB | 230/291 MB |
| Testnet REST | 0.15% | 109.6 MiB/23.46 GiB | 182/75.4 MB |

DB上限表示比はMainnet約64.0%、Testnet約68.2%。両RESTともapiNode/db up。Mainnet height5991989/finalized5991964（差25）、Testnet3931274/3931248（差26）。以前の観測から両チェーンが進行。短時間観測の資源・healthは4節の暫定ガード内。既存監視での再同期・先端との同期差は独立確認していない。運用者が両ネットワークの同期・健康正常を確認する条件で100 Heightへ進む。BlockIOは丸め済み累積値。

### Mainnet P0-07-2

既存の明示Mainnet対応 --height-range を使用。対象5991741〜5991840の100 Heightと直前参照5991740。P0-04で照合済みの5991789（非ゼロPadding）、5991795（Complete/Embedded）、5991799（Standalone）、5991840（Importance）を含む。Bondedが含まれるとは仮定しない。確定上限を再確認し、既存索引・queryPlannerガード、5秒maxTimeMS、単一バッチ、Tx1000文書上限、有限プロセスを維持。取得プロセス時間・クエリ計測・EJSON量・RSS・各プロトコル照合を記録する。Mainnetの100 Heightモード実機未検証。

```bash
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 \
    --height-range 5991741 5991840
```

測定直後に21節の両ネットワーク基準負荷・REST確認を再実施する。短時間サンプルは取得中ピークを証明しない。両ネットワークの健康・同期・資源悪化、件数上限、検証不一致、タイムアウト、想定外計画で停止し、自動拡大しない。100 Height結果と直後状態を確認してから10/30分相当へ移る。基本設計・調査コード変更なし。

## 23. Mainnet P0-07-2 100 Height限定取得の実測（2026-11-28）

運用者提供結果。候補OSユーザーから明示Mainnet・直接loopback接続。固定確定上限5991964、対象5991741〜5991840、100ブロック、result=pass。S/A/E=8/2/8、T/O/V=10/16/18。空93、Tx含有7、Importance1、Aggregate Complete2、Cosignature0、最大Tx文書数/ブロック5。総ブロックサイズ40658 bytes、Tx間padding合計21 bytes、手数料265114最小単位。既存のプロトコル照合・index連続性・クエリ計画ガードを通過。

| 対象 | index | explain ms | find ms | 行数 |
|---|---|---:|---:|---:|
| blocks | block.height_-1 | 27 | 14 | 101 |
| transactions | meta.height_-1 | 4 | 5 | 18 |

直前参照1行を含むblocks101行。identitySeconds=0.810788、queryProcessSeconds=0.722398、validationSeconds=0.008941、totalSeconds=1.542133、EJSON87365 bytes、Python最大RSS26940 KiB、子プロセス最大RSS219592 KiB。

5節のTestnet 100 Height（Tx文書1件、全体1.481199秒、EJSON79321 bytes、Python26408 KiB、子216152 KiB）と比較して、MainnetはTx文書18件・全体約1.54秒で同程度の時間規模。異なるサンプル・時点・キャッシュ状態の単発計測であり、速度差の有意性や高Tx密度での性能を主張しない。find時間はクライアント側計測、EJSONはBSON転送量と異なり、子RSSはプロセスツリー合計でない。取得中ピークとDB内部走査量は未測定。

100 Height限定取得自体は合格。21節と同じ両ネットワークのホスト/コンテナ/データFS/REST状態の取得後確認は未提供であり、拡大は保留する。既存運用者が状態を確認し、問題なければ次はTestnetと同じ2026-11-22 00:00 JSTを終点とする10分/30分区間の実Height境界を解決する。安全条件と上限を維持。基本設計・調査コード変更なし。

## 24. Mainnet P0-07-2 取得後状態の確認（2026-11-28）

運用者提供結果。ホストRAM23 GiB、used13 GiB、free9.3 GiB、buff/cache1.5 GiB、available10 GiB、swapなし。vmstat初行を除く5サンプルはidle95〜96%、wa0%、steal0%。

| コンポーネント | CPU | メモリ使用/上限表示 | 累積BlockIO read/write |
|---|---:|---|---|
| Mainnet DB | 1.54% | 4.480/7 GiB | 191/26.9 GB |
| Mainnet Client | 11.16% | 1.309/23.46 GiB | 146/155 GB |
| Mainnet Broker | 0.97% | 177.1 MiB/23.46 GiB | 23.8/190 MB |
| Mainnet REST | 0.16% | 102.6 MiB/23.46 GiB | 70.9/34.6 MB |
| Testnet DB | 1.01% | 4.777/7 GiB | 165/20.8 GB |
| Testnet Client | 6.25% | 568.5 MiB/23.46 GiB | 43.3/53.5 GB |
| Testnet Broker | 0.44% | 24.43 MiB/23.46 GiB | 230/291 MB |
| Testnet REST | 0.15% | 109.6 MiB/23.46 GiB | 182/75.5 MB |

22節の基準と比較しavailableは10 GiBで同じ。Mainnet DBの表示メモリ増加は0.003 GiB、上限比64.0%、Testnetは68.2%。Mainnet Client CPUは5.16%から11.16%へ変化したが、調査への因果帰属はできない。丸め済み累積BlockIOから調査固有I/Oを分離できない。両RESTはapiNode/db up。Mainnet height5991994/finalized5991964（差30）、Testnet3931277/3931264（差13）。両チェーンの進行を確認。データFSは22節の52%使用を直近基準として参照し、今回は再測定していない。実行中ピーク、既存監視による同期確認、ネットワーク先端との差は未確認。

100 Height限定測定と取得後短時間状態確認を合格とし、運用者が引き続き両系統の同期・資源正常を確認する条件で次へ進む。負荷に影響がないという保証ではない。

## 25. Mainnet P0-07-3 10分・30分相当の日時境界解決

Testnetと同じ2026-11-22 00:00 JSTを共通終点として、直前10分と30分の実Height範囲を解決する。既存Mainnet対応の境界ツールを使用し、週全体の取得や目標間隔からのHeight推定はしない。チェーン照合、確定上限、固定索引・各境界1文書、有限タイムアウトを維持。現在のepochAdjustmentによる診断用変換であり、過去設定適用履歴の証明とは区別する。

```bash
timeout 200s python3 tools/phase0/inspect_period_boundary.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 \
    --start 2026-11-21T23:50:00+09:00 --end 2026-11-22T00:00:00+09:00

timeout 200s python3 tools/phase0/inspect_period_boundary.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 \
    --start 2026-11-21T23:30:00+09:00 --end 2026-11-22T00:00:00+09:00
```

両方pass、非空・各100 Height以内、同じ終了Heightで10分範囲が30分範囲に包含されることを確認後、実測Height範囲で取得・照合・性能計測を行う。異常、空範囲、件数上限超過時は自動拡大しない。500/2000 Height試験は後段で判断する。基本設計・調査コード変更なし。

## 26. Mainnet P0-07-3 日時境界の実機結果（2026-11-28）

運用者提供結果。明示Mainnet・直接loopback接続。10分・30分ともresult=pass、boundaryRestMatch=true、boundaryAdjacencyMatch=true、simulated=false。epochAdjustment=1615853185秒、実確定上限5991964、最新観測確定epoch4163/point6、最古Height1/epoch1/point1。

| 対象（JST、終了除外） | Symbol timestamp範囲 ms | 開始直前 | 開始Height | 終了Height | 終了直後 | 期待件数 |
|---|---|---:|---:|---:|---:|---:|
| 2026-11-21 23:50〜翌00:00 | [179419415000,179420015000) | 5972215 | 5972216 | 5972234 | 5972235 | 19 |
| 2026-11-21 23:30〜翌00:00 | [179418215000,179420015000) | 5972173 | 5972174 | 5972234 | 5972235 | 61 |

開始以上の最初の時刻は10分側23:50:13.914 JST、30分側23:30:10.728 JST。共通の最後23:59:53.762、終了直後は翌00:00:02.088。10分範囲は30分範囲に包含され、共通終了境界を確認。30分範囲は前半42 Height（5972174〜5972215）と後半19 Heightに分割できる。Testnetの同一日時サンプルは19/62 Height。期待件数であり、対象範囲全件の連続性・Tx完全性は次の取得で確認する。単発過去サンプルであり周期別件数の上限や長期代表性、過去設定の適用根拠を保証しない。

### P0-07-3 実Height範囲の取得

24節の状態確認後、既存監視と現在資源が正常で4節の暫定ガードに該当しない場合、候補OSユーザーで以下を順次実行する。両試験とも100 Height以内、Tx1000文書上限、チェーン照合、確定上限再確認、固定索引/投影、5秒maxTimeMS、有限タイムアウトを維持。先行試験が失敗したら後続を実行しない。先行試験後の負荷・健康悪化時も停止する。

```bash
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 \
    --height-range 5972216 5972234

timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 \
    --height-range 5972174 5972234
```

取得後に両ネットワークの資源・REST健康状態を確認する。DB側内部走査量、測定中ピーク、実PyMongoカーソル、永続状態は未検証。前半42 Heightの加算一致試験は両範囲の結果を確認した後に行う。500/2000 Heightへの拡大は結果・負荷確認まで保留。日時境界解決と取得は別実行であり、本体での世代・境界一致確認が必要。基本設計・調査コード変更なし。

## 27. Mainnet P0-07-3 10分・30分範囲取得実測（2026-11-28）

運用者提供結果。明示Mainnet・直接loopback接続、両試験の実確定上限5991964、result=pass。対象19/61 Heightは26節の期待件数に一致。10分側は通常空19、30分側は通常空60、Tx含有1、Importanceはいずれも0。30分側のAggregate Complete(16705) 1、Embedded 1、Cosignature 1、S/A/E=0/1/1、T/O/V=1/1/2、最大Tx文書数/ブロック2、手数料59200最小単位。10分側のTx・手数料は0。両側padding0、ブロックサイズ合計7144/23336 bytes。既存の構造・件数・サイズ・手数料・index連続性・クエリ計画ガードを通過。

| 測定項目 | 10分 | 30分 |
|---|---:|---:|
| blocks explain ms / find ms / rows | 16 / 7 / 20 | 18 / 12 / 62 |
| transactions explain ms / find ms / rows | 3 / 2 / 0 | 4 / 7 / 2 |
| identitySeconds | 0.632179 | 0.785609 |
| queryProcessSeconds | 0.579791 | 0.607863 |
| validationSeconds | 0.003277 | 0.007258 |
| totalSeconds | 1.215252 | 1.400738 |
| EJSON bytes | 15950 | 49648 |
| Python max RSS KiB | 26240 | 26648 |
| children max RSS KiB | 217840 | 218128 |

blocksは直前参照1行を含む。Testnet同一日時範囲は19/62 Height、両方Tx文書0、全体1.425904/1.322674秒。Mainnetも今回の低Tx密度サンプルで約1.2〜1.4秒で完了し、通常取得周期30分（10分等へ設定可能）を初期候補として維持する。単発・キャッシュ/負荷差のある比較であり長期性能、高Tx密度、実装後の周期保証ではない。取得中ピーク、DB内部走査量、取得後資源状態、実PyMongo/永続化は未確認。

## 28. Mainnet 小範囲分割取得の加算一致試験

30分側の先頭42 Height（5972174〜5972215）を追加取得し、既測後半19 Height・一括61 Heightと加算項目を照合する。既存監視と現在の資源・REST状態が正常で暫定ガードに該当しない場合のみ、候補OSユーザーで実行する。既存の100 Height/Tx1000文書上限を維持。

```bash
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 \
    --height-range 5972174 5972215
```

期待値は42ブロック、空41、S/A/E=0/1/1、T/O/V=1/1/2、Complete1、Cosignature1、Importance0、padding0、blockSize16192 bytes、totalFee59200、最大Tx文書数/ブロック2。いずれも既測一括・後半から算出した期待値で、前半の実測ではない。最大値は分割間のmaxで比較する。加算一致は全中間統計のマージ、別実行間の境界Hash同一性、原子的な永続化を保証しない。後半はTx空のため両分割にTxを含む試験は別途必要。

その後、両ネットワークの取得後負荷・REST状態を24節と同様に再確認する。異常時は停止し500/2000 Heightへ進まない。データFSの直近確認値は52%使用で、状況が変化した場合は再確認する。次の拡大は前半結果と負荷の確認後に決定する。基本設計・調査コード変更なし。

## 29. Mainnet 小範囲分割取得の実測・加算照合（2026-11-28）

運用者提供結果。明示Mainnet・直接loopback接続。確定上限5991984、対象5972174〜5972215、42 Height、result=pass。28節の期待値に全項目一致。既測後半19 Height・一括61 Heightとの比較結果を以下に示す。

| 項目 | 前半実測 | 後半実測 | 一括実測 |
|---|---:|---:|---:|
| ブロック数 | 42 | 19 | 61 |
| 空ブロック数 | 41 | 19 | 60 |
| Standalone | 0 | 0 | 0 |
| Aggregate | 1 | 0 | 1 |
| Embedded | 1 | 0 | 1 |
| T/O/V | 1/1/2 | 0/0/0 | 1/1/2 |
| Complete(16705) | 1 | 0 | 1 |
| Cosignature | 1 | 0 | 1 |
| Importance | 0 | 0 | 0 |
| Padding bytes | 0 | 0 | 0 |
| Block size bytes | 16192 | 7144 | 23336 |
| Fee (最小単位) | 59200 | 0 | 59200 |
| 最大Tx文書数/ブロック | 2 | 0 | 2 |

加算項目は全て一致、最大Tx文書数はmaxによる一致。blocks explain/find=23/13 ms、43行（直前参照1含む）、transactions=5/6 ms、2行。identitySeconds=0.879232、queryProcessSeconds=0.751185、validationSeconds=0.004628、totalSeconds=1.635053、EJSON34866 bytes、Python最大RSS26440 KiB、子プロセス最大RSS218264 KiB。

一括・後半の確定上限5991964から進行したが、対象の終点5972234は両方の確定上限以内。別実行間のHash・投影文書そのものの同一性は今回直接比較していない。加算項目と最大値の一致に限定した合格であり、全中間統計マージ、非空両分割、永続原子性は未検証。低Tx密度単発測定であり長期性能を保証しない。

次は21節/24節と同じ両ネットワークの資源・REST状態確認。100 Height後の基準は24節。取得中ピークと現在の取得後状態は未測定。両系統の同期・健康正常と4節の暫定ガード内を確認してから500 Heightへの拡大を判断する。現段階で500/2000 Heightの実行は行わない。基本設計・調査コード変更なし。

## 30. Mainnet 小範囲分割試験後の状態確認（2026-11-28）

運用者提供結果。ホストRAM23 GiB、used13 GiB、free9.3 GiB、buff/cache1.6 GiB、available10 GiB、swapなし。vmstat初行を除く5サンプルはidle95〜96%、wa0%、steal0%。

| コンポーネント | CPU | メモリ使用/上限表示 | 累積BlockIO read/write |
|---|---:|---|---|
| Mainnet DB | 1.09% | 4.479/7 GiB | 191/26.9 GB |
| Mainnet Client | 6.11% | 1.309/23.46 GiB | 146/155 GB |
| Mainnet Broker | 0.42% | 177.4 MiB/23.46 GiB | 23.8/190 MB |
| Mainnet REST | 0.30% | 103.5 MiB/23.46 GiB | 71.3/34.7 MB |
| Testnet DB | 1.03% | 4.777/7 GiB | 165/20.8 GB |
| Testnet Client | 5.70% | 568.9 MiB/23.46 GiB | 43.3/53.5 GB |
| Testnet Broker | 0.34% | 25.16 MiB/23.46 GiB | 230/291 MB |
| Testnet REST | 0.19% | 109.6 MiB/23.46 GiB | 182/75.5 MB |

DB上限表示比はMainnet約64.0%、Testnet約68.2%。22/24節と比較してavailable10 GiBを維持、DB表示メモリの継続的増加は観測されない。両REST apiNode/db up。Mainnet height5992008/finalized5991984（差24）、Testnet3931290/3931264（差26）。両チェーンが進行。データFSは22節の52%使用を直近基準として参照し再測定なし。累積BlockIOの変化は調査固有負荷と断定しない。取得中ピーク・既存監視での同期状態・ネットワーク先端との差は独立確認していない。観測値は暫定ガード内。運用者が同期・資源状態を正常と確認する条件で500 Heightへ進む。

## 31. Mainnet P0-07 500 Height限定取得条件

コミット `7d584f8631aa1d453b30cd7efbc49f90101001a0` で既存 --range-500 にMainnet専用固定範囲5991441〜5991940（500 Height、直前参照5991440）を追加。既測100 Height（5991741〜5991840）を包含し、Standalone、Complete/Embedded、Importance、非ゼロpaddingの実例を含む。終了Heightは直近の確認済み確定上限5991984以下。Bondedの包含・範囲全体のTx密度は未確認。Testnet固定範囲は変更しない。Mainnetの固定100/2000およびsplit-checkは引き続き拒否。明示範囲モードの100 Height上限・ライブ差分上限も維持する。

既存の明示ネットワーク・確認済みloopbackポート制限、チェーン照合、実確定上限再確認、既存索引のqueryPlannerガード、固定投影、5秒maxTimeMS、順次取得、ブロック501文書・Tx1000文書上限（1001で検出停止）、単一バッチ、有限タイムアウトを維持。追加モードのMainnet実機検証は未実施。EJSON16 MiBチェックは取得後ガードであり、厳密なメモリ上限ではない。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 \
    --range-500
```

取得後、両ネットワークの資源・REST状態を再確認し、結果と負荷を見て2000 Heightへの拡大を判断する。異常・失敗・上限超過で停止し自動拡大なし。500 Height単一バッチは本体の逐次カーソルやbatchSize500の性能保証ではない。取得中ピーク、高Tx密度、DB内部走査量、永続状態等は未検証として残す。基本設計変更なし。

## 32. Mainnet 500 Height限定取得実測（2026-11-28）

運用者提供結果。明示Mainnet・直接loopback接続、実確定上限5991984、対象5991441〜5991940、500 Height、result=pass。S/A/E=12/2/8、T/O/V=14/20/22。空489、Tx含有11、Importance1、Aggregate Complete2、Cosignature0、最大Tx文書数/ブロック5。総ブロックサイズ192115 bytes、Tx間padding21 bytes、手数料553150最小単位。既存の構造・件数・サイズ・手数料・連続性・クエリ計画ガードを通過。

| 対象 | index | explain ms | find ms | 行数 |
|---|---|---:|---:|---:|
| blocks | block.height_-1 | 26 | 25 | 501 |
| transactions | meta.height_-1 | 7 | 6 | 22 |

blocksは直前参照1行を含む。identitySeconds=0.854102、queryProcessSeconds=0.800412、validationSeconds=0.022103、totalSeconds=1.676623、EJSON400340 bytes、Python最大RSS30292 KiB、子プロセス最大RSS225336 KiB。

23節のMainnet 100 Height（全体1.542133秒、Python26940 KiB、子219592 KiB）と比較し、範囲5倍で全体時間は約8.7%増加、Python RSSは3352 KiB増加。12節のTestnet 500 Height（Tx文書36、全体1.398323秒、EJSON406943 bytes、Python29952 KiB、子224376 KiB）と同程度の時間・メモリ規模。単発の低Tx密度・キャッシュ/負荷状態非統一の比較であり、性能の線形外挿、ノード負荷への無影響、高Tx密度や長期性能を保証しない。子RSSはプロセスツリー全体の合計ピークではない。

500 Height限定取得は合格。取得後の両ネットワークの資源・REST状態は未提供。21/24/30節と同様に再確認し、4節の暫定ガード内かつ既存同期監視正常の場合に限り2000 Heightへの拡大を判断する。データFSは22節の直近測定値を参照し、状態変化時は再測定する。取得中ピーク、DB内部走査量、逐次カーソル、永続状態は未検証。基本設計・調査コード変更なし。

## 33. Mainnet 500 Height取得後の状態確認（2026-11-28）

運用者提供結果。ホストRAM23 GiB、used13 GiB、free9.2 GiB、buff/cache1.6 GiB、available10 GiB、swapなし。vmstat初行を除く5サンプルはidle96/96/93/96/96%、wa0%、steal0%。

| コンポーネント | CPU | メモリ使用/上限表示 | 累積BlockIO read/write |
|---|---:|---|---|
| Mainnet DB | 0.86% | 4.478/7 GiB | 191/26.9 GB |
| Mainnet Client | 5.51% | 1.309/23.46 GiB | 146/155 GB |
| Mainnet Broker | 0.28% | 177.4 MiB/23.46 GiB | 23.8/190 MB |
| Mainnet REST | 0.28% | 103.5 MiB/23.46 GiB | 71.3/34.7 MB |
| Testnet DB | 0.79% | 4.776/7 GiB | 165/20.8 GB |
| Testnet Client | 5.54% | 569 MiB/23.46 GiB | 43.3/53.5 GB |
| Testnet Broker | 0.45% | 25.17 MiB/23.46 GiB | 230/291 MB |
| Testnet REST | 0.16% | 109.6 MiB/23.46 GiB | 182/75.6 MB |

DB上限表示比はMainnet約64.0%、Testnet約68.2%。available10 GiBを維持し、22/24/30節の観測との比較でDB表示メモリの継続的増加は観測されない。両REST apiNode/db up。Mainnet height5992017/finalized5991984（差33）、Testnet3931298/3931276（差22）。両チェーンの進行を確認。データFSは22節の52%使用を直近基準として参照し、再測定していない。累積BlockIOから調査固有のI/Oを分離できない。実行中ピーク・ネットワーク先端との差・既存監視の同期状態は独立確認していない。観測した資源・healthは暫定ガード内。運用者が両系統の同期・資源正常を確認する条件で2000 Heightへ進む。

## 34. Mainnet 2000 Height限定取得条件

コミット `01cc46cafff54c9d3bd5a91351f25ae778cb6fd5` で既存 --range-2000 にMainnet専用固定範囲5989941〜5991940（2000 Height、直前参照5989940）を追加。既測500 Heightの終点を維持し先頭側を1500 Height拡大、既測100/500 Heightを包含する。終点は確認済み確定上限5991984以下。拡大範囲のTx密度・種別は未確認。Testnet固定範囲は変更しない。Mainnetの固定100およびsplit-checkは引き続き拒否し、明示範囲とライブ差分の100 Height上限を維持する。

既存の明示ネットワーク・確認済みloopbackポート制限、チェーン照合、実確定上限、固定投影、既存索引queryPlannerガード、5秒maxTimeMS、順次取得、ブロック2001文書（直前参照含む）・Tx1000文書上限（1001で検出停止）、単一バッチ、有限タイムアウトを維持。EJSON16 MiBチェックは取得後ガードで厳密なメモリ上限ではない。追加モードは実機未検証。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 \
    --range-2000
```

取得後に両ネットワークの資源・REST状態を再確認する。異常・失敗・上限超過時は停止、自動拡大なし。2000超・週全体・全履歴の追加性能試験は行わない。結果を確認して非空両分割の投影・境界・統計一致検証と実確定差分検証へ進む。今回の単一バッチは本体の逐次カーソル性能保証ではない。高Tx密度、内部走査量、取得中ピーク、永続原子性等は後続検証に残す。基本設計変更なし。

## 35. Mainnet 2000 Height限定取得実測（2026-11-28）

運用者提供結果。明示Mainnet・直接loopback接続、実確定上限5991984、対象5989941〜5991940、2000 Height、result=pass。S/A/E=52/4/16、T/O/V=56/68/72。空1951、Tx含有49、Importance3、Aggregate Complete4、Cosignature0、最大Tx文書数/ブロック8。総ブロックサイズ767023 bytes、Tx間padding21 bytes、手数料1925404最小単位。既存の構造・件数・サイズ・手数料・連続性・クエリ計画ガードを通過。

| 対象 | index | explain ms | find ms | 行数 |
|---|---|---:|---:|---:|
| blocks | block.height_-1 | 24 | 36 | 2001 |
| transactions | meta.height_-1 | 4 | 3 | 72 |

blocksは直前参照1行を含む。identitySeconds=0.645703、queryProcessSeconds=0.709106、validationSeconds=0.078398、totalSeconds=1.433212、EJSON1590545 bytes、Python最大RSS43288 KiB、子プロセス最大RSS244320 KiB。

| Mainnet範囲 | Tx文書 | block find ms | validation秒 | total秒 | EJSON bytes | Python RSS KiB | 子RSS KiB |
|---|---:|---:|---:|---:|---:|---:|---:|
| 100 | 18 | 14 | 0.008941 | 1.542133 | 87365 | 26940 | 219592 |
| 500 | 22 | 25 | 0.022103 | 1.676623 | 400340 | 30292 | 225336 |
| 2000 | 72 | 36 | 0.078398 | 1.433212 | 1590545 | 43288 | 244320 |

Testnet既測2000 HeightはTx文書42、全体1.895226秒、EJSON1577483 bytes、Python最大RSS42652 KiB、子プロセス最大RSS236200 KiB。両ネットワークの限定2000 Height取得は合格。キャッシュ・実行時負荷・Tx密度が統一されていない単発測定であり、範囲拡大による高速化、性能の線形外挿、高Tx密度性能は主張しない。子RSSはプロセスツリー全体の合計ピークではない。

初期2000 Heightチャンク候補を維持する根拠が追加されたが、本番設定の確定ではない。診断は単一バッチであり、本体の逐次カーソルbatchSize500・接続再利用・永続保存・実行予算の性能検証とは区別する。2000超への拡大、週全体・全履歴の取得は行わない。

次に21/24/30/33節と同じ両ネットワークの資源・REST状態を再確認する。取得後状態・実行中ピークは現時点で未提供。4節の暫定ガード内かつ既存同期監視正常を確認してから、Mainnetの非空両分割の投影・境界参照・統計一致検証と実確定差分検証へ移行する。非空両分割の固定範囲は既測100 Height内のTx含有実例に基づいて選定する。永続チェックポイント原子性、DB内部走査量、高Tx密度、全中間統計マージは後続検証に残す。基本設計・調査コード変更なし。

## 36. Mainnet 2000 Height取得後の状態確認（2026-11-28）

運用者提供結果。ホストRAM23 GiB、used13 GiB、free9.2 GiB、buff/cache1.6 GiB、available10 GiB、swapなし。vmstat初行を除く5サンプルはidle96/96/96/95/94%、wa0%、steal0%。

| コンポーネント | CPU | メモリ使用/上限表示 | 累積BlockIO read/write |
|---|---:|---|---|
| Mainnet DB | 1.60% | 4.478/7 GiB | 191/26.9 GB |
| Mainnet Client | 64.93% | 1.309/23.46 GiB | 146/155 GB |
| Mainnet Broker | 0.44% | 176.7 MiB/23.46 GiB | 23.8/190 MB |
| Mainnet REST | 3.75% | 103.5 MiB/23.46 GiB | 71.3/34.7 MB |
| Testnet DB | 8.09% | 4.776/7 GiB | 165/20.8 GB |
| Testnet Client | 61.20% | 568.5 MiB/23.46 GiB | 43.3/53.5 GB |
| Testnet Broker | 1.01% | 24.18 MiB/23.46 GiB | 230/291 MB |
| Testnet REST | 1.61% | 109.9 MiB/23.46 GiB | 182/75.6 MB |

available10 GiB、DBメモリ表示比Mainnet約64.0%、Testnet約68.2%を維持。両REST apiNode/db up。Mainnet height5992022/finalized5992004（差18）、Testnet3931303/3931276（差27）。両チェーンが進行。データFSは22節の52%使用を直近基準として参照し、再測定していない。今回のホストvmstatとメモリ・REST観測は暫定ガード内。一方、両ClientおよびTestnet DBのCPU表示が前回より上昇。Docker CPUは論理CPU1基を100%とする尺度であり、vmstatとは計測区間が異なる。単発取得後観測から調査への因果帰属・継続性は判断できない。累積BlockIOの丸め表示から調査固有I/Oを分離できない。実行中ピーク、既存同期監視・ネットワーク先端との差も独立未確認。

範囲別限定性能測定を終了し、2000超には拡大しない。次の限定試験前に短時間の再観測でCPU上昇が継続していないことを確認し、運用者が両系統の同期・健康・資源正常を確認する。継続上昇や異常時は原因確認まで保留する。負荷に影響がなかったとは認定しない。

## 37. Mainnet 非空両分割・模擬確定上限の照合条件

コミット `1afe5f2c3c3e39c2cf6eb7964e1c607a70031885` で既存 --split-check を明示Mainnetにも対応。固定範囲は23節で確認済みの100 Height。前半に5991789（非ゼロpadding）、後半に5991795（Complete/Embedded）および5991799（Standalone）を含むよう、各50 Heightに分割する。既知のTx含有実例により両分割が非空になることを期待するが、実機で検証する。

| 取得 | Height範囲 | 模擬確定上限 | 直前参照 |
|---|---|---:|---:|
| 一括 | 5991741〜5991840 | 5991840 | 5991740 |
| 前半 | 5991741〜5991790 | 5991790 | 5991740 |
| 後半 | 5991791〜5991840 | 5991840 | 5991790 |

チェーン照合・実確定上限（全範囲以上）を確認し、既存の読み取り制約、各範囲最大100 Height、Tx1000文書上限、既存索引・固定投影・queryPlanner、5秒maxTimeMS、同一mongoshプロセスでの順次取得を維持。取得対象は延べ200 Height、参照込み203文書。JavaScript側の取得とPython側の模擬上限・期待範囲を同一の固定lo/hiと中点から導出し、Testnetの既存範囲・判定条件も維持する。Mainnetの固定range-100は拒否のまま、明示範囲とライブ差分100 Height上限は変更なし。結果は投影文書、境界参照、Tx ObjectId集合、Height別統計、index連続性、両分割非空、プロトコル照合の7条件全てtrueを要求する。追加コードは実機未検証。

36節のCPU上昇が継続していないこと、同期・資源・REST正常を再確認した場合のみ候補OSユーザーで実行する。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 --split-check
```

結果不一致、異常、上限超過時は停止。模擬上限は実ノードの確定状態を変更しない。実確定差分・永続原子性・全中間統計のマージとは区別する。試験後に実確定差分へ進む前の健康・負荷を確認する。基本設計変更なし。

## 38. Mainnet 非空両分割・模擬確定上限の照合実測（2026-11-28）

運用者提供結果。実確定上限5992004、simulated=true。一括5991741〜5991840、前半5991741〜5991790、後半5991791〜5991840。模擬確定上限は一括/後半5991840、前半5991790。対象ブロック数100=50+50、Tx文書数18=12+6。allProtocolChecks、blockProjectionMatch、boundaryReferenceMatch、transactionProjectionMatch、perHeightStatisticsMatch、indexContinuityMatch、nonemptyBothPartsの全7条件true、result=pass、totalSeconds=1.494576。

Testnetの16節（Tx文書27=24+3、全体1.436134秒、全7条件true）と合わせ、両ネットワークで一括・非空両分割の投影文書、境界参照、Tx集合の非重複一致、Height別検証行の一致が成立した。実確定状態を変更した試験ではなく、模擬確定上限での限定照合である。実確定上限進行による差分、全中間統計マージ、永続チェックポイント更新・障害再開・二重加算防止の原子性は未検証。単発測定の時間差から性能優劣を判断しない。36節のCPU上昇に対する再観測結果および今回取得後の資源/REST状態は未提供であり、正常化を認定しない。

## 39. Mainnet 実確定上限による差分・空差分の検証条件

17節の既存モードを使用し、明示Mainnet・確認済みloopback REST53000/Mongo27017で実行する。調査コード変更なし。両ネットワークの資源・REST状態を確認し、36節のCPU上昇が継続していないこと、4節の暫定ガード内かつ既存同期監視正常であることを条件とする。継続上昇・異常時は原因確認まで保留。

候補OSユーザーで実確定境界の識別値を取得する。

```bash
timeout 120s python3 tools/phase0/inspect_chain_identity.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 --fingerprints
```

result=pass、networkIdentifier=104、各チェーン照合trueを確認し、実測finalizedHeightとanchorFingerprintを旧境界として使用する。Chain IDはP0-03のMainnet識別値と照合する。識別値は診断比較用であり署名/認証ではない。次の差分モードは旧境界のREST/MongoDB照合とフィンガープリント一致を要求する。実確定上限が同じ場合はempty_delta、blocks=0、rangeQueries=0（点検索は実行）。進行している場合は旧Height+1〜新確定上限の差分のみ取得し、既存プロトコル検証と直前・末尾フィンガープリント一致を確認する。100 Height超はdeferredで範囲検索なし、不一致・逆行は失敗。成功時の新境界のみ次回候補とする。有限の手動試験とし、自動待機/再試行/拡大や永続状態への書込は行わない。最初の実測境界取得後に具体引数を確定する。空・非空差分を観測できた範囲で記録し、未観測条件を成功扱いしない。基本設計変更なし。

## 40. Mainnet 実確定境界取得実測（2026-11-28）

運用者提供結果。明示Mainnet・候補OSユーザーによる直接loopback接続。networkIdentifier=104、実確定Height5992004、epoch4163/point8、Hash長32 bytes、result=pass。generationHashSeedMatch、nemesisBlockMatch、restFinalizedHashMatch、mongoFinalizedBlockMatch、mongoFinalizedRecordMatchの全5条件true。Chain IDはP0-03のMainnet実測値と一致（会話内の提供値で照合）。境界フィンガープリント生成成功。識別値そのものは既存記録方針に従いリポジトリへ保存しない。

実測Height5992004と対応するanchorFingerprintを既存 --live-delta の旧境界に指定する。新確定上限が同じならempty_delta、blocks=0、rangeQueries=0、旧識別値維持を期待する。進行していれば5992005から新確定上限までの1〜100 Heightのみ取得し、直前・末尾の識別値一致と既存のプロトコル検証を要求する。100 Height超はdeferred、自動拡大なし。空差分・非空差分のいずれもまだ未検証。正常な成功結果のみ次の診断チェックポイント候補とし、永続保存はしない。先行CPU上昇の継続有無、分割試験後の負荷確認結果は未提供。39節の同期・健康・資源確認条件を維持。基本設計・調査コード変更なし。

## 41. Mainnet 実確定空差分の実機結果（2026-11-28）

運用者提供結果。明示Mainnet・候補OSユーザーによる直接loopback接続。40節の実測旧境界5992004と対応フィンガープリントを指定。previousHeight=finalizedHeight=5992004、blocks=0、rangeQueries=0、checkpointFingerprintは40節のanchorFingerprintと一致、simulated=false、result=pass、status=empty_delta。旧境界と現確定上限の同一性照合後、blocks/transactions範囲検索を省略できた。REST・点検索を省略する意味ではない。識別値の実値はリポジトリに保存しない。

Testnetの18節と合わせ、両ネットワークの実確定空差分処理は限定検証合格。永続チェックポイントの保存・原子的更新・二重加算防止は未実装・未検証。

次は同一の実測旧境界5992004と同じフィンガープリントを指定し、実確定上限が進行した後の非空差分を確認する。旧境界を先に更新しない。1〜100 Heightの差分のみ取得し、旧境界・末尾のフィンガープリント照合、既存の連続性・Tx件数/構造/手数料/サイズ照合を要求する。100 Height超はdeferredで範囲検索なし。空差分の再観測は失敗ではない。自動ポーリング・再試行・拡大・永続状態への書込は行わない。先行CPU上昇に対する再観測結果は未提供であり、39節の同期・健康・資源確認条件を維持する。非空差分取得後に両ネットワークの最終負荷を確認する。基本設計・調査コード変更なし。

## 42. Mainnet 実確定非空差分の実機結果（2026-11-28）

運用者提供結果。空差分の再実行でも同一境界・範囲検索0・result=passを確認後、同じ旧境界5992004と対応フィンガープリントを使用。新実確定上限5992024、対象5992005〜5992024、20 Height、simulated=false、boundaryFingerprintsMatch=true、rangeQueries=2、result=pass。直前参照1文書を含むblocks21行、対象集計20行。S/A/E=0/0/0、T/O/V=0/0/0、空20、Importance0、Cosignature0、最大Tx文書数/ブロック0、aggregateTypeCounts空、総ブロックサイズ7520 bytes、padding0、手数料0。blocks explain/find=22/10 ms、transactions=4/3 ms、Tx0行。identitySeconds=1.021149、queryProcessSeconds=0.869238、validationSeconds=0.004116、totalSeconds=1.894508、EJSON16727 bytes、Python最大RSS26592 KiB、子プロセス最大RSS218180 KiB。

旧境界の再照合、実確定上限の進行、非重複の対象範囲取得、直前・末尾の識別値照合、既存の連続性・プロトコル照合、新チェックポイント候補生成が成立。識別値実値はリポジトリへ保存しない。差分範囲は非空だがTx文書は0。Testnetの19節（実確定差分56 Height、Tx0、境界照合成功）と合わせ、両ネットワークで実確定空/非空差分の限定検証合格。Txを含む実確定差分は未観測であり、模擬非空分割の結果と区別する。永続状態の保存・原子的更新、障害再開、二重加算防止、全中間統計マージは未実装・未検証。単発測定であり長期負荷・高Tx密度・実カーソル性能は保証しない。

## 43. Mainnet 最終負荷確認条件

範囲別性能測定・模擬分割照合・実確定差分の予定した限定取得は終了し、追加の範囲拡大は行わない。21節以降と同様、既存運用者によるホストメモリ、vmstat、両ネットワークのコンテナCPU/メモリ/累積BlockIO、データFS使用率、REST health/chain/infoを確認する。36節のCPU上昇について現在の状態を再観測し、継続性と因果帰属を区別する。4節の暫定ガードと既存同期監視の正常を確認する。最終状態未提供のためP0-07全体完了判定は保留。異常時は原因確認まで移行を保留する。最終負荷確認後、P0-08で両ネットワークの対応プロファイル、未検証事項、移行条件を統合する。基本設計・調査コード変更なし。

## 44. Mainnet 最終負荷確認・P0-07完了判定（2026-11-28）

運用者提供結果。ホストRAM23 GiB、used13 GiB、free9.2 GiB、buff/cache1.6 GiB、available10 GiB、swapなし。loadavg=0.31/0.36/0.41。vmstat初行を除く5サンプルはidle96/96/96/94/96%、wa0%、steal0%。データFS /dev/sda3 は1.2T、used579G、available550G、使用52%。

| コンポーネント | CPU | メモリ使用/上限表示 | 累積BlockIO read/write |
|---|---:|---|---|
| Mainnet DB | 0.68% | 4.477/7 GiB | 191/26.9 GB |
| Mainnet Client | 4.81% | 1.31/23.46 GiB | 146/155 GB |
| Mainnet Broker | 0.39% | 177.9 MiB/23.46 GiB | 23.8/190 MB |
| Mainnet REST | 0.94% | 103.3 MiB/23.46 GiB | 71.3/34.8 MB |
| Testnet DB | 0.68% | 4.775/7 GiB | 165/20.8 GB |
| Testnet Client | 5.31% | 568.8 MiB/23.46 GiB | 43.3/53.5 GB |
| Testnet Broker | 0.35% | 25.41 MiB/23.46 GiB | 230/292 MB |
| Testnet REST | 0.18% | 109.6 MiB/23.46 GiB | 182/75.7 MB |

22節の基準と比較しavailable10 GiB・FS使用52%を維持。Mainnet DB表示メモリ4.477 GiBは同値、Testnet DBは4.777から4.775 GiB。36節のCPU上昇は最終観測で解消（Mainnet Client64.93→4.81%、Testnet Client61.20→5.31%、Testnet DB8.09→0.68%）。測定間の継続性・原因は不明であり、調査固有負荷への因果帰属や実行中ピークの安全性を証明しない。累積BlockIOは丸め表示のため調査固有I/Oは分離不能。

両REST apiNode/db up。Mainnet height5992049/finalized5992024（差25）、Testnet3931329/3931308（差21）。両チェーンの進行を確認。既存同期監視による完全同期・ネットワーク先端との差は独立未確認。最終観測値は4節の暫定ガード内。

両ネットワークの100/500/2000 Height、10/30分相当、分割加算・非空分割投影照合、実確定空/非空差分の限定試験が合格し、取得後短時間の資源・REST状態を記録した。P0-07の主要調査を完了しP0-08へ移行する。2000超・週全体の読取を追加しない。30分周期・2000 Heightチャンク・batchSize500・pool上限2・同時ジョブ1（同居環境はホスト共通排他候補）・100msチャンク間隔・20分予算例を初期候補として維持する。本番設定の確定ではない。

残課題: Txを含む実確定差分、異時点の複数実確定差分の一括照合、実カーソル/接続再利用、高Tx密度・内部走査量、取得中ピーク・長期運用・週次生成時間・永続容量、原子的進捗・再開・重複加算防止、全中間統計マージ、実機の異常経路。P0-08で移行条件・後続検証に統合する。ノード運用を優先し、本番タイマー・DB書込・索引変更は行わない。基本設計・調査コード変更なし。
