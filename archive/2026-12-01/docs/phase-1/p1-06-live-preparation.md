# P1-06 — 実機小範囲試験の事前調査・準備

- 作成日: 2026-11-29
- 状態: **軽量化したTestnet試験（13節）を管理者が承認し、実行スクリプトの模擬試験まで完了。実機は未実施で管理者の実行待ち。Mainnetは未承認**（判断は8節、確認結果は9〜10節、詳細な記入方法と終了コードは11節、12-01の再確認は12節。実行手順は13節が11-3〜11-5に優先する。2〜12節の未承認・未実施の記述は当時の経過）
- 正本: [基本設計](../basic-design.md) 3-8〜3-10、5-9、10-1
- 前段: [P1-06](p1-06-vertical-and-live.md)。隔離MongoDB試験は2026-11-29に管理者が合格を受け入れ、追加の隔離再試験は行わない。

8節の承認範囲を超える手順は実行しない。実機試験中は開発エージェントを終了し、管理者が設定・証拠の作成と全コマンドの実行を行う。実行者欄の「運用者」は既存Docker権限を持つユーザー、「Report」はtsuduriを指す。

## 1. 準備作業で行ったこと・行っていないこと

- 行った: リポジトリ内の記録と実装の照合、公式公開リポジトリ（GitHub）の読取、本書の作成。
- 行っていない: 本番MongoDB/RESTへの接続、ポート確認、Docker操作、ノード設定の閲覧、設定/証拠ファイルとデータルートの作成、実装・プロファイル・試験の変更。
- Seedの値は表示・記録していない。公開資料の64桁hexは取得時に伏せ字にし、資料間の一致だけをプロセス内で判定した。

## 2. 接続構成・認証モード・実版・digestの確認

Phase 0で得た事実（当時の観測。現在も同じとはみなさない）:

| 項目 | Testnet | Mainnet |
|---|---|---|
| 配置 | 同一ホスト、RESTとMongoDBともloopback公開 | 同左（別ポート・別コンテナ） |
| MongoDB認証 | 認証なし（運用者申告） | 無資格情報で限定読取成功。認証設定自体は未照合 |
| 報告版 | Catapult 1.0.3.11相当 / MongoDB 7.0.45 / REST 2.5.2 | 同左 |
| イメージdigest・稼働ソースの同一性 | 未確認 | 未確認 |

以下は運用者がネットワークごとに実施する。通常は、同じ確認を安全な形に固定した9-2のスクリプトを使う（個別コマンドは内訳の参考）。コンテナ名は各自の環境の値を使う。`docker inspect` の全出力、環境変数、設定ファイル、内部IPは表示・共有しない。

```sh
D="docker --host unix:///var/run/docker.sock"
for c in CLIENT名 BROKER名 DB名 REST名; do
  $D inspect --format '{{.State.Status}} restarts={{.RestartCount}} tag={{.Config.Image}} image={{.Image}}' "$c"
  $D image inspect --format '{{json .RepoDigests}}' "$($D inspect --format '{{.Image}}' "$c")"
done
$D port DB名; $D port REST名                # 具体値は共有せずloopback限定か否かだけを記録
$D exec DB名 mongod --version | head -1
# 認証関連の起動引数の個数だけを表示（0なら引数による有効化なし）
$D exec DB名 sh -c 'tr "\0" "\n" </proc/1/cmdline | grep -cE "^--(auth|keyFile|config|clusterAuthMode)|^-f$" || true'
```

- digestは稼働コンテナの `.Image` から引いた `RepoDigests` のsha256を証拠に記入する。タグからは引かない（タグは後から別イメージを指し得る）。`RepoDigests` が空なら保留し、代替（image ID）の採否を管理者が決める。
- 証拠の `catapult_image_digest` は1値のみ。clientの値を記入し、brokerが同じイメージかを併せて記録する。
- `--config` / `-f` が使われている場合、起動引数だけでは認証の有無を判定できない。運用者が設定ファイルの `authorization` だけを手元で確認し、none / read_only のどちらかだけを伝える。
- noneの場合はDB側で書込みを拒否できない（基本設計10-1のB案の残余リスク）。read_onlyの場合の資格情報は環境変数で実行シェルだけに渡し、`read -rs` で入力する。AIエージェントのセッションでは設定しない。
- 実版はゲートが実行時にREST node/info、node/server、MongoDB buildInfoから再観測し、証拠と完全一致しなければ停止する。digestはReportから観測できず、管理者確認の記録に留まる。

## 3. 独立根拠の調査結果

### 3-1. Generation Hash Seed

| 根拠 | 固定点 | ノードのRESTからの独立性 |
|---|---|---|
| Python SDK `sdk/python/symbolchain/symbol/Network.py`（symbol/symbol） | タグ `sdk/python/v3.3.3`（0465907a180a）、dev（dfd7924074f5） | 高い。ノード設定の配布経路とは別 |
| JavaScript SDK `sdk/javascript/src/symbol/Network.js`（symbol/symbol） | dev（dfd7924074f5） | 中程度。Python SDKと同じリポジトリ |
| `presets/{mainnet,testnet}/network.yml`（symbol/symbol-bootstrap） | dev（058d570f6fb0）。Seed行の最終変更はMainnet 4c55231（2021-03-17）、Testnet b5d9f4e（2022-11-03） | 高い。別リポジトリ |
| shoestring用パッケージ（Mainnet: Catapult v1.0.3.11リリースの `configuration-mainnet.zip`、Testnet: symbol/networksのsaiブランチ f3461691d599） | Mainnet zipはリリースのdigest、およびshoestring記載の公式ハッシュ（SHA3-512）と一致 | **低い。** 両ノードはshoestring構築であり、RESTの値と同じ配布元の可能性が高い |

- 上記5資料（SDKはv3.3.3とdevを別に数える）のSeedは、**ネットワークごとに全て一致**し、MainnetとTestnetは異なる。ノードRESTの値との照合は未実施で、`chain inspect` の際にゲートが行う。
- 推奨: 主根拠をPython SDK v3.3.3、照合用をsymbol-bootstrapプリセットとし、両方を管理者が自分で開いて一致を確認してから記入する。`seed_reference` の例: `symbol-sdk-py-v3.3.3`。
- Seedは公開値だが、既存の境界（実チェーン識別値をAIへ渡さない）を保つため、値の転記は管理者が行う。
- 限界: いずれもSymbol公式組織の公開物で、暗号学的な独立証明ではない。Nemesis HashはRESTとMongoDBの相互照合のみで、独立値との照合は実装されていない。v1.0.3.11のソース（`NemesisBlockLoader.cpp`）ではNemesisのVRF証明の検証にSeedを使うため、ノード側にも誤ったSeedを検出する仕組みがある。

### 3-2. epochAdjustment

| 根拠 | Mainnet | Testnet |
|---|---|---|
| Phase 0のREST観測 | 1615853185 | 1667250467 |
| SDK（Python v3.3.3・JS、UTC日時を秒に換算） | 2021-03-16 00:06:25 → 1615853185 | 2022-10-31 21:07:47 → 1667250467 |
| symbol-bootstrapプリセット | 1615853185s | 1667250467s |
| shoestring用パッケージ | 1615853185s | 1667250467s |

- 世代全体への適用: v1.0.3.11のソースではネットワーク設定の単一値で、Height別の適用条件を持たない。時刻変換（`NetworkTime.cpp`）と時刻同期に使い、ブロックの時刻はepochからの相対値で保存される。プリセットの `epochAdjustment` の行は、Mainnetでは2021-03-17の追加以降、Testnetでは2022-11-03の世代開始時の更新以降、変更がない。
- 注意: Python SDKのTestnet値は2023-03-20（0d91356c04）に旧世代の値から訂正されている。単一の資料や古い版を根拠にしない。
- 限界: 公開設定とソースに基づく推論であり、各ノードの過去の設定ファイルそのものではない。8節D4で採否を決める。P0-05の保留（世代内の適用根拠）は、管理者が受け入れるまで解消としない。

## 4. 同期状態・資源状況の確認

両ネットワークについて、各実行の前後に運用者が記録する。片方だけの試験でも、ホストを共有する両方のノードを確認する。

```sh
# ホスト（Report/運用者）
free -h | head -2; df -h / | tail -1; vmstat 1 4
# 運用者: 対象コンテナを名前で限定
docker --host unix:///var/run/docker.sock stats --no-stream --format '{{.Name}} cpu={{.CPUPerc}} mem={{.MemPerc}} {{.MemUsage}}' CLIENT名 BROKER名 DB名 REST名
# 運用者: DBデータ領域
docker --host unix:///var/run/docker.sock exec DB名 df -h /data/db | tail -1
# 運用者: RESTの高さと健康（ハッシュは出力しない）。約3分空けて2回
BASE=http://127.0.0.1:RESTポート
curl --noproxy '*' -fsS --connect-timeout 5 --max-time 15 $BASE/node/health | python3 -I -c 'import json,sys; s=json.load(sys.stdin)["status"]; print(s["apiNode"], s["db"])'
curl --noproxy '*' -fsS --connect-timeout 5 --max-time 15 $BASE/chain/info | python3 -I -c 'import json,sys; d=json.load(sys.stdin); f=d["latestFinalizedBlock"]; print(d["height"], f["height"], f["finalizationEpoch"], f["finalizationPoint"])'
```

`REST`の2コマンドは実機接続なので、8節D1の承認後に行う。

| 確認 | 開始条件 | 中止条件 |
|---|---|---|
| ノード健康 | apiNode/dbともup | upでない |
| 高さの進行 | 約3分で増加。確定Heightは30分以内に増加 | 停止、減少、再同期中 |
| 先端との差 | 既存監視（または管理者が手元で確認した外部の情報）で正常。高さと確定高さの差は同期の証明にしない（Phase 0の実績は18〜39） | 監視で遅延、または確認できない |
| available | 4 GiB以上（実装が検査） | 4 GiB未満 |
| FS空き | 10%以上（データルートの親は実装が検査。DB領域は運用者） | 10%未満 |
| iowait | 継続10%未満（実装が開始時に検査） | 3秒連続10%以上 |
| DBメモリ | 上限比85%未満（**実装は観測できない**） | 85%以上 |
| CPU | 平常時から大きく離れていない（参考） | 原因不明の上昇の継続 |

閾値はP0-07/P0-08の暫定値。実行中も運用者がDBメモリと健康を見られる時間帯に行う。

## 5. 設定・証拠・データの保存先（設計、未作成）

```text
/home/tsuduri/snr-live-p106/          0700（親はホームの0750。umask 077で作成）
├── config/testnet.toml, mainnet.toml  0600  接続設定
├── evidence/testnet.toml, mainnet.toml 0600 管理者確認
├── data/trial/                        0700  データルート（CLIが作成、両ネット共通）
└── records/                           0700  実行記録（固定コードと数値のみ）
```

- Git作業ツリーの外に置く。作業ツリー内では誤コミットやエージェントの全文検索に入り得る。
- 設定と証拠はネットワークごとに別ファイルとする。証拠ファイルは全ネットワークが検証を通らないと読み込めず、片方の期限切れや記入漏れで他方も止まるため。Mainnetの2ファイルはTestnet合格後に作る。
- データルートは両ネットワーク共通とする。排他がルート単位のため、共通にすると両ネットワークの同時実行を防げる。統計DBは世代別に分離される。
- `data/trial/chains/…` のディレクトリ名はChain IDを含む。`ls`・`find`の出力をAIや外部に渡さない。
- **0600ではAIエージェントから隔離できない。** 開発エージェントもtsuduriで動くため。推奨は、記入と実行を管理者の端末で行い、エージェントには `records/` の固定コードだけを渡すこと。加えて、Claude Codeでは `/home/tsuduri/snr-live-p106/` の読取を拒否する設定を置く（シェル経由の読取を完全には防げない）。OSでの分離が必要なら専用ユーザーを作る（8節D7）。
- 証拠の値: `max_heights_per_run = 20`、有効期間は実施予定を含む最大3日（実装上限は90日）、`approved_at` / `expires_at` はUTC。雛形は `examples/operator-evidence.toml`、`examples/config.toml`。
- データの扱い: 受入用の試験データとし、正式データの起点にはしない案を推奨する。物理削除は8節D8の承認後に限る。

## 6. プロファイル有効化の変更範囲（計画時の記述。実施結果は11節）

- `runtime_enabled` はプロファイル単位で、**ネットワーク別ではない。** Testnetのために有効化するとMainnetもプロファイル上は許可される。Mainnetは設定の `enabled=false` または設定・証拠の未作成で止める。
- 変更箇所: `mongodb.json`、`symbol-rest.json`、`schema.json`（現在は `const: false`）、`test_profiles.py`、`test_profile_contracts.py`、`test_cli.py`。`nodewatch.json` はfalseのまま、Schemaでもnodewatchのtrueを拒否する。
- 専用コミット1件とし、`mise run check` 合格後に管理者がコミットを確認する。試験終了後にrevertするかは8節D6。

## 7. 限定試験手順（Testnetから、承認後）

条件: 1回20 Height、チャンク幅20、実行予算120秒、各ネットワーク2回。`--budget-seconds` の既定は1200秒のため、**live操作の全てに120を明示する**。`--max-heights` の既定2000も証拠の20で制限される。20 HeightのTx文書の取得上限は20,000件・32 MiBのまま（超過時は範囲を分割する）。

```sh
umask 077
L=/home/tsuduri/snr-live-p106
N=testnet
cd /home/tsuduri/symbol-network-report
S=(mise exec -- uv run --locked --no-sync symbol-network-report)
C=(--config $L/config/$N.toml --evidence $L/evidence/$N.toml --network $N --data-root $L/data/trial --budget-seconds 120)
```

| 段階 | コマンド | 期待 | 実行者 |
|---|---|---|---|
| T0 | 4節の確認、`mise run check`、`git status` が空、対象コミットの記録 | 全て開始条件内 | 運用者・Report |
| T1 | `"${S[@]}" chain inspect "${C[@]}"` | 終了コード0、`independent_seed_matched: true` | Report |
| T2 | 管理者の端末で `chain inspect --show-chain-id "${C[@]}"`、続けて `chain register --chain-id <ID> --reference <名> "${C[@]}"` | 0 | 管理者 |
| T3 | `"${S[@]}" chain activate --chain-id <ID> --reference <名> --data-root $L/data/trial` | 0 | 管理者 |
| T4 | 4節で得た確定Height F から開始点 S=F−19 を決め、`collect init --start-height <S> --reference <名> "${C[@]}"` | 0 | 管理者 |
| T5 | `/usr/bin/time -f '%e s %M KiB' timeout --preserve-status --signal=INT 180 "${S[@]}" collect run --max-heights 20 --chunk-heights 20 "${C[@]}"`（1回目） | 0、`commits: 1`、`blocks: 20` | Report |
| T6 | 4節の再確認。問題があれば終了 | 開始条件内 | 運用者 |
| T7 | 確定が20 Height以上進んだ後（目安15〜30分）に同じコマンド（2回目・差分） | 0、`blocks: 20`（進行が少なければ1〜19、進行なしなら0） | Report |
| T8 | 4節の再確認、`jobs list --data-root $L/data/trial` の件数・状態だけを記録 | 2件のcollectを含め全てcompleted | Report |

- 2回目が0件なら空差分の確認とみなし、非空差分は未確認と記録する。追加実行は行わず管理者に確認する。
- 終了コード: 3 deferredは原因の解消後に管理者が再開を判断する。4 blockedと5 failedは**その場で終了**し、unblockしない。自動再試行・常駐・timerは使わない。
- 120秒の予算切れは `deferred`。180秒の `timeout` は二重の歯止めで、割り込み時はジョブを `interrupted` と記録して終わる。割り込み時の終了コードは6で、確定済みのcommits/blocksを表示する（9-1）。`--preserve-status` がないと `timeout` は124を返す。登録・有効化の途中で割り込んだ場合は、`chain list` で保存の有無を確認してから判断する。
- 記録する値: コミット、UTC時刻、終了コード、固定コード、commits/blocks/caught_up、所要秒、最大RSS、前後の4節の値（共有するのは割合と判定）。Chain ID、Seed、ハッシュ、URI、証拠、DB内容は記録しない。
- MainnetはTestnetの2回が合格し、管理者が結果を確認した後に、T0から独立に行う。Testnetの値（版・認証・開始点・証拠）を流用しない。
- 合格条件: T1〜T8が期待どおりで、前後でノードの健康・資源に異常がないこと。合格しても20 Height×2回の範囲の証拠であり、100 Height以上への拡大、Phase 1完了、本番稼働の許可ではない。

## 8. 管理者の判断事項

管理者の回答（2026-11-29）: 基本的に推奨案を採用。

| ID | 決定 |
|---|---|
| D1 | 運用者による限定的なREST・Dockerの読取確認を許可 |
| D2 | **保留。** 認証モードの実態確認後に判断 |
| D3〜D5 | 推奨どおり（Seedの根拠、epochAdjustmentの適用根拠、RepoDigests） |
| D6 | **保留。** 事前確認の結果が揃ってから承認。試験専用コミット方式を採用 |
| D7〜D11 | 推奨どおり。実機試験中は開発エージェントを終了し、管理者が設定・証拠を作成して実行 |
| D12 | **保留。** `chain inspect` 合格後にネットワーク別に承認 |

（回答時点。その後のD2・D6・D9の承認は10節）本番MongoDBの読取は未承認。`chain inspect` はMongoDBを読むため、D2・D6の承認とMongoDB読取の承認が揃うまで実行できない。以下は判断時に提示した内容。

| ID | 判断 | 推奨 | 理由・影響 |
|---|---|---|---|
| D1 | 4節のREST/Docker確認の実施許可（運用者、読取のみ） | 許可 | 実行前の状態確認に必要。書込みなし |
| D2 | 認証モードの実態。noneなら残余リスクを受容するか | 実態確認後、noneならB案どおり受容 | DB側の書込拒否がない。実装は固定読取のみ |
| D3 | Seedの主根拠と照合用の採用 | Python SDK v3.3.3＋bootstrapプリセット | 3-1。shoestringパッケージ単独は独立性が低い |
| D4 | epochAdjustmentを世代全体に適用する根拠として3-2を受け入れるか | 両ネットとも受け入れる | 日時変換の前提。受け入れない場合、登録を行わない |
| D5 | digestの採用値（RepoDigests）とbroker相違・空の場合の扱い | RepoDigests。相違または空なら保留 | Reportは照合できないため記録の正確さが要点 |
| D6 | プロファイル有効化の範囲と試験後の扱い | 専用コミットで有効化し、両ネットの試験終了後にrevert | ネットワーク別の制御がない（6節） |
| D7 | AIからの分離方法と実行者 | 管理者の端末で記入・実行（T5/T7を含む）。専用ユーザーは今回は作らない | 同じOSユーザーのため権限だけでは隔離できない |
| D8 | 試験データの位置づけと保存 | 受入用とし、正式データの起点にしない。削除は別途承認 | 基本設計5-9により自動削除しない |
| D9 | 開始条件と時間帯（4節の閾値、既存監視での同期確認者） | 4節の案、低負荷の時間帯 | 先端との差はReportでは判定できない |
| D10 | 開始点と2回目の時期（S=F−19、確定が20進んだ後） | 案のとおり | 2回目を実差分にするため |
| D11 | 証拠の有効期間と承認の参照名 | 3日以内 | 長い許可を残さない |
| D12 | 世代登録・有効化の承認（ネットワーク別） | T1合格後に個別承認 | 有効世代の記録は追記専用で取り消せない |

D3・D4・D6・D7・D8・D12は特に影響が大きい。D1とD2・D5の確認結果が揃うまで、証拠ファイルは完成しない。

## 9. 中断処理の修正とD1の事前確認

### 9-1. 中断処理（実機試験開始前の必須修正、完了）

- 原因: 割り込みを記録した後に再送出し、CLIが受けていなかった。このため終了コードが6にならず、tracebackが出ていた。
- 修正: `collector.py` は割り込みを結果として返し、確定済みのcommits/blocksを表示する。`cli.py` はジョブ外と記録中の割り込みも終了コード6とする。スレッドとファイナライザの例外は、既定のtracebackの代わりにクラス名だけを表示する。
- 回帰試験 `tests/test_interrupt.py` 16件: 取得中、コミット中（ロールバック）、記録中の2回目、接続の終了処理、他のlive操作、別プロセスへの実SIGINT、再開後の重複・欠落なし。
- 秘密情報: 例外のメッセージ・原因・文脈、スレッド名、資格情報の環境変数（実ドライバーの接続失敗を含む）、Seed、ブロックHash、接続先、証拠のdigestを仕込み、stdoutとstderrに出ないことを確認した。pymongoがtracebackを直接出すのは購読者の例外だけで、購読者は使っていない。
- 変異確認: 修正箇所4つを1つずつ無効化すると、すべて試験が失敗する（1件は割り込みで試験が中断）。作業ツリーは復元済み。
- 手順書と同じ `timeout → mise → uv` 経由でも、模擬チェーンで終了コード6・tracebackなし・ジョブの `interrupted` を確認した。
- 残る制約: `main()` に入る前（モジュール読込中）の割り込みではPython標準のtracebackが出る。この時点で設定・証拠・資格情報は読んでいない。SIGTERM/SIGKILLは記録なしで終了し、次回に `abandoned` となる（従来どおり）。引数の誤りでは、argparseが不明な引数をそのまま表示する。

### 9-2. 運用者用の確認スクリプト

tsuduriはDocker権限を持たず、D1の実行者は運用者であるため、`tools/phase1/check_live_readiness.py` を用意した（試験は `tests/test_live_readiness_script.py`、模擬のみ）。固定のdocker inspect/port/stats/execと `GET /node/health`・`/chain/info` だけを行い、MongoDBへは接続しない。コンテナ名、アドレス、環境変数、Hash、生出力は表示しない。digestは、指定した場合だけ0600の新規ファイルへ書く。

運用者の作業ツリーで最新の `feat/phase1-completion` を取得し、ネットワークごとに実行する。

```sh
umask 077
python3 -I tools/phase1/check_live_readiness.py --client 名 --broker 名 --db 名 --rest 名 --rest-port ポート --digest-file "$HOME/p106-testnet-digests.json"
```

- 所要は約3分。終了コード0は `problems` が空、3は問題あり、1は確認失敗、6は中断。3または1なら繰り返さず報告する。
- 標準出力のJSONは共有できる。digestファイルは共有せず、管理者が証拠の記入に使う。
- `auth_arguments` が1以上なら認証引数あり。0でも `config_file_arguments` が1以上なら設定ファイルを運用者が手元で確認し、none / read_onlyだけを伝える。両方0なら認証引数なし。
- 既存監視による先端との差は判定できないため、管理者が別に「正常／遅延／不明」を記録する。
- 稼働版のうちCatapultとRESTはタグの確認までで、実版の照合は `chain inspect` が行う。

### 9-3. 結果（2026-11-29）

| 項目 | 結果 |
|---|---|
| ホスト（tsuduri、22:16 UTC = 11-28） | available 10 GiB、/ 空き約48%、vmstat後続3サンプルのwa 0%、idle 95〜96%。開始条件内 |
| データ保存先 | 未作成（既存ディレクトリなし） |
| Testnet / MainnetのDocker・REST確認 | **未実施（運用者の実行待ち）** |
| 認証モード（D2）・digest（D5） | **未確認（同上）** |
| 既存監視による同期状態（D9） | **未確認（管理者の記録待ち）** |

記録: スクリプト作成中、認証引数の個数を数える処理の試験が、同じホストの実mongodプロセスの `/proc` を読んだ（pytest内で2回、手動で1回）。プロセス名とコマンドラインを読んで個数だけを出力し、環境変数の読取は権限で拒否された。値の表示・保存、MongoDBへの接続はない。D1の実行者を運用者とする範囲から外れるため、この個数はD2の根拠にせず、試験は疑似ディレクトリだけを読む形に直した。


## 10. 運用者確認と管理者承認（2026-11-29）

運用者 harvestasya が 7dad2fa の check_live_readiness.py を両ネットワークで実行し、終了コード0、problems空を報告した。実機の確認結果は運用者提供ログによる。

| 項目 | Testnet | Mainnet |
|---|---:|---:|
| available GiB | 10.6 | 10.5 |
| ホストFS空き% | 46.7 | 46.7 |
| DBメモリ使用率% | 67.89 | 64.10 |
| DBデータ領域空き% | 48 | 48 |
| 最大wa% | 0 | 0.3 |
| Height進行 | +5 | +7 |
| 確定Height進行 | +16 | +20 |

両ネットワークの4コンテナはrunning、再起動0、OOMなし、REST/DB up、公開はloopbackのみ。MongoDB実版7.0.45、Catapultタグgcc-1.0.3.11、RESTタグ2.5.2。各RepoDigests 1件、client/broker一致。digest実値は運用者の私有ファイルのみ。タグは実版の証明ではない。認証関連引数、設定ファイル引数、root user環境変数の件数は全て0。これらは認証なしと整合するが、検査単独で完全に証明するものではない。

管理者は2026-11-29 07:47 JSTに、(1)両ネットワークの同期正常、(2)認証なしの残余リスク受容、(3)試験専用プロファイル有効化と限定MongoDB読取を承認・確認した。D2は同一ホストloopback・固定読取に限定したnoneのリスク受容、D6は試験専用コミット方式、D9は同期正常の管理者確認として記録する。D1/D5の事前確認条件は満たす。D3/D4/D7/D8/D10/D11は8節の決定を維持する。実際の認証モードは管理者が手元で確認して設定に記入し、相違時は停止する。

次は開発エージェントがMongoDB/REST候補だけを試験用に有効化する独立コミットを作り、全通常試験と無効設定・証拠欠損・未知版の拒否を確認する。NodeWatchは無効のまま。エージェントは実機接続せず、私有設定・証拠・digestを読まない。管理者がコミットを確認し、エージェントを終了後、Testnet専用設定・証拠をGit外で作成してT0/T1のみ実行する。証拠は最大3日、20 Height/120秒の試験条件を維持。実行直前の資源・同期・認証を再確認する。Mainnet設定・証拠はTestnet合格まで作らない。D12は未承認のまま、T1成功時点で停止して固定コードと一致判定のみを報告する。登録・有効化・collect・本番運用・mainマージ・データ削除は今回の承認に含めない。実機接続・有効化の実施そのものはまだ未実行。


## 11. 試験専用の有効化とTestnet T1の手順（2026-11-29）

### 11-1. 実施したこと

| コミット | 内容 |
|---|---|
| f102bbf、fc03c3f | 通常試験の接続ガード。試験自身がbindしたloopbackポート以外への接続と名前解決を拒否し、拒否が起きた試験を失敗させる。有効化後は候補の拒否だけで試験の接続を防げないため先に追加した。revertの対象外 |
| **62fa597** | 試験専用の有効化。mongodb / symbol-rest の `runtime_enabled` をtrueにした。D6により両ネットワークの試験終了後にこの1件をrevertする |

- NodeWatchは無効のまま。Schemaは、有効にできる組を次の完全一致2件に固定した（NodeWatchや、ID・版・対応版を変えた文書をtrueにすると読込自体が失敗する）。
  - `mongodb-catapult-1.0.3.11-mongo7` 版2（catapult:1.0.3.11、mongodb:7.0.45）
  - `symbol-rest-2.5.2` 版2（rest:2.5.2）
- 維持した拒否（いずれも接続・データルート作成より前、終了コード4）: 設定なし/無効、証拠の欠落・権限・不備・確認false・期限切れ・期間逆転・認証/配置の相違、未知版、片方でも無効化されたプロファイル。live操作4種（inspect / register / collect init / collect run）のそれぞれで確認した（期限切れはinspectのみ）。
- 実行時の版の相違（`source_version_mismatch`）とSeedの相違（`independent_seed_mismatch`）の停止も試験した。模擬試験は許可判定を差し替えず、実際の判定を通す。
- Mainnet: プロファイルはネットワーク別でないため、Testnet専用ファイルに `--network mainnet` を指定すると `network_disabled`、証拠だけない場合は `operator_evidence_missing` となることを試験した。
- `mise run check`: **640件合格**（最終状態で5回連続）。修正前は、有効化後の5回中2回で接続ガードのteardownエラーが1件出た（試験本体は合格）。pymongoの監視スレッドが `close()` 後も短時間残り、次の試験中に接続を試みたことが原因で（単独の再現で確認）、fc03c3fで発生元の試験内で待つようにした。
- 変異確認: 判定を1箇所ずつ弱めた16件を全て検出（初回はsymbol-restのSchema固定1件が未検出で、試験を追加）。
- revertの予行: 複製上で62fa597は競合なくrevertでき、543件合格。
- **行っていないこと**: 実機接続、私有ファイル・digestの読取、`/home/tsuduri/snr-live-p106/` の作成・参照、Mainnetの設定・証拠の作成、世代登録・有効化、collect、mainへのマージ。

### 11-2. 準備（管理者、開発エージェントの終了後）

実行は全てtsuduriの同じbash端末で行う。記入した値をコマンド引数に書かない（履歴に残るため）。

```bash
umask 077
cd /home/tsuduri/symbol-network-report
git fetch origin && git status -sb            # feat/phase1-completion、差分なし、originと一致
git merge-base --is-ancestor 62fa597 HEAD && echo enabled-commit-present
git show --stat 62fa597                       # 有効化コミットの確認
mise run check                                # 失敗したら中止

L=/home/tsuduri/snr-live-p106
N=testnet
test ! -e "$L" && install -d -m 700 "$L" "$L"/{config,evidence,data,records}
test ! -e "$L/config/$N.toml"   && install -m 600 examples/config.toml "$L/config/$N.toml"
test ! -e "$L/evidence/$N.toml" && install -m 600 examples/operator-evidence.toml "$L/evidence/$N.toml"
```

`$L` が既にある場合は上書きせず、中身を管理者が確認する。雛形のままでは設定は `network_disabled`、証拠は `operator_confirmation_missing` で止まる。`data/trial` は作らない（T1では作成されない）。

#### 設定 `config/testnet.toml`

`vim -n -i NONE "$L/config/$N.toml"`（スワップと履歴を残さない）で編集する。`[networks.testnet]` だけを置き、mainnetの節は書かない。

| キー | 記入 |
|---|---|
| `enabled` | 全ての記入と確認が終わった最後に `true` |
| `mongo.host` / `rest.host` | `"127.0.0.1"`（認証なしはloopbackのIPリテラルだけを受け付ける） |
| `mongo.port` / `rest.port` | **Testnetの**公開ポート。Mainnetのポートと取り違えない |
| `mongo.auth` | 管理者が手元で確認した実態。`"none"` でなければ記入せず停止して報告 |
| `mongo.tls` / `rest.tls` | `false` |

#### 証拠 `evidence/testnet.toml`

`vim -n -i NONE "$L/evidence/$N.toml"` で編集する。キーの追加・削除は拒否される。

| キー | 記入 |
|---|---|
| `independent_seed` | 3-1の主根拠（Python SDK v3.3.3のTestnet）とbootstrapプリセットを管理者が自分で開き、一致を確認した64桁hex。**ノードRESTの値を写さない** |
| `seed_reference` | `"symbol-sdk-py-v3.3.3"` |
| `epoch_adjustment_seconds` | `1667250467`（3-2、D4） |
| `catapult_version` / `mongodb_version` / `rest_version` | `"1.0.3.11"` / `"7.0.45"` / `"2.5.2"`。異なる値は `profile_not_approved` で止まる |
| `catapult_image_digest` / `mongodb_image_digest` / `rest_image_digest` | 運用者のTestnet用digestファイルの `client` / `db` / `rest` の `sha256:…`（`broker` は `client` と同値） |
| `mongo_auth` | 設定と同じ値 |
| `deployment` | `"same_host"` |
| `sync_monitoring_confirmed` / `resource_baseline_confirmed` / `read_approved` | 11-3のT0が全て開始条件内であることを確認した後に `true` |
| `approval_reference` | 承認記録の名前。例 `"p106-testnet-20261129"`（英数字と `._:-`、64文字以内） |
| `approved_at` / `expires_at` | `date -u +%FT%TZ` と `date -u -d '+3 days' +%FT%TZ` の出力。引用符なし。**3日以内は実装が強制しない**（上限90日）ため管理者が守る |
| `max_heights_per_run` | `20` |

確認（値は表示しない。`600 tsuduri` が2行）:

```bash
stat -c '%a %U' "$L/config/$N.toml" "$L/evidence/$N.toml"
ls "$L/config" "$L/evidence"                  # testnet.tomlだけ（mainnetとエディターの控えがない）
```

### 11-3. T0（実行直前）

4節の確認を両ノードについて行う。運用者はTestnet/Mainnetそれぞれで9-2のスクリプトを `--digest-file` なしで実行し、終了コード0と `problems` が空であることを確かめる。認証モード、既存監視の同期状態、低負荷の時間帯を管理者が再確認する。1つでも外れたら証拠の3項目をtrueにせず中止する。その後に証拠の3項目と設定の `enabled` をtrueにする。

### 11-4. T1（chain inspect、1回だけ）

```bash
umask 077
cd /home/tsuduri/symbol-network-report
L=/home/tsuduri/snr-live-p106
N=testnet
S=(mise exec -- uv run --locked --no-sync symbol-network-report)
C=(--config "$L/config/$N.toml" --evidence "$L/evidence/$N.toml" --network "$N" --data-root "$L/data/trial" --budget-seconds 120)

{ date -u +%FT%TZ; git rev-parse HEAD; } | tee "$L/records/t1-$N.meta"
timeout --preserve-status --signal=INT 180 "${S[@]}" chain inspect "${C[@]}" > "$L/records/t1-$N.json"; rc=$?
echo "rc=$rc" | tee -a "$L/records/t1-$N.meta"; cat "$L/records/t1-$N.json"
test ! -e "$L/data/trial" && echo no-data-root
```

- `--show-chain-id` を付けない。`C` にネットワーク名以外の変更を加えない。
- 読取内容: RESTは `/node/health`、`/node/info`、`/node/server`、`/network/properties`、`/blocks/1` のGET各1回。MongoDBは `buildInfo`、Height 1の識別項目の `explain`（queryPlanner）と `find` 各1回、およびドライバーの接続確認（hello）。書込み、データルート作成、ジョブ記録はない。
- 確定Height・Tx・確定記録は読まないため、T1の合格はそれらの互換性を示さない。

合格条件: `rc=0`、`independent_seed_matched` が `true`、`no-data-root` が表示されること。

```json
{"independent_seed_matched": true, "versions": ["catapult:1.0.3.11", "mongodb:7.0.45", "rest:2.5.2"]}
```

| 終了コード / code | 意味 | 対応 |
|---|---|---|
| 2 | 引数の誤り | 接続なし。入力を確認 |
| 4 `invalid_configuration`・`network_disabled` | 設定の不備・無効 | 接続なし。管理者が手元で修正 |
| 4 `cannot_read_evidence`・`unsafe_evidence_file`・`invalid_operator_evidence`・`operator_confirmation_missing`・`invalid_approval_window`・`approval_not_valid_now`・`evidence_auth_mismatch`・`evidence_deployment_mismatch`・`operator_evidence_missing`・`invalid_approval_reference`・`invalid_epoch_adjustment` | 証拠の不備 | 接続なし。管理者が手元で修正 |
| 4 `profile_not_approved` | 証拠の版が承認版と異なる、または有効化コミットでない | 接続なし。**実版に合わせて緩めず**報告 |
| 3 `memory_guard`・`disk_guard`・`io_wait_guard`・`resource_unknown` | 資源条件 | 接続なし。解消後に管理者が判断 |
| 3 `node_unhealthy`・`source_unavailable`・`source_evidence_missing`・`run_budget_exhausted` | 接続後の一時要因の可能性 | 繰り返さず報告 |
| 4 `source_version_mismatch`・`network_mismatch`・`seed_mismatch`・`independent_seed_mismatch`・`nemesis_hash_mismatch`・`epoch_adjustment_mismatch`・`identity_evidence_missing`・`nemesis_evidence_missing`・`source_invalid`・`source_read_limit`・`source_setup_failed` | 接続後の矛盾・契約外 | **その場で停止**。証拠を実機の値に合わせない |
| 5 / 6 | 内部エラー / 中断 | 停止して報告 |

「接続なし」の記入修正後の再実行以外は、再試行しない。表にない `code` は停止して報告する。`deployment` / `auth` の相違（`evidence_auth_mismatch` / `evidence_deployment_mismatch`）は記入の誤りか実態の相違かを確認する。`internal error:` は標準エラーにクラス名だけが出る。

### 11-5. T1後の停止

- 終了直後に4節の資源・健康を両ノードで再確認する。
- 開発側へ伝えるのは、終了コード、`code`（あれば）、`independent_seed_matched`、`no-data-root` の有無、前後の資源判定だけ。Chain ID、Seed、Hash、ポート、digest、設定・証拠の内容は伝えない。
- **D12（世代登録・有効化）は未承認。** T1が合格しても `--show-chain-id`、`chain register` / `activate`、`collect` へ進まない。Mainnetの設定・証拠も作らない。T1の結果を管理者が確認し、D12を別途判断する。
- 判断まで間が空く場合は、設定の `enabled` を `false` に戻す。

状態: **手順の準備まで完了。T0/T1は未実施（管理者の実行待ち）。**


## 12. 2026-12-01の再確認と承認

管理者の明示許可により、運用者アカウント（harvestasya）の開発エージェントが9-2のスクリプトを各ネットワーク1回、`docker ps`（名前とイメージのみ）を1回、Mainnetの `GET /chain/info` を1回実行した。MongoDBへの接続、digestファイルの読取はない。スクリプトは7dad2faの版（以降の変更なし）。

| 項目（JST） | Testnet（21:58〜22:01） | Mainnet（22:01〜22:04） |
|---|---|---|
| 終了コード / `problems` | 0 / 空 | 0 / 空 |
| 4コンテナ | running、再起動0、OOMなし | 同左 |
| DB・RESTの公開 | loopback限定 | 同左 |
| 認証引数 / 設定ファイル引数 / ROOT変数 | 0 / 0 / 0 | 0 / 0 / 0 |
| digest | 各1件、client/broker同一 | 同左 |
| DBメモリ / DB領域使用 | 68.64% / 52% | 63.96% / 52% |
| available / ルートFS空き / 最大wa | 9.0 GiB / 46.5% / 0% | 8.7 GiB / 46.5% / 0% |
| Height進行 / 確定Height進行（約3分） | +5 / +16 | +5 / 0 |

- Mainnetの確定Heightは22:04の6000740から22:07に6000760へ増えた。管理者によれば確定の間隔は最長15分（当方では未検証）。4節の30分の条件は変えない。
- 版はCatapultタグgcc-1.0.3.11、RESTタグ2.5.2、MongoDB 7.0.45で10節と同じ。digestが10節の時点と同じかは比較していない。今回の値は `/home/harvestasya/p106-{testnet,mainnet}-digests-20261201.json`（0600）にあり、10節のファイルと一致するかは証拠の記入前に管理者が確認する。不一致なら停止する。
- コンテナとネットワークの対応は名前による。実際の照合はT1が行う。
- 管理者の回答（2026-12-01）: D2は認証なしの残余リスクを受容、D9は両ネットワークとも正常、D6は承認（有効化は62fa597で実施済み）、**本番MongoDBの読取はTestnetのみ承認**。10節の限定読取の承認のうち、Mainnetの読取はTestnet合格後の別承認とする。提示した範囲は `chain inspect` と20 Height×2回だが、11-5のとおりT1で停止し、登録・有効化（D12）とcollectへは進まない。
- D7の「実機試験中は開発エージェントを終了」は、Docker権限とsudoを持ちtsuduriの0600ファイルも技術的に読める運用者アカウントのセッションにも適用する。
- 12-01の値は承認の判断材料であり、T0を省略する根拠にしない。`approval_reference` と有効期間は実施日に合わせる。


## 13. 軽量化したTestnet試験（2026-12-01承認）

### 13-1. 管理者の承認

| 事項 | 決定 |
|---|---|
| D12（Testnet） | `chain inspect` の合格を条件に、登録・有効化を事前承認。T1後の停止をなくす |
| collect（Testnet） | 20 Height・120秒・2回までを承認 |
| Seedの確認（D3の変更） | 管理者が開くのはPython SDK v3.3.3のみ。bootstrapプリセットとの一致は3-1の調査済みとする |
| digest（12節の変更） | 12-01の値を使い、10節の時点の値とは比較しない。Reportは照合できず記録に留まる。D5は維持 |
| `mise run check`、`git show --stat 62fa597` | 実行時は再実行しない。スクリプトが作業ツリーの差分を拒否し、HEADを記録する |
| T6の簡略化、T8の `jobs list` の省略 | 前後の全確認は残す |

- 理由: 登録・有効化の追記専用の記録は `data/trial` 内の `registry.sqlite3` だけに残り、D8により正式データの起点にしない。Chain IDの手作業の転記はinspectの値を写すだけで、独立した確認にならない。
- 維持: D7（開発エージェントの終了。運用者アカウントのセッションを含む）、4節の開始・中止条件、証拠の有効期間3日以内、再試行なし、D6のrevert、データ削除の別承認。
- **Mainnetの読取、100 Height以上、本番稼働、mainへのマージは承認に含まない。**

### 13-2. 手順

1. 開発エージェントを終了する。tsuduriの作業ツリーを本コミット以降に更新する（`git pull --ff-only`）。
2. 11-2の `umask 077` 以降の作成手順で、Testnetの設定と証拠だけを作る。確認の3項目と `enabled` はまだ `false` とする。`approval_reference` は実施日に合わせる。
3. 運用者が両ノードで9-2のスクリプトを `--digest-file` なしで実行し、終了コード0、`problems` が空、4節の開始条件内であることを確かめる。管理者が監視の同期状態と認証モードを確認する。その後、証拠の3項目、最後に `enabled` を `true` にする。Testnetの確定高さFは `/chain/info` で得る。
4. tsuduriで1回目を実行する。`records` は手順2で作成される。

   ```bash
   cd /home/tsuduri/symbol-network-report
   python3 -I tools/phase1/run_live_trial.py first F
   ```

5. 確定が20 Height以上進むのを待つ（目安15〜30分）。両ノードのDBメモリと健康が4節の開始条件内であることを見る。外れたら終了する。
6. 2回目: `python3 -I tools/phase1/run_live_trial.py second`
7. 手順3の確認を両ノードで再実行し、`enabled` を `false` に戻す。

- 合格条件: 両方が `OK`、前後の確認に異常がないこと。2回目の `blocks` が0なら空差分の確認とみなし、非空差分は未確認と記録する。
- 停止（`STOP`）時は再実行せず報告する。終了コードと `code` の意味は11-4の表に従う。inspectで止まり「接続なし」に当たる場合だけ、記入を直して `first` を再実行できる。登録以降で止まると `data/trial` が残り、`first` は拒否される。削除・再開は管理者が判断する。
- 開発側へ渡すのは `records/` の記録と前後の判定だけとする。`data/trial` のパスはChain IDを含むため渡さない。

### 13-3. スクリプトの確認

- `tools/phase1/run_live_trial.py` はTestnet・20 Height・120秒を固定し、inspect → register → activate → init → collect の順に進む。表示と記録は固定の項目だけで、Chain IDを含まない（実行中のプロセス引数には現れる）。実行ごとの時間切れは180秒で、Ctrl-Cと同じくSIGINTを全体へ送って記録の完了を待つ。
- 案ではbashを提示したが、スクリプト内の `timeout` は別のプロセスグループになりCtrl-Cが届かないため、Pythonに変えた。
- 試験 `tests/test_live_trial_script.py` 30件: 実CLIを別プロセスで模擬チェーンに対して実行（接続と資源検査だけを差し替え）。全工程の停止、Seed不一致、予期しない出力、中断、時間切れ、Chain ID等の非表示を確認した。変異9件を全て検出。`mise run check` は670件合格。
- **実機、および実際のmise・uv経由での実行は未確認。**

状態: **承認と準備まで完了。実機は未実施（管理者の実行待ち）。**
