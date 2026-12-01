# P1-06 隔離MongoDB再試験 引継ぎ（Docker権限を持つ運用者・2026-11-29）

> **完了（2026-11-29）:** 隔離再試験は5回目（d3acff2）で合格し、管理者が受け入れた。追加の隔離再試験は不要で、本書の実行許可は終了とする。以下は引継ぎ時点の記録であり、「未実行」「未確認」「483件」「初回失敗の原因は未特定」等は当時の状態を表す。実測結果と原因は[P1-06](p1-06-vertical-and-live.md) 3節、次の作業は[実機小範囲試験の事前準備](p1-06-live-preparation.md)を参照する。禁止事項は引き続き有効。

## 目的と権限

ユーザー指示（2026-11-29）により、既存Docker権限を持つユーザー側のエージェントで隔離MongoDB再試験をやり直す。許可する範囲は、使い捨て隔離試験スクリプトの実行、その失敗原因の調査・修正・再試験、記録、コミットまでとする。**実機読取、プロファイル有効化、世代登録・有効化、`collect`等のlive操作、Phase 2の承認ではない。** [従来の引継書](local-agent-handoff.md)の本番保護と外部AI利用境界は、Docker権限のあるユーザーで作業する場合も維持する。矛盾時はAGENTS.mdと基本設計を正本とする。

## 読む資料

1. AGENTS.md、[local-agent-handoff.md](local-agent-handoff.md)
2. [p1-06-vertical-and-live.md](p1-06-vertical-and-live.md)（3〜6節）
3. [p1-02-c3-isolated-tests.md](p1-02-c3-isolated-tests.md)、[p1-02-models-and-profiles.md](p1-02-models-and-profiles.md) 13〜15節
4. [p1-04-acquisition-and-metrics.md](p1-04-acquisition-and-metrics.md) 1節、tools/phase1/check_isolated_mongo.py

## 引継ぎ時点の事実

- ブランチ `feat/phase1-completion`、実装の最終コミットは `99e1531`。tsuduri環境で `mise run check` 483件合格。
- 追加した未実行の確認: buildInfo読取、find/explainへの索引名hint、索引なしhintの拒否（想定エラーコード2）、find限定ロールを2つのDBへ付けるためadmin側に作成する変更、1249 Heightの縦断（チャンク幅2000/137の一致、batchSize 500を超える実カーソル）。
- 縦断関数は模擬DBでのみ合格。実MongoDBで失敗した場合、原因が製品コード、試験スクリプト、合成データのいずれかは未確定。
- 索引なしhintのエラーコード2は実DBで未確認の想定値。別コードなら実際の拒否を確認してから試験を直し、拒否されない場合に合格扱いにしない。
- 旧版スクリプトは2回目で合格、初回失敗の原因は未特定。
- `76a129b` 単独では次のコミットの関数を参照する試験1件が失敗する（最終状態では解消）。

## 手順

1. 自分の作業ツリーで `git status --short`、現在のブランチ、ユーザーの未コミット変更を確認し、上書きしない。`git fetch origin` 後に `feat/phase1-completion` を `git pull --ff-only` で取得する。
2. `mise run sync`、`mise run check`（483件）を確認する。
3. 同期中・高負荷でないことを管理者に確認し、`free -h`、`df -h /` と、ホスト資源がP0-08の見送り条件（available<4GiB、FS空き<10%、継続wa>=10%等）に該当しないことを確認する。該当すれば延期する。
4. 次だけを確認する。imageがなければpullせず停止して報告する。残存コンテナがあれば削除せず報告する。

```sh
docker --host unix:///var/run/docker.sock image inspect mongo:7.0.45 --format '{{.Id}}'
docker --host unix:///var/run/docker.sock ps -a --filter name=snr-isolated- --format '{{.Names}} {{.Status}}'
```

5. 隔離試験を1回実行する。

```sh
mise exec -- uv run --locked --no-sync python tools/phase1/check_isolated_mongo.py
```

6. 成功条件は終了コード0と `isolated MongoDB: PASS`。終了後に残存コンテナがないことと資源を再確認する。
7. 失敗時はSTEP/ERROR行から原因を調べ、修正と `mise run check` の後に再実行する。原因不明のまま繰り返さない。同じ段階で2回続けて失敗したら停止して報告する。検証の削除や、根拠のない期待値変更で合格扱いにしない。
8. 結果（コミット、コマンド、STEP、終了コード、所要時間、前後の資源、残存なし）をP1-06 3節と進捗表へ記録し、AGENTS.mdの規則でコミットする。pushはユーザーの指示を待つ。

## 禁止事項

- Dockerで許可するのは4節の確認2件と隔離試験スクリプトだけ。既存コンテナへのexec/logs/inspect/stop/restart/rm、一覧の全表示、volume/network操作、image取得/削除、socketやグループの変更、sudoを行わない。
- 本番MongoDB/RESTへの接続、ポート探索、ノードの設定・データ・秘密ファイルの閲覧、環境変数全体の表示をしない。
- Report実行ユーザー（tsuduri）へDocker権限を付与しない。tsuduriの作業ツリーを書き換えない。
- runtime_enabledの変更、timer・常駐サービス、main へのmerge、強制push、Phase 2への移行をしない。

## 合格後に残るもの

隔離再試験の合格はP1-06の一部だけを満たす。両ネットワークの実機小範囲試験はP1-06 4節の管理者確認・承認の後に別途行い、それまでPhase 1は条件付き保留とする。
