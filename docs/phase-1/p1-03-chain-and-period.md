# P1-03 — Chain ID・世代・期間・確定境界

- 状態: A〜D工程内受入合格、実行許可なし
- 正本: [基本設計](../basic-design.md) 1-4、3-5、3-8〜3-11、5-3、5-7、10-2
- 根拠: [P0-03](../phase-0/p0-03-rest-chain-identity.md)、[P0-05](../phase-0/p0-05-period-finalization.md)、[P0-08](../phase-0/p0-08-integration-review.md)、[P1-02](p1-02-models-and-profiles.md)

## 実装順

- A: 固定長Chain ID、Fingerprint、識別照合、確定アンカー型、旧確定履歴との照合。
- B: 世代登録/有効世代の承認境界と永続管理の最小契約。既存世代を自動上書きしない。
- C: UTC日時・Height・プリセット、半開期間境界、空期間、確定不足時延期。
- D: 版/設定/独立Seed/接続の照合と統合ゲート、異常系試験・受入レビュー。

初期は純粋関数と合成証拠で検証する。本番接続はまだ許可しない。Chain IDはSHA-256(network byte || seed 32 bytes || nemesis hash 32 bytes)、FingerprintはSHA-256(chain ID 32 bytes || height 8-byte unsigned BE || block hash 32 bytes)。世代番号は表示用。新規世代登録・切替は管理者明示承認のみ。現在のREST設定は歴史的適用を証明しない。Height減少だけでリセット認定しない。

確定不足・再同期・観測不足は延期候補、識別/保存済み確定Hash矛盾・未知版・不正型は停止候補。詳細は各実装時に定義する。P1-04のチャンク検証とP1-05の原子的保存を省略しない。


## A. チェーン識別と確定アンカー（2026-11-29）

`chain_identity.py` に純粋な照合関数とfrozen/slotsの証拠・観測・アンカー型を追加する。Chain ID/FingerprintはP0-03で決定したバイト列に従う。内部digestはbytes32、文字列表現は小文字hex。対応networkは104/152のみ。HeightはMongo索引との互換のため正のsigned int64範囲（Fingerprintの符号化自体はunsigned BE）。bool/文字列/不正ハッシュ長は拒否する。確定roundはuint32、実MongoDBでの検索可能範囲は既存制約を維持。観測時刻はUTCであり確定時刻ではない。

識別はnode/infoとnetwork/propertiesのnetwork/Seed、両取得元のHeight1/hashを比較する。独立Seedが供給された場合も照合し、不一致はblocked。独立Seed未提供時はindependent_seed_matched=falseの候補観測のみ返す。Dの実行ゲートで必須とする。実際の設定ファイルからの取得・根拠の信頼・対応版検証はD以降。MongoDBのgenerationHashをSeedとして扱わない。

確定はchain/infoの固定Height/epoch/point/hash、両取得元の同一Heightブロック、MongoDB確定roundを照合する。欠損はdeferred、ネットワーク・Height・hash・roundの矛盾はblocked。取得済み矛盾が判明している場合は欠損より優先する（chain/info自体がない場合は比較不可）。登録済み識別の相違と旧確定アンカーのhash相違はblocked。旧アンカーは両取得元で確認する。確定Height後退・旧アンカー欠損はdeferredとし、別世代登録や保存済み進捗の巻戻しを行わない。照合成功は取得元間の限定的な整合性であって暗号学的証明でも実行許可でもない。

固定digest試験ベクトル、型境界、Seed/ネットワーク/Nemesis/確定round不一致、欠損、genesis、旧アンカーを合成試験で確認する。固定環境は未実行。Bで登録承認と世代管理、Cで期間解決、Dで証拠取得順序/版・独立Seed・統合ゲート、最終再確認を実装する。観測型の直接生成は許可証ではない。現時点でCLI/永続状態/実機接続・プロファイル変更なし。

## A固定環境試験結果（2026-11-29）

sakia・tsuduri（Ubuntu 26.04、Python 3.15.2、uv 0.13.10）、commit f50d8a4。`mise run check`: lock 21 packages、Ruff lint合格、24 files already formatted、pytest 144/144合格（1.14秒、うちchain_identity 35件）。実装・期待値の変更なし。固定ベクトル2件はPython hashlibを使わず、65/72バイト列を16進で構成してcoreutils `sha256sum` で計算し一致を確認した。実機接続なし。

## B. 世代登録・切替（2026-11-29）

`chain_registry.py`。世代・有効化の両履歴をappend-onlyの不変値とし、ネットワーク別の最後の有効化を現世代とする。更新・削除の操作は持たない。登録は有効化しない。登録/有効化は、操作種別・Chain ID・切替前の有効Chain ID（未設定はNone）を明示したApprovalとの完全一致を要求する（切替前指定は並行変更・取り違えの検出）。参照名は短いラベルのみ。登録は独立Seed照合済みの観測に限る。世代番号はネットワーク別の表示用連番、過去世代への復帰も新しい有効化記録として追加する。読み込まれた履歴は構築時に重複・孤立・連鎖を検証する。epochAdjustmentは登録時に管理者が確認した値を世代へ固定し、以後の観測値との相違をDで停止する。永続化はP1-05。Approvalは誤操作防止の契約であり、本人認証ではない（OS権限に依存）。

## C. 期間・境界（2026-11-29）

`periods.py`。日時はUTC半開区間・ミリ秒精度（それ未満は丸めず拒否）、Heightは両端含む。時/日/日曜開始週/月/四半期/年の暦プリセットを既定Asia/Tokyoで生成する。夏時間は実経過時間、午前0時が存在しない日は当該ローカル日付の最初の瞬間を境界とする。利用者指定のローカル時刻が存在しない/重複する場合は推測せず拒否する。Symbol Timestamp変換は世代登録時に固定したepochAdjustmentだけを使う。

日時期間は開始直前・開始以上最初・終了未満最後・終了以上最初の4境界について、確定上限以内、RESTとの同一Height Hash、隣接Height/直前Hash/時刻の厳密増加を要求する。空期間は同一の連続した確定前後ブロックに挟まれる場合だけ0件とする。終了以後のブロックなし・未確定・証拠欠損はdeferred、リンク/時刻/Hash/世代の矛盾とチェーン開始以前はblocked。直前なしはHeight1が期間先頭の場合だけ許す。Height期間の時間分母は直前ブロックから終了ブロックまで、genesisからは算出不能。期待件数は範囲の証明であり、内側の完全性はP1-04のチャンク検証による。世代をまたぐ日時範囲の分割は、登録済み世代の開始が独立に確認できた後の工程とし、現状は世代内のみ解決する（開始以前はblocked）。

Phase 0実測の週次境界（両ネットのSymbol Timestamp範囲）をベクトル試験に使用。

## D. 実版・独立Seed・統合ゲート（2026-11-29）

`operator_evidence.py` は管理者確認をGit外のTOML（0600・実行ユーザー所有・通常ファイル・シンボリックリンク不可）から読む。独立Seed、epochAdjustment、版、コンテナdigest、認証モード、配置、既存同期監視・資源基準の確認、限定読取の許可、有効期間（最大90日）、1回の最大Height数を必須とし、未知キー・欠落・falseは拒否する。接続設定との認証/配置の一致、有効期間を接続前に検査する。digestはReportから観測しない（Docker権限を持たない）ため、管理者確認の記録であり自動照合ではない。例は `examples/operator-evidence.toml`（許可として読み込まれない）。

`gate.py` の順序: 健康状態→実版→Seed/Nemesis/独立Seed→epochAdjustment→登録済み有効世代→確定上限と両取得元・確定round→保存済みアンカー。実版はREST node/info（4バイト版）、node/server、MongoDB buildInfoの固定読取で観測し、管理者確認の版と完全一致を要求する。健康異常・接続失敗・証拠未到達・確定後退はdeferred、版/識別/Hash/構造の不一致と識別証拠の欠損はblocked。旧確定Hash不一致の自動修復・巻戻しはない。`recheck` は保存直前に固定した確定アンカーとSeedを両取得元で再確認する。アンカー読取間に先端が進むことは正常とし、固定上限は進めない。

読取層に失敗分類（unavailable/missing/limit/invalid）を追加。HTTPは408/425/429/5xxの一部のみ一時障害、404はmissing、その他はinvalid。MongoDBは接続障害・時間超過・カーソル失効等のみ一時障害とし、認証/権限/コマンド異常は再試行対象にしない。HTTP応答コードの分類はC-1から変更した（従来は非3xxを一律unavailable）。プロファイルのnode/server・node/health・server_version契約を実装済みに更新しprofile_versionを2とした。runtime_enabledは全てfalseのまま。

合成チェーン `tests/sim_chain.py` は生BSON/JSONを固定読取・正規化・ゲートへ通す。実機・実ソケット・実MongoDBの検証ではない。buildInfo読取は、その後の隔離MongoDB再試験（2026-11-29、[P1-06](p1-06-vertical-and-live.md) 3-4）で確認済み。

## P1-03受入判定

旧確定Hash、未知版、チェーン/Seed/epoch不一致、未確定、genesis、リセット、型境界、期間・空期間・夏時間の合成試験に合格。**P1-03工程内受入合格**。実機での独立Seed・digest・認証/配置・同期監視・資源基準の確認と、世代をまたぐ期間分割は未検証/保留。件数等はP1-06の総合結果に記録する。
