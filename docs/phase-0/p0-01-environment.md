# P0-01 — 実行環境・接続権限の確認

- 状態: Testnet主要環境確認済み（本体配置・長期性能等は保留） / Mainnet主要環境・REST・直接ping確認済み / 無資格情報での限定メタデータ取得成功（認証設定自体は未照合）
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

認証済み環境では既存の専用読取ユーザーによるconnectionStatusとpingを確認する。認証なし環境ではユーザー承認済みのB案に従い、同一ホストのloopback接続で固定の読み取り操作のみを実行する。DB側の読取権限がないことを記録し、pingを権限確認とみなさない。いずれも書込試験、設定変更、権限作成を行わない。

## 4. 基準負荷

初回のvmstatは短い基準サンプルに留まる。初行は起動以来の平均値であるため、後続行と区別する。平常時にノードの同期・CPU・メモリ・I/Oを確認し、既存監視があれば活用する。必要なコンテナが特定できたら docker stats --no-stream の対象を限定して取得する。Report実行場所が別ホストならその資源も別途確認する。同期中や逼迫時は負荷試験を保留する。具体的な閾値は実機測定後に判断する。

## 5. 調査結果の記録

| 項目 | Testnet | Mainnet |
|---|---|---|
| 実機調査日 | 2026-11-28（運用者提供結果） | 2026-11-28（初回ホスト確認） |
| OS/CPU/RAM/空き容量 | Ubuntu 26.04 / x86_64 / 8 vCPU / 23 GiB / 551 GiB | 同一ホスト / 550 GiB空き（今回観測） |
| ノード構築方式・Report実行場所 | shoestring alpha / Report配置未確認 | shoestring 0.1.0 / 同居配置候補、最終配置未確定 |
| Python/mise/uv/systemd | 3.14.4 / 2026.10.24 / 未導入 / 259.9 | 同一ホスト・同版 |
| Catapult/REST/MongoDBの実版 | REST報告値16777995（0x0100030B、1.0.3.11相当・符号化は後続照合） / 2.5.2 / 7.0.45 | REST報告値16777995（1.0.3.11相当） / 2.5.2 / 7.0.45 |
| REST健康状態・高さ・同期状況 | apiNode/db up、Height 3930513、確定3930480、差33。先端との同期比較未確認 | apiNode/db up、Height 5991959、確定5991920、差39。先端との同期比較未確認 |
| MongoDBの非公開接続経路 | ホスト側公開はloopback限定。候補ユーザーによる直接ping成功（8節） | ホスト側公開はloopback限定、候補ユーザー直接ping成功 |
| 認証・有効な読み取り専用権限 | 認証なし（運用者申告）。DB側の読取専用権限は未成立、B案承認済み | 認証なしの運用条件で限定メタデータ取得成功。認証設定自体未照合、DB側書込拒否は保証しない |
| 平常時の基準負荷 | 短時間サンプル・コンテナ別基準負荷取得済み（P0-07）。長期代表性は未確認 | 共通ホスト・Mainnetコンテナ別の短時間測定済み（11節） |
| P0-02開始判定 | 限定調査実施済み | 限定メタデータ調査開始済み |

初回はTestnetのホスト情報とRESTの限定情報、MongoDBの非公開経路/認証/読取ユーザーの有無を取得する。結果から接続手順を具体化し、基本設計10-1の読取制約と運用条件が確認できたネットワークからP0-02へ進む。Mainnetに関しては同じ手順を独立に行う。実機の情報が得られるまでは本記録を検証済みとしない。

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
- ReportにはDocker操作権限を付与しない。MongoDB/RESTへの非公開経路と認証方式に応じた読取制約を確認する。Dockerを使用する調査は既存の運用権限で行う。
- 短時間のホスト負荷は低いが、通常時の代表性・長時間負荷・ピークメモリ・ノードデータ用FSは未確認。swapなしのため、バックフィルのメモリ上限に注意する。現段階で性能や集計周期は確定しない。

### 残作業と接続ゲート

1. 認証の有無、接続経路を確認する。認証なし環境は承認済みB案に従い同一ホストのloopback限定とする。認証済み環境では専用読取ユーザーを確認する。権限作成・設定変更は調査で行わない。
2. 認証なしのTestnetでは固定の読み取り手順でping・版・DB/コレクション一覧と索引メタデータの確認に進む。DB側の書込拒否は保証しない。接続失敗時に別接続先へ切り替えない。
3. Reportの実行場所（同居/別ホスト）、ノードデータFS、既存監視による同期状況、可能なら対象コンテナ別負荷を確認する。未確認の負荷条件で範囲拡大を行わない。
4. Mainnetは独立に同じ確認を行う。

現時点でP0-01は部分確認済み。P0-02の実データ調査は未開始。

## 7. TestnetのMongoDB認証に関する追加確認（2026-11-28）

運用者より、SymbolのMongoDBは認証なしであり、MCP側で読み取り専用に制限する必要があるとの説明を受けた。認証なしは運用者申告であり、実効構成の独立検証は未実施。MCP側の具体的な実装・制限も未検証。

Reportの再凍結済み基本設計はMCP非採用・MongoDB専用読取権限を前提とするため、認証なしの実機ではそのまま成立しない。アプリケーションが読取操作のみを実行することと、DB側で書込権限を拒否することを区別する。loopbackへのバインドだけでは書込を禁止できない。

候補は (A) MongoDB認証と専用読取ユーザーの導入（既存REST等への影響、運用手順の検証が必要）、(B) Report取得層で読取操作のみを許可する実装とローカル接続を採用し、DB側の強制がない制約を明示する（基本設計10-1の専用ユーザー要件変更につき承認が必要）、(C) 隔離された読み取り専用中継を設ける（直接DBアクセスも制限しなければ強制力はない。新規構成・運用負担、MCP非採用/非常駐方針との整合性を確認する必要がある）。

ユーザー承認によりB案を確定。基本設計10-1と調査計画に反映する。ノード設定、認証設定、既存MCPは変更しない。認証なしのTestnetでは同一ホストのloopbackへの固定読取手順でP0-02の準備を開始する。実接続・本体アダプターの実装と検証は未完了。Mainnetは認証方式・経路を独立確認する。

## 8. P0-07-1からの追記（2026-11-28）

Report実行候補OSユーザーのホスト上のmongoshから、承認済みloopback経路に直接pingしok:1。Docker権限付与なしで接続可能と確認。認証なしのDB側書込拒否は未成立であり、読み取り限定アダプター実装・PyMongo互換性の確認は残る。最終配置は同一ホストである必要がある。P0-07で基準負荷を再測定し、MongoDBコンテナのメモリ上限表示7 GiB、使用4.772 GiBを観測。データFSのホスト側dfは権限拒否のため未確認。詳細は[P0-07](p0-07-delta-performance.md)参照。P0-01の過去の状態記述は当時の記録である。

## 9. Mainnet P0-01開始（2026-11-28）

TestnetのP0-07主要調査を完了したため、計画に従ってMainnetの独立調査に移行する。Testnetの実機結果・ポート・コンテナ名・版・認証方式を流用しない。TestnetのデータFSはコンテナ内dfで確認済み（1.2 TiB級、550G空き、52%使用）。詳細な性能結果と残課題は[P0-07](p0-07-delta-performance.md)参照。

Mainnetホスト上の既存運用ユーザーで1節の環境確認を行う。Testnetと同一ホストであれば既測の共通環境は再利用可能だが、Mainnetのコンテナ構成・版・負荷・データFSは独立確認する。Docker利用の場合、コンテナ名とイメージ/稼働状態を確認し、実際のMainnet REST/MongoDBコンテナを特定する。内部ホスト名、公開鍵、認証情報、接続URI、非loopbackの具体IP等は共有・記録しない。

RESTは自前の確認済み接続先のGETのみ。MongoDBは認証の有無、同居/別ホスト、バインド分類、既存専用読取権限（認証有効時）を確認するまで接続しない。認証なしのリモート接続・書込試験・権限/設定変更は禁止。現段階は環境・接続経路の確認に限定し、Testnet専用の調査スクリプトをMainnetに対して実行しない。Network Identifier・設定・索引・型・確定境界・性能は後続の実測で独立に判定する。

## 10. Mainnet初回環境確認（2026-11-28）

運用者提供結果。同一ホスト上にMainnet用とTestnet用の別Compose系統のclient/broker/db/rest-apiおよびinitiateコンテナが存在する。両系統のイメージタグはCatapult client/broker gcc-1.0.3.11、MongoDB 7.0.45、REST 2.5.2で一致。各コンテナはUp 6 days表示。initiateは集計対象外。タグは実行中のバイナリ版・イメージdigest・チェーン識別の証明ではない。Mainnetの構築ツールと実版は別途確認する。

共通ホストはUbuntu 26.04/x86_64、AMD EPYC Processor (with IBPB)、8論理CPU、RAM23 GiB、used13 GiB、free7.2 GiB、buff/cache3.5 GiB、available10 GiB、swapなし。ルートFS 1.2 TiB級、579G使用、550G空き、52%。Python3.14.4、mise2026.10.24、uv未導入、systemd259.9、Docker29.1.3、Compose2.40.3。調査中のツール更新・導入は不要。load average 0.68/0.44/0.47、vmstat初行を除く4サンプルのidle73〜76%、wa0〜1%、steal0%。Testnet最終時よりCPU使用率が高いが、その原因・長期代表性・Mainnetの同期状態は未確認。

同一ホストの両ネットワークは別チェーンとして独立管理する。共通資源への負荷集中を避けるため、既定の同時1ジョブをホスト全体の初期候補とし、ネットワーク別周期の起動時刻をずらす。バックフィルも同じ排他対象とする。実装時に排他・予算・タイマー設計を検証する。基本設計の新規変更ではなく既定の負荷制御の具体化候補。Mainnetの負荷測定前にTestnetの暫定値を実機検証済みとしない。

### 次の限定確認

運用者が特定したMainnet DB/RESTコンテナについて、docker port、mongod --version、コンテナ内df -h /data/db、client/broker/db/rest-apiのdocker stats --no-streamを確認する。具体的なコンテナ名は実機に合わせる。公開記録にはホスト/ユーザー名、内部IP、認証情報を保存しない。MongoDB認証の有無とReport実行位置を独立に確認する。RESTは確認された自前接続先のみGETする。認証状態・非公開経路の確認まではMongoDBへの接続なし。実版、RESTのネットワーク識別/Height/健康、同期状態、個別負荷、DBデータFS、接続経路は未確認であり、P0-02開始は保留する。基本設計・コード変更なし。

## 11. Mainnet個別環境・接続経路確認（2026-11-28）

運用者提供結果。mongod --version は7.0.45、Ubuntu 22.04向けx86_64ビルド、tcmalloc、OpenSSL3.0.2。イメージタグと一致。DBコンテナの27017/tcp、RESTコンテナの3000/tcpともホスト側loopbackに限定した公開を確認。Testnetとは別のホスト側ポートである。実際のソケットへの接続およびRESTのネットワーク識別・実版は次段。MongoDB認証状態は今回の出力から判定できない。認証なしと確認された場合のみB案の同一ホスト固定読取手順を適用する。認証有効時は専用読取ユーザーを使用する。

Mainnet DBデータ領域のdfは1.2 TiB級、579G使用、550G空き、52%。Testnetと同じファイルシステム上の容量であり、各DB単独の使用量ではない。

| コンポーネント | CPU | メモリ使用/上限表示 | 累積BlockIO read/write |
|---|---:|---|---|
| MongoDB | 0.70% | 4.585/7 GiB | 191/26.8 GB |
| Catapult client | 4.90% | 1.31/23.46 GiB | 146/155 GB |
| Catapult broker | 0.33% | 177.1 MiB/23.46 GiB | 23.5/189 MB |
| REST | 0.17% | 102.5 MiB/23.46 GiB | 70.9/34.6 MB |

MongoDBの上限表示に対する使用率約65.5%。Mainnet/Testnet各DBは7 GiB上限表示、同一ホストのメモリ・ストレージを共有する。単発観測で資源逼迫は見られないが、同期状態・測定中ピーク・通常時代表性は未確認。累積I/Oは速度や調査起因の負荷を意味しない。

次は確認済みMainnet RESTのloopback接続先に対し2節の4 GETを行い、Network Identifier、版、Height/確定Height、健康を確認する。MongoDB認証の有無は運用者の確認を求め、無認証と確認された場合に限りReport候補OSユーザーから固定loopbackへのpingを行う。pingは読取権限の証明ではない。既存監視による同期状況、Report実行場所、構築方式も確認する。P0-02開始は接続条件確認後。基本設計・調査コード変更なし。

## 12. Mainnet REST・直接接続実測（2026-11-28）

運用者提供結果。自前のloopback RESTの4 GET成功。Network Identifier=104、Roles=3、Catapult報告値16777995（0x0100030B、1.0.3.11相当）、REST 2.5.2、deploymentTool=shoestring、deploymentToolVersion=0.1.0、lastUpdatedDate=n/a。Height5991959、確定5991920、差39、epoch4163/point4。apiNode/db up。Testnetと実測版が一致する方向だが、ソースcommit/digest・Mainnetスキーマ互換性・チェーン同一性の照合は未確認。Height差はネットワーク先端との同期差ではない。

候補OSユーザーからホスト上のmongoshで無資格情報の固定loopback pingを実行しok:1。Docker権限追加不要。Mainnetにも認証なしの場合に限る手順を提示していたが、今回の出力はping結果のみであり、認証無効の明示回答・権限証明ではない。以前のSymbol MongoDBは認証なしとの運用者説明を踏まえ、Mainnetも認証なしと運用者が確認する条件でB案の限定メタデータ調査へ進む。認証有効なら既存専用読取ユーザーによる確認に切り替える。認証有無をpingで判定しない。

MainnetのP0-01主要環境確認は実施済み。認証方式の明示確認、既存監視の同期状態、最終Report配置を残す。DB側の書込拒否を保証しない。P0-02では固定catapultのコレクション名と主要3コレクションの索引メタデータのみ先行確認する。統計取得はP0-03以降。基本設計・コード変更なし。

## 13. Mainnet限定メタデータ取得による接続条件の追記（2026-11-28）

認証なしの場合に限る手順の実行結果として、候補OSユーザーから無資格情報のloopback接続でcatapultのlistCollectionsと主要3コレクションのlistIndexesが成功した。pingに加え必要なメタデータ操作が成功した実測根拠を得た。以前のSymbol MongoDBは認証なしとの運用者説明および今回の条件付き手順実行を踏まえ、B案の限定読取調査を継続する。認証設定そのものの独立照合や明示回答はなく、DB側書込拒否を保証しない。書込試験・設定変更・権限追加は行わない。P0-01主要環境確認済み。最終配置・同期監視・長期負荷は後続確認。P0-02結果は別記録参照。


## 後続方針変更（2026-11-29）

上記のUbuntu 24.04基準候補はPhase 0当時の記録。ユーザー指示によりUbuntu 24.04互換性を受入対象外とし、現行Ubuntu 26.04実機を基準とする。現行仕様は基本設計9-1とPhase 1の記録を参照する。
