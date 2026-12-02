# 実行・運用詳細設計

- 状態: 確定・凍結（2026-12-02）
- 正本: [基本設計](../basic-design/basic-design.md)
- 依存: [取得](01-acquisition.md)、[統計](02-statistics.md)、[保存](03-storage.md)、[参照](04-reference.md)

| STEP | 項目 | 状態 |
| --- | --- | --- |
| 5-1 | 実行構成・定期実行 | 確定 |
| 5-2 | 収集処理順序・実行予算 | 確定 |
| 5-3 | 設定ファイル・ディレクトリ構成 | 確定 |
| 5-4 | 管理CLI・管理操作 | 確定 |
| 5-5 | 障害復旧・ログ・運用監視 | 確定 |
| 5-6 | 導入・更新・運用契約の確定 | 確定 |

## 1. STEP 5-1 実行構成・定期実行

### 1.1 構成

同一ホスト・OSユーザー上の独立Python環境。systemd --userのsymbol-network-report.timer / .serviceを使用する。Type=oneshot、RemainAfterExit=no、Restart=no。シノノメエンジンとのRequires/PartOf等を設けない。ログアウト後も動作するようlingerを導入時に確認する。管理CLIのcollectを固定ExecStartで呼ぶ。起動時に排他を取得し、競合時は待機して重複収集せず終了、次回予定へ委ねる。参照は独立して実行可能。サービス停止は収集停止でありDB削除ではない。

### 1.2 周期

初期のチェーン収集はmainnet/testnetとも毎時23/53分UTC、Nodewatchも同じ30分周期だが独立設定。標準30分統計窓、15分基礎窓は実行周期変更で変えない。単一timerは毎分UTCに起動する軽量ディスパッチ方式とし、予定到来がない場合は外部通信・DB書込みを行わず終了する。初期予定は23/53分のみであり毎分収集ではない。周期は整数分（初期30、最小15）、位相は0以上周期未満の整数分、UTC epoch分を基準とする。各networkのchain/nodewatch別に有効・周期・位相を設定。変更は管理操作として適用し、旧予定を遡及生成しない。設定版・適用時刻を保存する。初期位相23。周期変更時の鮮度閾値は基本設計の倍率（暫定/Nodewatch1.5、確定2.5）に従い、確定窓は30分固定であることを明示する。

timerはOnCalendar=*-*-* *:*:00 UTC、AccuracySec=1s、RandomizedDelaySec=0、Persistent=trueを初期とする。時刻精度は起動保証ではない。oneshot稼働中のtimer発火で別プロセスを増やさない。起動時刻を固定し、各有効系列の直近予定slotと保存済み処理状況を比較する。未処理の直近slotだけを対象とし、過去の全slotを連続実行しない。直近slotが既に試行済みなら次回予定まで待つ。失敗試行もslot試行済みとし、次回定期実行で再取得する。初回・長期停止後のチェーン履歴補完は通常の差分取得予算内で行う。時点観測を過去slotの時刻で捏造しない。

### 1.3 予定slotと欠測

予定slotはnetwork・観測種別・スケジュール版・予定UTC時刻で識別する。collection_runsのscheduled_slot_msは共通予定がある場合の補助情報とし、複数系列の個別slotはrun_schedule_slots（run_id,network_identifier,kind,schedule_version,slot_ms,attempt_state）に保存する。schedule_versionsは有効期間、周期、位相、有効状態を保持する。予定slotの欠測は有効期間と実際の試行から判定し、毎分ディスパッチの空起動を履歴化しない。無効期間・設定適用前は欠測に数えない。保守停止中は停止理由付き欠測として区別する。遅延実行は予定時刻と実観測時刻を別々に保持する。slot内に観測が完了しなかった場合は遅延を明示し、欠測を隠さない。手動collectは予定slotを消費せず実観測を追加する。M05停滞系列は予定欠測・失敗・世代不明で分断し、手動観測だけで欠測を埋めない。時刻逆行時は既試行slotを再実行せず、時刻異常を記録する。

### 1.4 排他・期限・日次処理

全writerは共通OSロック。定期収集は開始5分で新規取得を開始しない、10分で強制終了の基本設計を維持。内部の単調時計期限とsystemd TimeoutStartSec=10minを併用し、終了シグナル時は新規処理を止め安全に終了する。強制終了後はSQLiteの原子性と次回復旧処理に従う。具体的な時間配分は5-2。日次バックアップは独立のsymbol-network-report-backup.timer / .service、初期JST 03:10、Persistent=true、同一writer排他。競合時は収集を中断せず見送り、次回ディスパッチで当日未成功を確認し、独立backup serviceへ起動要求を渡して再試行する（毎分連続再試行は禁止、初期30分以上間隔）。バックアップは収集10分期限と別の有限予算を5-2で定める。日次ログ整理・任意静的出力も通常収集の成功を巻き戻さない。保守中は全writerと参照の新規起動を保守ゲートで制御する。

毎分の軽量ディスパッチ、最小15分周期、日次バックアップ時刻は通常の詳細設計判断。毎分起動のオーバーヘッドは未測定。予定管理に必要な保存契約を本節で補足する。基本設計変更、実装、実機検証、試験は行わない。次は5-2。

## 2. STEP 5-2 収集処理順序・実行予算（確定）

### 2.1 実行順序と独立性

保守共有ゲート、writer排他、設定/DB版/容量確認、未完了run復旧、予定系列選択、run登録の順。設定・条件版を固定する。予定なしのディスパッチは書込みなし。各対象networkについて取得設計に従い世代・H/F/P・確定anchorを確認し、チェーン状態観測と独立Nodewatch観測を先行する。Nodewatchのみ予定到来ならチェーン取得を強制しない。世代/確定不一致時はオンチェーン停止を永続化し、時点観測は未確認世代として継続する。取得元障害は独立系列に波及させない。DB破損・書込停止・全体期限は共通停止条件。

オンチェーンは暫定の最新側、確定の新規側、再計算待ち、欠損修復、初期履歴補完の順。暫定は変更/未取得/不完全範囲のみ詳細再取得、確定は独立再取得。チャンクごとに取得設計の照合と保存設計の原子採用を行い、未再計算依存は同一transactionでpendingにする。既存pendingは新規確定処理と交互に有限単位で処理し、過去補完より優先する。確定新規backlogが残るnetworkは欠損修復と初期履歴補完の双方を見送る。欠損修復は連続cursorを阻害する古い欠損優先、初期履歴は新しい側から遡る。欠損を越えた保存は許すがcursorを飛ばさない。最後に固定境界の再確認、run結果、未処理範囲、予定試行状態を保存する。任意exportは残予算内のみ、失敗で収集を巻き戻さない。

### 2.2 初期予算

基本設計7.1および取得設計の上限を維持する。ブロック上限はnetworkごと・runごとの対象高さ数（再試行で枠を増やさない）。照合対象も枠に数え、実際の再取得数は別記録。分割後の重複高さを新規進捗に数えない。手動collectも同じ上限。

| 項目 | 初期値 |
| --- | --- |
| 暫定照合・更新 | 最新側2000高さ |
| 新規確定 | 古い側4000高さ |
| 欠損修復＋過去補完 | 合計2000高さ |
| チャンク | 500高さ、縮小時最小50 |
| チャンク間隔・外部取得並列 | 100ms以上・1 |
| MongoDB maxTimeMS | 10秒 |
| HTTP connect/read | 5秒/15秒、応答全体30秒 |
| 試行 | 初回含め最大3回 |
| 新規取得開始停止 | run開始から300秒 |
| 全体強制終了 | run開始から600秒 |

取引/statement/HTTPの件数・バイト上限は取得設計に従う。タイムアウト・件数超過時は取得設計に従いチャンクを半減し、縮小後も検索時間切れが続く場合は当該networkのオンチェーン取得をその回は打ち切り、未処理範囲を繰り越す。件数超過で最小幅でも処理不能なら当該範囲を繰り越す。再試行は元の論理チャンクの最大3試行を超えず、分割で無制限再試行しない。待機初期1秒、次2秒、HTTP Retry-Afterは残予算内かつ取得設計上限内のみ。認証・設定・確定不一致等の非一時障害は同一runで反復しない。

### 2.3 公平配分と期限

単調時計で全体予算を計測する。予定到来したnetwork/系列のみ対象。network順は前回の開始順と交互にし、初回mainnet先行。時点観測を各対象networkで先行し、残りの新規取得時間を対象network間で均等に目安配分する。各networkに少なくとも一つの暫定/確定チャンク開始機会を与えるよう、チャンク境界で交代し、不要枠は他方へ譲る。暫定だけで確定が飢餓にならないよう最初の暫定チャンク後に確定チャンクを優先する。これは優先順の例外として公平性を確保するものであり、各上限は達成保証ではない。単一networkなら全残予算を利用可。通信/再試行も配分時間に含め、未使用時間のみ再配分する。長い単一処理を無理に中断して不整合な結果を採用しない。

300秒以降は新規外部取得・再試行を開始しない。既取得チャンクの検証・採用、pending処理、終了記録に残時間を使用する。内部終了目標540秒、残60秒は安全終了用。終了目標以降は新規集計単位/exportを開始しない。DB transaction内に外部I/Oを入れない。予算不足ならrollbackまたはpendingを維持し、未処理を次回へ。SIGTERMで新規作業停止、SQLite rollback/close、可能ならrun終了記録。600秒の強制終了後は次回writerで中断runを回復する。systemd期限と内部期限の差を性能保証としない。

### 2.4 負荷判定

過去補完開始前およびチャンク境界でLinux /proc/meminfo MemAvailable、/proc/statの差分iowait、対象FSの空き容量、検証済み最新ブロック時刻を確認する。iowaitは1秒間隔の3差分が連続10%以上を初期判定とする（全CPU合計の近似指標）。計測不能は理由付きで過去補完を見送る。MemAvailable 4GiB未満、継続iowait 10%以上、最新ブロック10分以上古い、DB所在FS空き10%未満で過去補完を見送る。欠損修復も低優先枠として同じ負荷条件を適用する。空き5%未満では全DB書込み停止、参照継続。書込み不能で状態保存できない場合は安全なstderr/journalに記録し、DBの最終成功時刻を更新しない。ノード側の負荷が直接計測できない場合は保証しない。取得元設定や索引を変更して負荷を解消しない。

### 2.5 日次処理・管理処理

バックアップは独立writer排他、初期内部期限25分、systemd TimeoutStartSec=30min。SQLite backup APIの小分割と期限確認、検証完了前に公開しない。収集予定との競合時は新規収集を重ねず、次回slotへ委ね、欠測を明示する。バックアップ失敗は旧成功世代を維持し30分以上間隔で再試行する。バックアップ先の容量不足時は既存成功世代を先に削除しない。ログ整理は日次の有限処理、静的出力は参照設計の10秒/要求等に従い残予算内のみ実施。管理refetch/reaggregate等の期限・範囲は5-4で規定する。通常収集と同じ検証・採用経路を使う。

公平配分、終了目標540秒、負荷サンプリング、バックアップ期限は通常の詳細設計判断。実測による性能保証はなく、特に大容量DBのバックアップが期限を超える場合は管理設定で調整する。基本設計変更、実装、実機検証、試験は行わない。次は5-3。

## 3. STEP 5-3 設定ファイル・ディレクトリ構成（確定）

### 3.1 配置

Linuxユーザー単位の固定配置を初期標準とする。HOMEはOSユーザー情報から解決し、参照要求や任意環境変数で変更しない。

| 用途 | 初期配置 |
| --- | --- |
| コード | ~/symbol-network-report/ |
| Python環境 | ~/symbol-network-report/.venv/ |
| 運用設定 | ~/.config/symbol-network-report/config.toml |
| 認証情報 | ~/.config/symbol-network-report/secrets.toml |
| 正本DB | ~/.local/share/symbol-network-report/report.sqlite3 |
| バックアップ | ~/.local/share/symbol-network-report/backups/ |
| 静的出力 | ~/.local/share/symbol-network-report/exports/ |
| 管理・復元状態 | ~/.local/state/symbol-network-report/ |
| 排他ファイル | ~/.local/state/symbol-network-report/locks/ |
| systemd user unit | ~/.config/systemd/user/ |

設定・状態・データのディレクトリ0700、ファイル0600、umask077。ロックは安定inodeを使用し稼働中に削除しない。DB/WAL/SHMはローカルFS同一ディレクトリ。バックアップ先は管理設定で別媒体へ変更可能。静的出力先も管理設定で変更可能だが参照要求では指定不可。ログはjournalを基本とし90日保持のReport固有ログの扱いは5-5で定める。コードの配置変更は導入時の固定unit/launcher設定で行う。参照CLIは固定DB位置と非秘密の参照上限のみ読み、secrets.tomlを読まない。旧archiveは実行対象外。

### 3.2 設定契約

TOML、UTF-8、config_version=1、tomllibで解析。未知キー・型不一致・範囲外・重複・非有限値を拒否し、暗黙の型変換や環境変数展開をしない。設定例はリポジトリのconfig/config.example.tomlとsecrets.example.tomlに置く（実ファイル作成は実装工程）。実資格情報はGit管理外。初期設定項目は以下。各既定値は取得・保存・参照・運用詳細設計の確定値を正本とする。

| セクション | 主な項目 |
| --- | --- |
| networks.mainnet / networks.testnet | chain_enabled, nodewatch_enabled, chain_period_minutes, chain_phase_minutes, nodewatch_period_minutes, nodewatch_phase_minutes, rest_origin, mongo_host, mongo_port, mongo_database, mongo_auth_mode |
| collection | provisional_height_limit, finalized_height_limit, repair_height_limit, chunk_size, min_chunk_size, chunk_interval_ms, acquisition_deadline_seconds, finish_target_seconds, hard_deadline_seconds |
| transport | mongo_max_time_ms, http_connect_timeout_seconds, http_read_timeout_seconds, http_total_timeout_seconds, max_attempts |
| load | min_available_memory_mib, max_iowait_percent, max_source_block_age_seconds, history_min_free_percent, write_min_free_percent |
| history | initial_history_days, transaction_guarantee_days, superseded_provisional_days |
| backup | enabled, directory, daily_time_jst, retain_successful, retry_interval_minutes, deadline_seconds |
| reference | max_request_bytes, max_response_bytes, max_metrics, default_page_size, max_page_size, max_period_days, max_detail_days, max_windows, max_input_elements, max_change_scan, deadline_seconds, max_readers |
| export | enabled, directory, profiles |
| logging | level, retention_days |
| maintenance | purge_enabled |

初期は両networkの収集を無効とし、接続設定と世代登録を確認した管理者が有効化する。NodewatchのURLは取得設計の固定値であり任意URL設定を設けない。REST originは管理者指定のHTTP(S) originのみ、資格情報・query・fragment・任意path不可。MongoDBは固定host/port/database（初期catapult）とauth_mode=none/password。認証なしは同一ホスト限定、認証ありは読み取り専用ユーザー。secrets.tomlはnetwork別username/password/auth_sourceのみ、認証なしの場合不要。TLS等の接続保護は取得契約に従い検証を無効化しない。認証情報をURI/argv/ログ/公開結果に展開しない。設定例に実接続先や実秘密を入れない。秘密ファイルの所有者・権限を検査し不適合なら当該接続を拒否する。

### 3.3 既定値・制約

周期30分、位相23、最小15分、設定再確認24h。取得2000/4000/2000、チャンク500/50、間隔100ms、期限300/540/600秒、並列1。通信10s Mongo、HTTP5/15/30s、3試行。負荷4096MiB/10%/600秒/10%/5%。初期履歴120 JST暦日＋当日、取引保証120暦日＋当日、旧暫定120日、ログ90日。バックアップ有効、03:10 JST、7成功世代、再試行30分、内部1500秒。静的出力・purge無効。参照上限は04-reference.md 5.2。認証なし・接続先未指定を自動的な接続許可としない。

調整可能な予算は正整数かつ関連制約（min_chunk<=chunk、取得期限<終了目標<強制期限、書込停止閾値<=過去補完閾値、既定ページ<=最大ページ、位相<周期）を検証する。基本設計7.1の運用予算は設定変更可能な初期値であり、管理者が有限の値へ変更できる。取得・参照の固定契約上限と区別し、並列1および検証条件は維持する。systemd期限と内部期限は整合させる。保持保証の短縮、並列取得増加、確定判定緩和、任意SQL、ソース書込、固定H-5変更は通常設定にしない。履歴保証を延長しても既に削除した明細の復元を保証しない。管理設定の変更だけで自動削除しない。

### 3.4 設定と管理状態

TOMLは接続・予定・上限の希望設定。DBは登録世代、停止理由、監視条件/版、適用済みスケジュール版、管理者による有効/無効状態、設定適用履歴の正本。初回の管理初期化で有効状態を無効として登録し、実効収集はTOMLの許可とDB管理状態の双方が有効な場合のみ。TOMLの変更で管理停止や世代不一致停止を解除しない。監視アドレス・高額送金閾値は管理CLIで版付き登録し、TOMLに二重管理しない。設定変更は管理者が一時ファイルから原子的に置換し、次回writer起動で全体検証後に適用する。run中は固定設定。非秘密設定の正準digestと適用時刻、変更理由、影響系列を保存し、資格情報そのものやそのdigestを履歴に残さない。接続変更時は世代/anchor再確認、観測系列の切替、必要な設定再取得を行う。周期変更時はschedule_versionsを更新。構造不正の設定は収集開始を拒否し、旧設定への暗黙fallbackをしない。個別接続不備は独立系列に局所化する。参照は収集設定不備に依存せず固定DBと検証済み参照設定（不正なら安全な既定上限以下）で継続する。復元後はDB管理状態と現在のTOMLの差を確認して明示再開する。

通常の詳細設計判断としてTOML、ユーザー単位固定配置、秘密分離、初期収集無効、DB管理状態との二重許可を採用。実設定・schema・unitの作成は実装工程。基本設計変更、実装、実機検証、試験は行わない。次は5-4。

## 4. STEP 5-4 管理CLI・管理操作（確定）

### 4.1 操作体系

symbol-network-report-admin は参照CLIと別入口。固定操作と型付き引数のみ、任意SQL/シェル/取得URLを受け付けない。通常結果はJSON、診断はstderr、終了コードは参照設計5.1に準拠。管理操作固有の結果にはoperation、outcome、action_id、対象、変更前後、未処理範囲、理由を含める。秘密情報を出力しない。--help/--versionは例外。操作一覧:

| 操作 | 対象・意味 |
| --- | --- |
| init | 固定配置の新規DB初期化。既存DBを上書きしない |
| status | 参照statusに管理停止、設定適用、予定、保守、バックアップ状態を追加 |
| enable / disable | networkとchain/nodewatchを明示しDB管理許可を変更 |
| collect | network/系列指定または全有効系列。手動は予定slotを消費しない。timer専用scheduledモードは5-1 |
| refetch | network/generation/高さ半開区間/data_kindを明示し取得経路で再取得 |
| reaggregate | network/generation/期間/指標または条件版を明示し保存入力のみ再計算 |
| resolve | 停止理由と根拠を確認し、再照合または承認済み訂正を実施 |
| register-generation | networkと期待nemesis hash/seedを指定し実取得根拠と照合して登録 |
| conditions list/add/update/disable | 監視アドレス・高額送金閾値の版管理 |
| refresh-settings | 指定networkの設定再取得を要求 |
| backup | 一貫した手動バックアップ |
| verify | 現行DBまたは登録済みbackup_idの検証 |
| restore | 登録済みbackup_idから復元 |
| purge | 保持保証外の削除計画・実行 |
| export | 登録済みprofile_idの静的出力 |
| migrate | 明示的な対応済みschema移行 |

init/migrate/restoreは保守排他ゲート、その他writerは共有保守ゲートと共通writer排他、status/読み取りverifyは共有ゲートと必要な参照枠を取得する。競合時は有限待機または明示busy、収集を強制停止しない。管理CLIからsystemdやsudoを任意実行しない。timer停止・再開は管理者が行う。初期化・復元・移行の詳細は保存設計および5-6。

### 4.2 安全な変更

refetch/reaggregate/resolve/restore/purgeは実行前に対象と影響を提示する。非破壊的なrefetch/reaggregate/resolveは事前提示と理由指定を必要とするが、重大操作のplan digestによる二段階承認までは要求しない。通常変更には理由を必須とし、管理履歴にaction_id(UUID)、操作、対象、正規化された非秘密引数、変更前後の版/状態、開始終了時刻、結果、理由を保存する。変更なしは冪等な成功とし新しい意味版を作らない。実行中の設定は固定。enableはTOML許可、必要接続、登録世代、停止状態を確認し、世代不一致を解除しない。disableは以後の実行を止め、既存結果を保持する。Nodewatch単独有効化にオンチェーン世代登録を必須としない。

破壊的・重大操作（restore、purge、migrate、現行世代切替、確定データ訂正）は計画と適用を分離。既定はplan、applyにはplan digestと明示承認、理由を要求する。計画には対象、影響範囲/件数（不明明示）、依存統計/事実、保持保証、必要backup_id、DB incarnationと関連head/設定版を含める。適用時に再検証し変化があれば再計画。計画は書込みなし、署名や認証の代替ではない。必要な検証済みバックアップを確保してから適用し、バックアップ自体で変化しない関連データの版を照合する。復元・移行の途中状態は外部保守記録にも残す。自動承認やforceによる検証省略は設けない。

### 4.3 修復・再計算

refetchは固定取得元、同じ世代/確定境界、通常の検証・上限・採用経路を使用する。初期は1回最大2000対象高さ、300/540/600秒期限、範囲超過は分割要求。過去世代は対応する取得元の同一性が確認できる場合のみ。既存確定hashとの矛盾は停止し、通常refetchで上書きしない。欠損補完、保持外明細の再取得、暫定更新を区別。reaggregateは外部通信なし、保存入力・定義版・条件版を固定し、初期最大31日/100万入力要素/600秒、処理済み単位を原子採用し残りをpendingまたは未処理として返す。旧定義の実装や必要入力がなければ明示利用不能。途中値を完全値にしない。自動再取得への切替なし。refresh-settingsは次回対象runに再取得要求を永続化し、成功まで保持する。設定再取得だけで世代停止を解除しない。

resolveの通常経路は登録世代・保存確定anchorの再一致確認による停止解除。矛盾が継続する場合は解除拒否。確定データの管理訂正は根拠、対象、旧新改訂、依存再計算、事実取消/訂正を計画し、同一世代の正当な訂正である証拠がある場合のみ承認適用する。異なる世代はregister-generationで別登録し、旧世代の履歴を保持する。登録・切替は自動で行わず、現行世代変更後も明示enableまで収集停止。ハッシュ不一致を単に無視する操作は設けない。

### 4.4 条件・保守

conditionsはnetwork/generation/condition_id/versionを明示。add/updateは正規化アドレスchecksum/network、正の原子単位閾値、通貨設定を検証する。意味変更は新版、ラベル変更は表示履歴、disableは将来評価停止。旧版の結果を削除しない。遡及評価は明示期間かつ保持済み明細のみ、通常予算で分割し未評価範囲を残す。監視対象の登録数の初期上限はnetworkごと有効watch100、高額閾値10。上限超過は拒否し既存条件を暗黙削除しない。

backup/verify/restore/purgeは保存設計7に従う。verifyは整合性確認であり自動修復ではない。backup_idは登録済みmanifestの識別子で任意ファイルパスを受けない。purgeは初期無効、保持保証・pending・現行暫定headおよび無期限保持対象を保護し、検証済みbackupと承認必須。削除は有限チャンク、初期1回10000明細行/600秒、途中終了時は実削除範囲を記録し再計画。復元後はincarnation更新、静的出力無効化、世代/anchor・設定/条件差確認、明示再開。exportは参照設計6に従い登録済みプロファイルのみ。管理操作の期限超過は安全な中断と未処理範囲を返し、復元/移行は保守状態を維持する。バックアップ期限は5-2、復元/移行の初期期限30分（安全終了できない場合は保守継続、管理者が再開/退避復旧）。管理CLIの引数schema、実行ファイル、DDLは実装工程。

通常の詳細設計判断として操作分離、計画承認方式、管理操作の有限予算、監視条件数の初期上限を採用。上限は未実測。基本設計変更、実装、実機検証、試験は行わない。次は5-5。

## 5. STEP 5-5 障害復旧・ログ・運用監視（確定）

### 5.1 障害の局所化と復旧

通信失敗、取得欠損、期限超過は取得設計の有限再試行後に次回予定へ繰り越す。独立network/sourceを継続し、最後の成功値・cursorを失敗で上書きしない。欠測観測は再現しない。確定anchor/世代不一致はオンチェーン停止を永続化し、取得設計の再一致確認または4.3の管理解決のみで解除する。世代切替は明示登録・有効化。時点観測は未確認世代として継続可能。設定不正は修正後に再検証し、暗黙fallbackしない。容量5%未満では書込み停止、容量回復とDB正常性確認後、管理者の明示的なresolveによって再開可能。SQLITE_FULL/IOERRは当該runの書込みを停止し、次回は容量・接続・整合状態を確認する。CORRUPT/NOTADBまたは整合性検査失敗は管理停止とし自動初期化・自動復元を禁止する。正常な読取りが保証できない場合は参照もfailed。DBに停止記録を書けない場合は外部stateの安全な障害マーカーとjournalを使用し、マーカーも書けない場合はstderrと非零終了。マーカーは管理状態を勝手に解除しない。

### 5.2 中断処理

writer排他取得後にSQLiteの通常WAL回復を利用し、前回未完了runをinterruptedとして確定する。COMMIT結果不明は再接続して採用済みキー・改訂・cursorを照合する。未採用単位のみ再処理し、pendingを維持する。WAL/SHMを手動削除しない。復元・移行の外部保守記録が未完了なら通常収集・参照を拒否し、保存設計の退避復旧または完了手順へ進む。起動時の軽量確認はschema版、application_id、必要表、head/cursorの対象範囲整合を対象とし、毎回全DB integrity_checkを実施しない。完全検査はバックアップ検証・管理verify・障害時に限定する。

### 5.3 ログ

systemd journalを起動失敗・標準診断の入口とする。Report固有の90日保持をjournal全体の設定変更に依存させないため、~/.local/state/symbol-network-report/logs/ にUTC日別JSON Linesの運用ログを置く。0700/0600、umask077。run/action UUID、UTC時刻、level、code、operation、network、generation（既知時）、source、対象範囲、件数、経過ms、結果、再試行/繰越理由を記録。INFOは実行開始終了・系列結果・チャンク要約、WARNINGは欠損/遅延/予算/負荷、ERRORは停止/障害。初期INFO、DEBUGでも秘密・原文・接続設定・取引メッセージ・例外traceを記録しない。外部文字列をそのままログに反射しない。毎分の予定なし起動は通常ログを出さない。参照CLIは安全なstderr診断のみ、通常成功ごとの永続ログを必須としない。ログ書込み失敗はjournalへ通知し、DB採用結果を巻き戻さない。日次整理でUTC日付が90日保持範囲外の閉じたファイルのみ削除、現行ファイル・DB・管理履歴には触れない。初期ログ容量上限256MiB、上限時は新規詳細ログを抑制しjournalに理由を通知、保持期間内ログを自動削除しない。journal自体の保持はホスト管理に従う。収集run、採用根拠、条件履歴、管理履歴、観測事実は運用ログと別で既定の無期限保持。

### 5.4 運用状態

statusはnetwork/source別の有効状態、停止理由、最新試行・成功、予定slot/欠測、H/F/P、確定cursor、未取得範囲、pending、設定版、観測鮮度、最終バックアップ成功と結果を既存参照契約に従い返す。管理statusは保守マーカー、設定不備、容量、ログ抑制、バックアップ期限超過等を追加する。保存状態と現在計測を区別し、参照statusは外部通信しない。状態は正常/遅延/停止/不明の運用要約を補助表示できるが、個別品質軸を置換しない。暫定/Nodewatch45分、確定75分（周期変更時は5-1）、バックアップは当日予定後未成功を明示し、最終成功から24時間超を注意、48時間超を重大注意の初期目安とする。未取得・無効・保守を正常と表示しない。外部通知、メール、SNS、自動障害修復サービス、専用監視daemonは初期対象外。systemctl --user status、list-timers、journalctl --user-unit と管理statusで確認する。シノノメエンジンは参照statusを必要に応じ利用できるが、Reportの復旧責務を負わない。

### 5.5 終了状態

定期collectは全対象成功または正常な予定なしで0、利用可能な部分がある場合はpartial_resultと0、全対象失敗は4または5等の管理CLI契約に従う。部分障害をsystemdの成功表示だけで判断せずstatusとログで確認する。予定なしはDB書込みなし。異常終了を無限Restartで反復しない。管理者による停止・復元・再開は5-4および保存設計に従う。

通常の詳細設計判断として日別JSONL、256MiBの詳細ログ抑制、バックアップ注意閾値を採用。容量上限は未実測でjournal保持を保証しない。基本設計変更、実装、実機検証、試験は行わない。次は5-6。

## 6. STEP 5-6 導入・更新・運用契約の確定

### 6.1 実行環境と導入

Linux（Ubuntuを標準）、一般ユーザー、Python独立venv、uvと依存lock、SQLite 3.37以上、systemd user managerとlingerを前提とする。Python/依存の具体版は実装工程で確定し、旧archiveの環境を無条件に継承しない。Report自体にDocker、AI、MCP、HTTP常駐サービスを要求しない。導入時の管理者権限はOS依存準備・linger設定等に限定し、通常実行は非root。実装工程で再実行可能な導入・更新補助スクリプトとunit雛形を用意する。自動sudo、外部ノード設定変更、秘密の自動生成・公開は行わない。

導入順はコード取得（明示commit/tag）、lockに基づくvenv準備、固定ディレクトリ/権限/安定ロック作成、設定例から管理者が設定、init（既存DB上書き禁止）、必要な世代登録、TOML許可と管理enable、unit配置・daemon-reload、linger確認、timer enable/start、status確認。Nodewatch単独運用は世代登録不要。初期履歴は通常予算で段階的に補完し、全履歴完了を稼働条件としない。接続・世代確認は導入時の通常運用処理であり、詳細設計段階の実機試験ではない。

### 6.2 更新

自動git pull・自動依存更新・自動schema移行は設けない。管理者が対象版を明示し、変更点とCLI/DB/設定互換性を確認する。新コードとlock済みvenvは稼働中の環境を上書きせず別作業領域に準備する。収集・backup timerを停止し、実行中writerの安全終了を待つ。保守ゲートを取得し参照を停止、現行版・設定版・DB schema・世代・anchorを記録、検証済み更新前バックアップを作成する。保守ゲート内のバックアップは同一管理処理がロックを所有し、子処理の再取得によるデッドロックを避ける。設定/秘密は所有者限定で別途保全し、DBバックアップに秘密を混入しない。schema変更は4.2の計画・承認を経て明示migrate。対応外schemaを起動時に自動修復しない。コード・venv・unitの切替は保守中に行い、途中状態を外部保守記録に残す。固定launcher/ExecStartは選択された版の実行環境を指す。DBとコードの対応、設定検証、管理verify、世代/anchor照合を確認し、保守解除後に管理者がtimerを明示再開する。失敗時は停止状態を維持する。互換schemaなら旧コード/venvへ戻せるが、非互換移行後は旧コードだけを戻さず検証済み更新前DBから復元する。復元時のincarnation更新、旧cursor無効化、静的出力無効化、失われた観測の明示は保存・参照設計に従う。

### 6.3 停止・再開・撤去

一時停止はtimer停止と実行中serviceの安全終了確認。永続停止はtimer disable、必要なら管理disable。停止中も正常DBの参照は可能（復元/移行等の排他保守を除く）。再開前に保守状態、設定、容量、世代/anchor、DB状態を確認し、管理停止を暗黙解除しない。欠測slotを過去時刻の観測として補わない。撤去はunit停止/無効化・unit撤去・daemon-reload・コード/venv撤去とデータ保全を分離する。DB、設定、秘密、バックアップ、管理履歴は既定で残す。データ完全削除は管理者の別途明示操作とし、自動アンインストールで削除しない。lingerは他サービスと共有し得るためReport撤去時に自動解除しない。

### 6.4 運用契約と引継ぎ

取得元への読み取り限定、有限バッチ、独立network/系列、固定境界と品質、原子採用、明示管理、版付き参照を運用契約とする。導入/更新/復旧の確認項目は実装後の受入・運用手順へ引き継ぐが、現段階で旧Phase試験を再開しない。初期上限は性能保証ではない。実装工程でunit、設定例、依存lock、管理CLI、導入/更新手順を整備する。シノノメエンジン側のツール登録・直接調査・人格別記憶・記事生成は別工程。STEP 6では要件・基本設計・全詳細設計間の型、境界、依存、状態、保持、管理、参照契約を横断照合し、矛盾・不足を修正した上で凍結判断を行う。

STEP 5完了。通常の詳細設計判断としてuv、明示版更新、別領域での更新準備、保守中の切替、データを残す撤去を採用。具体依存版・実スクリプトは未確定/未実装。基本設計変更、実装、実機検証、試験は行わない。

## 7. STEP 6-3 運用契約の補足

バックアップ再試行はcollect内で実行しない。毎分dispatcherは当日予定到来・未成功・前回起動要求からretry_interval以上・保守外を確認し、固定symbol-network-report-backup.serviceへ非同期起動要求のみ渡す。writerロックを保持したままbackup終了を待たない。backup serviceは独自のwriter取得・期限を持ち、競合時は見送り、再試行間隔は起動要求/試行を所有者限定stateで記録して再起動後も維持する。予定なし起動は収集DBへ書き込まない。固定unit以外の任意systemd実行は不可。通常収集の期限とbackup期限を混ぜない。
収集・backupの期限変更は内部期限と対応unitのTimeoutStartSec/終了猶予を一体で変更し、管理者が停止中に適用・daemon-reloadする。内部期限より短いunit設定では起動を拒否する。バックアップ内部1500秒・unit1800秒は初期値で変更可能。強制終了期限には終了猶予を含め、SIGTERM後に無期限待機しない。
系列別管理許可は保存設計10に従う。TOML許可と管理許可、停止理由を独立評価する。容量不足の停止マーカーは次回起動だけで解除せずresolveで容量とDB状態を確認する。管理statusは排他保守中でもDBを開かず外部保守記録の安全な要約を返せる。通常参照statusは保守中にDBを開かない。

## 8. STEP 6-4 実装範囲の限定

管理計画は正準化された対象・関連版・影響のdigestを再計算して照合する方式とし、専用計画DB、承認ワークフローサービス、永続ジョブキューを要求しない。有限実行と既存pending/管理履歴で継続する。導入更新補助は固定配置・権限・unit・依存準備の再現性を目的とし、汎用デプロイ基盤を作らない。日別JSONLは標準ライブラリで実現し、外部ログ基盤を追加しない。初期上限・索引・依存版の妥当性は実装時に必要な範囲で確認し、旧Phase試験の再開を前提としない。
