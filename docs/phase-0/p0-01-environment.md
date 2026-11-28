# P0-01 — 実行環境・接続権限の確認

- 状態: Testnet初回確認済み・認証なし・読取制約の方針確認待ち / Mainnet未実施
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
| 実機調査日 | 2026-11-28（運用者提供結果） | 未実施 |
| OS/CPU/RAM/空き容量 | Ubuntu 26.04 / x86_64 / 8 vCPU / 23 GiB / 551 GiB | 未確認 |
| ノード構築方式・Report実行場所 | shoestring alpha / Report配置未確認 | 未確認 |
| Python/mise/uv/systemd | 3.14.4 / 2026.10.24 / 未導入 / 259.9 | 未確認 |
| Catapult/REST/MongoDBの実版 | REST報告値16777995（0x0100030B、1.0.3.11相当・符号化は後続照合） / 2.5.2 / 7.0.45 | 未確認 |
| REST健康状態・高さ・同期状況 | apiNode/db up、Height 3930513、確定3930480、差33。先端との同期比較未確認 | 未確認 |
| MongoDBの非公開接続経路 | ホスト側公開はloopback限定。Reportからの認証済み接続は未確認 | 未確認 |
| 認証・有効な読み取り専用権限 | 認証なし（運用者申告）。DB側の読取専用権限は未成立 | 未確認 |
| 平常時の基準負荷 | 短時間サンプル取得済み。平常時代表性・コンテナ別負荷未確認 | 未測定 |
| P0-02開始判定 | 保留 | 保留 |

初回はTestnetのホスト情報とRESTの限定情報、MongoDBの非公開経路/認証/読取ユーザーの有無を取得する。結果から接続手順を具体化し、必要な読取権限と運用条件が確認できたネットワークからP0-02へ進む。Mainnetに関しては同じ手順を独立に行う。実機の情報が得られるまでは本記録を検証済みとしない。

## 6. Testnet初回調査記録（2026-11-28）

根拠: 運用者が実機で実行し共有したコマンド結果。独立した実機接続・再測定は未実施。公開記録にはホスト名、OSユーザー名、公開鍵、ハッシュ、接続先の具体アドレス、資格情報、原本を含めない。

| 領域 | 結果 |
|---|---|
| CPU | AMD EPYC Processor (with IBPB)、8論理CPU |
| メモリ | total 23 GiB、used 12 GiB、available 10 GiB、swapなし |
| ルートFS | 1.2 TiB級、used 579 GiB、available 551 GiB、52%（df -h表示） |
| Docker | 29.1.3、Compose 2.40.3 |
| Docker権限 | 初回OSユーザーではDocker socketアクセス拒否。別の既存運用ユーザーでmongod --version、docker port成功 |
| 基準負荷 | load average 0.17 / 0.43 / 0.51、vmstat後続4サンプルのCPU idle 93〜96%、wa 0%、steal 0% |
| REST | 4 GET成功。Network Identifier 152、Roles 7、finalization epoch 5460、point 44。chain/infoのHeightは文字列 |
| MongoDB | mongod --version 7.0.45、Linux x86_64、tcmalloc、コンテナ内部27017、ホスト側loopbackバインド |
| 確定遅延 | 取得時のHeight差33。ネットワーク先端との同期状態や時間遅延を意味しない |

### 技術判断

- 実機のOSはUbuntu 26.04、システムPythonは3.14.4。基本設計9-1のUbuntu 24.04/Python 3.12系は基準候補として維持し、実機の互換性を後続確認する。miseでプロジェクト用Python 3.12系を固定し、システムPythonを変更しない。uv導入と具体版決定は開発環境構築時に行う。
- ReportにはDocker操作権限を付与しない。MongoDB/RESTへの非公開経路と専用読取権限を確認する。Dockerを使用する調査は既存の運用権限で行う。
- 短時間のホスト負荷は低いが、通常時の代表性・長時間負荷・ピークメモリ・ノードデータ用FSは未確認。swapなしのため、バックフィルのメモリ上限に注意する。現段階で性能や集計周期は確定しない。

### 残作業と接続ゲート

1. 既存の運用手順でMongoDBの認証有効化と専用読取ユーザーの有無を確認する。無認証のping成功を読取権限確認の代用にしない。権限作成・設定変更は本調査では実施しない。
2. 既存の専用読取ユーザーがある場合のみ、そのユーザーの認証DB/対象DBをローカルで指定し、パスワードを対話入力して認証済み接続のconnectionStatus（roles、必要に応じshowPrivileges）とpingを確認する。実アカウント名・資格情報・URIは共有しない。対象DBのread相当であり、他DB/書込/管理権限を持たないことを確認する。認証/権限未確認ならP0-02を保留する。
3. Reportの実行場所（同居/別ホスト）、ノードデータFS、既存監視による同期状況、可能なら対象コンテナ別負荷を確認する。未確認の負荷条件で範囲拡大を行わない。
4. Mainnetは独立に同じ確認を行う。

現時点でP0-01は部分確認済み。P0-02の実データ調査は未開始。

## 7. TestnetのMongoDB認証に関する追加確認（2026-11-28）

運用者より、SymbolのMongoDBは認証なしであり、MCP側で読み取り専用に制限する必要があるとの説明を受けた。認証なしは運用者申告であり、実効構成の独立検証は未実施。MCP側の具体的な実装・制限も未検証。

Reportの再凍結済み基本設計はMCP非採用・MongoDB専用読取権限を前提とするため、認証なしの実機ではそのまま成立しない。アプリケーションが読取操作のみを実行することと、DB側で書込権限を拒否することを区別する。loopbackへのバインドだけでは書込を禁止できない。

候補は (A) MongoDB認証と専用読取ユーザーの導入（既存REST等への影響、運用手順の検証が必要）、(B) Report取得層で読取操作のみを許可する実装とローカル接続を採用し、DB側の強制がない制約を明示する（基本設計10-1の専用ユーザー要件変更につき承認が必要）、(C) 隔離された読み取り専用中継を設ける（直接DBアクセスも制限しなければ強制力はない。新規構成・運用負担、MCP非採用/非常駐方針との整合性を確認する必要がある）。

現時点では方式未決定。認証設定、ノード設定、既存MCP、基本設計は変更しない。P0-02のMongoDB接続は方針確認まで保留する。REST・NodeWatch等の独立した調査は既定の制約内で進められる。
