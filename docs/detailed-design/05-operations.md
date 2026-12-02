# 実行・運用詳細設計

- 状態: 策定中（2026-12-02）
- 正本: [基本設計](../basic-design/basic-design.md)
- 依存: [取得](01-acquisition.md)、[統計](02-statistics.md)、[保存](03-storage.md)、[参照](04-reference.md)

| STEP | 項目 | 状態 |
| --- | --- | --- |
| 5-1 | 実行構成・定期実行 | 確定 |
| 5-2 | 収集処理順序・実行予算 | 確定 |
| 5-3 | 設定ファイル・ディレクトリ構成 | 確定 |
| 5-4 | 管理CLI・管理操作 | 未着手 |
| 5-5 | 障害復旧・ログ・運用監視 | 未着手 |
| 5-6 | 導入・更新・運用契約の確定 | 未着手 |

## 1. STEP 5-1 実行構成・定期実行

### 1.1 構成

同一ホスト・OSユーザー上の独立Python環境。systemd --userのsymbol-network-report.timer / .serviceを使用する。Type=oneshot、RemainAfterExit=no、Restart=no。シノノメエンジンとのRequires/PartOf等を設けない。ログアウト後も動作するようlingerを導入時に確認する。管理CLIのcollectを固定ExecStartで呼ぶ。起動時に排他を取得し、競合時は待機して重複収集せず終了、次回予定へ委ねる。参照は独立して実行可能。サービス停止は収集停止でありDB削除ではない。

### 1.2 周期

初期のチェーン収集はmainnet/testnetとも毎時23/53分UTC、Nodewatchも同じ30分周期だが独立設定。標準30分統計窓、15分基礎窓は実行周期変更で変えない。単一timerは毎分UTCに起動する軽量ディスパッチ方式とし、予定到来がない場合は外部通信・DB書込みを行わず終了する。初期予定は23/53分のみであり毎分収集ではない。周期は整数分（初期30、最小15）、位相は0以上周期未満の整数分、UTC epoch分を基準とする。各networkのchain/nodewatch別に有効・周期・位相を設定。変更は管理操作として適用し、旧予定を遡及生成しない。設定版・適用時刻を保存する。初期位相23。周期変更時の鮮度閾値は基本設計の倍率（暫定/Nodewatch1.5、確定2.5）に従い、確定窓は30分固定であることを明示する。

timerはOnCalendar=*-*-* *:*:00 UTC、AccuracySec=1s、RandomizedDelaySec=0、Persistent=trueを初期とする。時刻精度は起動保証ではない。oneshot稼働中のtimer発火で別プロセスを増やさない。起動時刻を固定し、各有効系列の直近予定slotと保存済み処理状況を比較する。未処理の直近slotだけを対象とし、過去の全slotを連続実行しない。直近slotが既に試行済みなら次回予定まで待つ。失敗試行もslot試行済みとし、次回定期実行で再取得する。初回・長期停止後のチェーン履歴補完は通常の差分取得予算内で行う。時点観測を過去slotの時刻で捏造しない。

### 1.3 予定slotと欠測

予定slotはnetwork・観測種別・スケジュール版・予定UTC時刻で識別する。collection_runsのscheduled_slot_msは共通予定がある場合の補助情報とし、複数系列の個別slotはrun_schedule_slots（run_id,network_identifier,kind,schedule_version,slot_ms,attempt_state）に保存する。schedule_versionsは有効期間、周期、位相、有効状態を保持する。予定slotの欠測は有効期間と実際の試行から判定し、毎分ディスパッチの空起動を履歴化しない。無効期間・設定適用前は欠測に数えない。保守停止中は停止理由付き欠測として区別する。遅延実行は予定時刻と実観測時刻を別々に保持する。slot内に観測が完了しなかった場合は遅延を明示し、欠測を隠さない。手動collectは予定slotを消費せず実観測を追加する。M05停滞系列は予定欠測・失敗・世代不明で分断し、手動観測だけで欠測を埋めない。時刻逆行時は既試行slotを再実行せず、時刻異常を記録する。

### 1.4 排他・期限・日次処理

全writerは共通OSロック。定期収集は開始5分で新規取得を開始しない、10分で強制終了の基本設計を維持。内部の単調時計期限とsystemd TimeoutStartSec=10minを併用し、終了シグナル時は新規処理を止め安全に終了する。強制終了後はSQLiteの原子性と次回復旧処理に従う。具体的な時間配分は5-2。日次バックアップは独立のsymbol-network-report-backup.timer / .service、初期JST 03:10、Persistent=true、同一writer排他。競合時は収集を中断せず見送り、次回ディスパッチで当日未成功を確認して再試行する（毎分連続再試行は禁止、初期30分以上間隔）。バックアップは収集10分期限と別の有限予算を5-2で定める。日次ログ整理・任意静的出力も通常収集の成功を巻き戻さない。保守中は全writerと参照の新規起動を保守ゲートで制御する。

毎分の軽量ディスパッチ、最小15分周期、日次バックアップ時刻は通常の詳細設計判断。毎分起動のオーバーヘッドは未測定。予定管理に必要な保存契約を本節で補足する。基本設計変更、実装、実機検証、試験は行わない。次は5-2。

## 2. STEP 5-2 収集処理順序・実行予算（確定）

### 2.1 実行順序と独立性

保守共有ゲート、writer排他、設定/DB版/容量確認、未完了run復旧、予定系列選択、run登録の順。設定・条件版を固定する。予定なしのディスパッチは書込みなし。各対象networkについて取得設計に従い世代・H/F/P・確定anchorを確認し、チェーン状態観測と独立Nodewatch観測を先行する。Nodewatchのみ予定到来ならチェーン取得を強制しない。世代/確定不一致時はオンチェーン停止を永続化し、時点観測は未確認世代として継続する。取得元障害は独立系列に波及させない。DB破損・書込停止・全体期限は共通停止条件。

オンチェーンは暫定の最新側、確定の新規側、再計算待ち、欠損修復、初期履歴補完の順。暫定は変更/未取得/不完全範囲のみ詳細再取得、確定は独立再取得。チャンクごとに取得設計の照合と保存設計の原子採用を行い、未再計算依存は同一transactionでpendingにする。既存pendingは新規確定処理と交互に有限単位で処理し、過去補完より優先する。確定新規backlogが残るnetworkは初期履歴補完を見送る。欠損修復は連続cursorを阻害する古い欠損優先、初期履歴は新しい側から遡る。欠損を越えた保存は許すがcursorを飛ばさない。最後に固定境界の再確認、run結果、未処理範囲、予定試行状態を保存する。任意exportは残予算内のみ、失敗で収集を巻き戻さない。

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

取引/statement/HTTPの件数・バイト上限は取得設計に従う。タイムアウト・件数超過時は取得設計に従いチャンクを半減し、最小幅でも処理不能なら当該範囲を繰り越す。再試行は元の論理チャンクの最大3試行を超えず、分割で無制限再試行しない。待機初期1秒、次2秒、HTTP Retry-Afterは残予算内かつ取得設計上限内のみ。認証・設定・確定不一致等の非一時障害は同一runで反復しない。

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

調整可能な予算は正整数かつ関連制約（min_chunk<=chunk、取得期限<終了目標<強制期限、書込停止閾値<=過去補完閾値、既定ページ<=最大ページ、位相<周期）を検証する。初期契約の安全上限を超える値は設計変更なしに許可しない。systemd期限と内部期限は整合させる。保持保証の短縮、並列取得増加、確定判定緩和、任意SQL、ソース書込、固定H-5変更は通常設定にしない。履歴保証を延長しても既に削除した明細の復元を保証しない。管理設定の変更だけで自動削除しない。

### 3.4 設定と管理状態

TOMLは接続・予定・上限の希望設定。DBは登録世代、停止理由、監視条件/版、適用済みスケジュール版、管理者による有効/無効状態、設定適用履歴の正本。初回の管理初期化で有効状態を無効として登録し、実効収集はTOMLの許可とDB管理状態の双方が有効な場合のみ。TOMLの変更で管理停止や世代不一致停止を解除しない。監視アドレス・高額送金閾値は管理CLIで版付き登録し、TOMLに二重管理しない。設定変更は管理者が一時ファイルから原子的に置換し、次回writer起動で全体検証後に適用する。run中は固定設定。非秘密設定の正準digestと適用時刻、変更理由、影響系列を保存し、資格情報そのものやそのdigestを履歴に残さない。接続変更時は世代/anchor再確認、観測系列の切替、必要な設定再取得を行う。周期変更時はschedule_versionsを更新。構造不正の設定は収集開始を拒否し、旧設定への暗黙fallbackをしない。個別接続不備は独立系列に局所化する。参照は収集設定不備に依存せず固定DBと検証済み参照設定（不正なら安全な既定上限以下）で継続する。復元後はDB管理状態と現在のTOMLの差を確認して明示再開する。

通常の詳細設計判断としてTOML、ユーザー単位固定配置、秘密分離、初期収集無効、DB管理状態との二重許可を採用。実設定・schema・unitの作成は実装工程。基本設計変更、実装、実機検証、試験は行わない。次は5-4。
