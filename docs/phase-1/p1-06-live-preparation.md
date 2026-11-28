# P1-06 — 実機小範囲試験の事前調査・準備

- 作成日: 2026-11-29
- 状態: **事前調査・準備のみ。実機接続・プロファイル有効化・世代登録/有効化は未承認・未実行**
- 正本: [基本設計](../basic-design.md) 3-8〜3-10、5-9、10-1
- 前段: [P1-06](p1-06-vertical-and-live.md)。隔離MongoDB試験は2026-11-29に管理者が合格を受け入れ、追加の隔離再試験は行わない。

本書の手順は、8節の管理者判断が揃うまで実行しない。実行者欄の「運用者」は既存Docker権限を持つユーザー、「Report」はtsuduriを指す。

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

以下は運用者がネットワークごとに実施する。コンテナ名は各自の環境の値を使う。`docker inspect` の全出力、環境変数、設定ファイル、内部IPは表示・共有しない。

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

## 6. プロファイル有効化の変更範囲（未実施）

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
| T5 | `/usr/bin/time -f '%e s %M KiB' timeout --signal=INT 180 "${S[@]}" collect run --max-heights 20 --chunk-heights 20 "${C[@]}"`（1回目） | 0、`commits: 1`、`blocks: 20` | Report |
| T6 | 4節の再確認。問題があれば終了 | 開始条件内 | 運用者 |
| T7 | 確定が20 Height以上進んだ後（目安15〜30分）に同じコマンド（2回目・差分） | 0、`blocks: 20`（進行が少なければ1〜19、進行なしなら0） | Report |
| T8 | 4節の再確認、`jobs list --data-root $L/data/trial` の件数・状態だけを記録 | 2件のcollectを含め全てcompleted | Report |

- 2回目が0件なら空差分の確認とみなし、非空差分は未確認と記録する。追加実行は行わず管理者に確認する。
- 終了コード: 3 deferredは原因の解消後に管理者が再開を判断する。4 blockedと5 failedは**その場で終了**し、unblockしない。自動再試行・常駐・timerは使わない。
- 120秒の予算切れは `deferred`。180秒の `timeout` は二重の歯止めで、割り込み時はジョブを `interrupted` と記録して終わる。実装上、割り込み時の終了コードは6にならず、`timeout` では124になり、tracebackがstderrに出る。stderrは共有しない。
- 記録する値: コミット、UTC時刻、終了コード、固定コード、commits/blocks/caught_up、所要秒、最大RSS、前後の4節の値（共有するのは割合と判定）。Chain ID、Seed、ハッシュ、URI、証拠、DB内容は記録しない。
- MainnetはTestnetの2回が合格し、管理者が結果を確認した後に、T0から独立に行う。Testnetの値（版・認証・開始点・証拠）を流用しない。
- 合格条件: T1〜T8が期待どおりで、前後でノードの健康・資源に異常がないこと。合格しても20 Height×2回の範囲の証拠であり、100 Height以上への拡大、Phase 1完了、本番稼働の許可ではない。

## 8. 管理者の判断事項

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
