# P1-06 — 縦断試験・小範囲実機試験

- 状態: 模擬縦断試験合格 / 隔離MongoDB再試験・実機小範囲試験は管理者待ち（**Phase 1は条件付き保留**）
- 正本: [基本設計](../basic-design.md) 3-6、3-8〜3-10、4-11、10、11-1、12、13-2
- 前段: [P1-03](p1-03-chain-and-period.md)、[P1-04](p1-04-acquisition-and-metrics.md)、[P1-05](p1-05-storage.md)

## 1. 実行構成

`collector.py` の1回の有限実行: ロック→ジョブ開始（中断検出・未解除blockedの拒否）→世代/ストリーム読込と保存検証→健康・版・識別・確定・旧アンカーのゲート→確定観測の記録→確定上限までの逐次チャンク（取得→検証→末尾のREST照合→固定アンカー再確認→原子的保存）→終了。確定上限は開始時に固定する。各チャンク前に予算、資源、管理者確認の有効期間を検査し、超過時は保存済み位置でdeferred終了する。チャンク間100ms、単一ジョブ、常駐なし。初回開始Heightは `collect init` で管理者が指定し、`collect run` は開始点や世代を作らない。設定不足（開始点なし・世代なし等）はfailed、矛盾はblocked（unblockまで再実行拒否）、待機で解消し得る状態はdeferred。

`preflight.py` は接続前にavailable 4GiB未満、データルートの親FS空き10%未満、1秒×3回連続のwa 10%以上で延期する（Phase 0暫定値）。DBコンテナの上限比85%と再同期はReportから観測できないため管理者が実行前に確認する。

CLI: `profiles list`、`metrics list|validate`、`chain list|inspect|register|activate`、`collect init|run`、`jobs list|unblock`。終了コードは0完了、2引数、3 deferred、4 blocked、5 failed、6中断。出力は固定コードと件数のみで、Chain IDは管理者が `--show-chain-id` を付けた場合だけ表示する。実行には (1) enabled設定、(2) 有効な管理者確認ファイル、(3) 実行許可済みプロファイル、(4) 登録・有効化済み世代の全てが必要。(3)は全候補がfalseのため、現時点では全live操作が接続・データルート作成前に `profile_not_approved` で停止する。

## 2. 模擬縦断試験（2026-11-29、sakia・tsuduri）

環境: Ubuntu 26.04、Python 3.15.2、uv 0.13.10、SQLite 3.54.1、既存uv.lock。`mise run check`（lock、Ruff lint/format、pytest）**483件合格**を3回連続で確認。依存追加・ロック変更なし。

| 確認 | 結果 |
|---|---|
| 取得→検証→集計→保存 | 生BSON/JSONの合成チェーンを実リーダー経由で処理し、閉時間区分の件数・手数料・Vを生文書と照合 |
| 一括/差分・チャンク幅 | 幅1/2/7/13/48/49、1回/4回/48回の確定進行で中間統計の直列化が完全一致。Txあり・複数・進展なしの差分 |
| 再開 | 例外・SIGKILL（取得中）・予算切れ・障害の後に二重加算なし、完了後に一括と一致 |
| 両ネット独立 | Chain ID・DB・blockedを分離、取得元の取り違えを停止 |
| 確定拒否 | 未確定Heightの非読取、欠損、件数、fee、リンク、REST不一致、実行中の改変、確定後退、旧Hash相違、リセット |
| 実行許可 | 未許可プロファイル、無効設定、証拠の欠落/権限/期限/版/認証/配置の不一致で接続前に停止 |
| 読取限定 | ソースASTで書込系呼出し・shell・ドライバーimport位置・固定command（explain/buildInfo）を検査 |
| 試験の感度 | 主要検証13箇所を1箇所ずつ無効化する変異試験で13/13が試験失敗として検出（作業ツリーは復元済み） |
| 配布 | wheel生成成功、プロファイル資源4件の同梱を確認 |

合成計測（通信・実DBを含まない）: 2000 Heightで低密度0.28秒、Tx 9件/ブロック（約18000文書）0.81秒、プロセス最大RSS 64,716 / 108,172 KiB、DB合計約0.11 MB。実機性能の根拠にはしない。

## 3. 隔離MongoDB再試験（未実施・運用者待ち）

tsuduriはDocker権限を持たないため実行していない。`tools/phase1/check_isolated_mongo.py` にbuildInfo、hint付き固定読取、索引なしhintの拒否、バッチを超える実カーソルによる1249 Heightの縦断（幅2000/137の一致、find限定ロール）を追加した。追加部分の縦断関数は模擬DBでのみ通常pytestから確認済み。既存のDocker権限を持つ運用者が、[C-3手順](p1-02-c3-isolated-tests.md)の条件で次を1回実行する。

```sh
mise exec -- uv run --locked --no-sync python tools/phase1/check_isolated_mongo.py
```

成功条件は終了コード0と `isolated MongoDB: PASS`。失敗時はSTEP/ERROR行だけを共有する。

## 4. 実機読取前に必要な管理者確認（ネットワーク別）

| 項目 | 確認内容 |
|---|---|
| 対象・配置 | Testnet→Mainnetの順、同一ホストloopbackか、接続先（設定ファイルはGit外） |
| 認証モード | none / read_onlyの実態。noneはDB側の書込拒否がない残余リスクを受容するか |
| 版・digest | Catapult/MongoDB/RESTの版とコンテナdigest |
| 独立Seed | RESTとは別の公式根拠によるGeneration Hash Seedと参照名 |
| epochAdjustment | 同じ世代全体に適用される根拠 |
| 監視・資源 | 既存同期監視が正常、available>=4GiB、DB上限比<85%、FS空き>=10%、継続wa<10%、再同期なし |
| 範囲 | 開始Height、1回の最大Height数、試験回数、有効期間 |
| 許可 | 限定読取、プロファイル有効化、世代登録・有効化の各承認 |

プロファイル有効化は、承認後にmongodb/symbol-restの `runtime_enabled` とSchemaの制約・対応試験を変更するコミットとして行う（NodeWatchは対象外のままfalse）。環境変数や設定で迂回する経路はない。

## 5. 最小試験手順（承認後に管理者/Report実行ユーザーが実施）

設定・証拠・データルートはGit外に置き、証拠は0600、データルートの親は実行ユーザー所有とする。`$C` は共通オプション `--config 設定 --evidence 証拠 --network testnet --data-root データ` を表す（シェル配列等で指定）。出力のChain ID・証拠・設定をAIや外部へ渡さない。

1. `symbol-network-report chain inspect $C` — 版・Seed・Nemesisの一致だけを確認する。
2. 管理者のみ: `chain inspect --show-chain-id $C` でChain IDを確認し、`chain register --chain-id <ID> --reference <記録名> $C`、`chain activate --chain-id <ID> --reference <記録名> --data-root データ`。既存の有効世代がある場合は `--expected-active <旧ID>` を付ける。
3. `collect init --start-height <H> --reference <記録名> $C` — 現在の確定上限の20程度手前を指定する。
4. `collect run --max-heights 20 --chunk-heights 20 --budget-seconds 120 $C` を1回。終了コード0と `blocks` を記録する。
5. 資源・健康を再確認し、確定進行後に同じコマンドをもう1回（差分）。必要なら別データルートで `--chunk-heights 7` と比較する。
6. 続けて100→500 Heightへ広げる場合は、各段階の負荷確認と管理者判断の後に証拠のmax_heights_per_runを更新する。
7. 異常時は繰り返さず終了コードと固定コードだけを記録する。blockedは原因確認後に `jobs unblock`（再検証を省略しない）。

記録する値: 終了コード、固定コード、commits/blocks/caught_up、所要秒、最大RSS、前後のavailable・DB比・wa・健康。

## 6. 判定・未検証事項

- **模擬縦断・安全機構は合格。P1-06は隔離MongoDB再試験と両ネット実機小範囲試験が残るため未完了。Phase 1完了・v0.1完了・本番稼働許可を宣言しない。**
- 未検証: 実MongoDBでのhint/buildInfo/実カーソル、実ソケット・TLS、実版/独立Seed/digest、実負荷・取得中ピーク、実高密度ブロック、実確定差分、実FSの電源断、長期容量、実行ログ基盤全体の秘匿。
- 範囲外のまま: 値別度数・集合・集中度・連続区間、設定スナップショット履歴、世代をまたぐ期間、過去設定の適用根拠、統計リビジョン/採用版、出力、バックアップ/移行、定期起動。確定roundのuint32上位は非対応で停止する。
- 中間統計の定義はPhase 2で拡張され、定義版の変更により新しいストリームの再取得が必要になる。実機小範囲試験のデータは受入用とし、無期限保存の正式データの起点にするかは別途管理者が判断する。
