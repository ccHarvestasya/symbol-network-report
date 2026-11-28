# P1-02 — 型・正規化・取得元プロファイル・読取制約

- 状態: 工程内受入合格 / P1-03移行可
- 正本: [基本設計](../basic-design.md) 3-7、3-11、9-2、10-1、12
- 根拠: [P0-08](../phase-0/p0-08-integration-review.md)、[P0-02](../phase-0/p0-02-mongodb-schema.md)、[P0-04](../phase-0/p0-04-protocol.md)

## 1. 実装順・決定事項

P1-02を小さなコミットに分ける。A: 設定・候補プロファイル境界、B: 共通モデル・BSON/REST/NodeWatch正規化契約、C: 固定読取操作・隔離試験。P1-03の世代・確定ゲートが成立するまで本体による実機取得を行わない。設定検証だけで認証・接続先・チェーン・対応版の実在を保証しない。

設定は版付きTOMLを明示パスから読み、未知キー・型不一致・暗黙のネットワーク選択を拒否する。設定されたネットワークのみ明示enabledを持つ。環境変数で設定を上書きしない。認証済み接続では資格情報そのものではなく異なる環境変数名を指定する。秘密の解決・権限確認は接続アダプターで実装する。認証なしは文字列localhostやDNS名ではなくリテラルloopback IPのみ。URIを設定から直接受け取らない。リモートMongoDBはread_onlyとTLS、リモートRESTはTLSを要求する。設定されたホスト/ポートを後続アダプターの許可先とし、別途明示承認なしに切替/プロキシ/リダイレクト/トポロジー探索を許可しない。TLS検証の無効化オプションは設けない。認証DBはadmin/catapultを初期候補とする。

接続情報をrepr・設定エラーに出さない。実設定のファイル権限、環境変数からの安全な解決、例外/ログ秘匿、同居ホストの認証実態は別途検証が必要。無認証ではDB側の書込拒否は成立しない。初期設定例は無効状態・仮のloopbackポートであり実機設定ではない。

候補プロファイルは固定レジストリとしてコードで管理し、profile_version/model_versionを独立させる。正式なフィールド表・JSON Schema契約・マッピングはBで追加する。P0-08の候補IDと観測版のみを登録するが、すべてruntime_enabled=falseとする。未知版・未承認版は拒否し、NodeWatch補助取得失敗と主要データの確定拒否の区別は後続実装で扱う。

## 2. Aの受入と残課題

- オフライン試験: 無認証リモート/URI、TLSなしリモート、未知キー・設定版・型、秘密非混入、候補版の実行拒否。
- 未実装: CLI設定引数、実行データパス/TZ/負荷制限/世代設定、プロファイルJSON/フィールド表、共通モデル・正規化、MongoDB/REST/NodeWatchの実アダプター、秘密取得、実行時照合、隔離DB試験。
- 今回は接続コードを追加しないため、実際のGET/find以外の拒否はCで試験する。実機接続・正式プロファイル有効化は未許可。
- このコミットのテストは追加済みだが未実行。固定環境のmise run checkで確認する。P1-02の受入は未完了。

## 3. A再試験とB前半（2026-11-28）

Aの初回試験はlock/lint合格、formatの例外括弧1箇所で停止。58a5153でPython 3.15向けの整形差分を修正。運用者から再実行完了の申告あり。全ログ・件数は未提示のため次回checkで確認する。

共通モデルを取得元ライブラリから独立したfrozen/slots dataclassとし、MongoDB正規化は純粋関数として実装。BSON longはInt64、intは正確なint型（bool不可）、generic binary subtype 0はbytesまたはBinary(0)のみ。Height/Timestampはsigned索引範囲に限定、Difficulty/Amount/FeeMultiplier/確定roundは確認済み幅で符号なし復元、件数/index/sizeは負値拒否。Importance/Nemesisと通常の4固有フィールドを分離。TxはトップレベルとEmbeddedを別型にし、ObjectIdは正規化処理内に保持、同一チャンク内で親種別/hash/heightと重複を検証する。Aggregateのcosignatures配列は必須、空配列可。未知Txコードの数値を保持するが、版・意味の対応可否は未判定。FinalizationRecordは保存済みround情報で、観測時刻や確定境界の証明とは異なる。

型・値域・親子不一致・欠損はエラーとし、エラー文に入力値を含めない。共通レコードは検証済み世代コンテキストに所属させる前段の正規化結果であり、単独では世代・確定を保証しない。P1-03でコンテキスト・識別・版の実行ゲート、P1-04でチャンク上限・index連続性・件数/fee/size照合を追加する。Nemesis構造はソース根拠による候補で実履歴試験は未完了。固定プロファイルは全て実行無効のまま。

次のB後半で正式フィールド表/JSON Schema、REST/NodeWatchの正規化と観測品質、共通コンテキスト契約を追加する。Cの接続アダプター・隔離試験は未着手。本コミットの合成試験は固定環境で未実行。既存の依存ロックは変更しない。


## 4. B-1固定環境試験結果

運用者提供ログ（26a8b2f、sakia）: Python 3.15.2、lock 21 packages / 1ms、Ruff lint合格、12 files already formatted、pytest 31/31合格（0.22秒）。CLI4、config9、Mongo正規化13、profiles2、runtime3。A再試験も合格として記録する。本番DB/HTTP接続・正式プロファイルの受入ではない。

## 5. B-2 REST・NodeWatch正規化

REST必須4経路の応答からChainInfo・RestNodeIdentity・RestBlockIdentity・NetworkPropertiesを生成する純粋関数を実装。Heightはsigned索引上限、確定Height<=先端、Hash/Seed32 bytes、ネットワーク/指定Height一致を要求する。現在設定は観測値であり過去Heightへの適用根拠としない。P0-03の秒表現・10進桁区切り・16進通貨ID・fork単一値/集合/空を項目別に解析する。観測済みfork項目を必須とし、未知追加項目は統計根拠に使用しない。選択した原文字列を保持する（全生応答保存や設定履歴は後続）。fee補助観測ではlowestとminを別値として保持。node/server・node/healthの契約は版/接続ゲートと併せて後続実装する。独立Seed照合、世代登録、旧確定Hash照合はP1-03。

NodeWatchはAPI/Peer一覧を別スコープ、取得時刻をUTCに統一し、元観測時刻/網羅性/チェーン識別の未確認理由を保持する。正常な応答もpartial、空一覧は全ネットワーク0件と解釈しない。行単位で欠損/null/不正を区別し、Height不整合をロール・版の利用可能性と分離する。未知rolesビットを残す。共有キーや完全同一行はこの段階では削除しない（後続の指標別同一性処理）。不正行も母数の証拠として残す。endpointはHTTP(S)の基本構造のみ検証し、資格情報入りは保持しない。DNS解決・個別接続は行わない。個別値は公開出力しない。balance/nameは契約診断のみ、集計対象外。未使用の任意フィールド（finalizedEpoch/Point/Hash等）の型契約、取得失敗時のunavailable/invalid状態、指標別品質集約は後続で追加する。staleは根拠がないため付与しない。

B-2は合成入力による試験を追加したが固定環境では未実行。B-3のプロファイルJSON/Schema・フィールド表、Cの接続アダプター/隔離試験は残る。候補プロファイルのruntime_enabledは全てfalse。依存追加・実機接続・定期起動なし。


## 6. B-2固定環境試験結果

運用者提供ログ（e1650f4、sakia）: Python 3.15.2、lock 21 packages / 1ms、Ruff lint合格、16 files already formatted、pytest 52/52合格（0.23秒）。CLI4、config9、Mongo正規化13、NodeWatch7、profiles2、REST14、runtime3。初回のformat差分2箇所はe1650f4で修正済み。本番接続・正式プロファイルの受入ではない。

## 7. B-3 プロファイル契約

パッケージ内 `src/symbol_network_report/profile_data/` のmongodb.json、symbol-rest.json、nodewatch.jsonを固定候補レジストリの正本に変更し、schema.json（JSON Schema Draft 2020-12）でメタデータとフィールド表の構造を検証する。パッケージ資源として読取り、任意パス・任意ユーザーJSONから登録しない。従来のlist_profiles/require_runtime_profile契約を維持する。runtime_enabledは現段階ではSchemaでもfalse固定（2026-11-29に試験専用として変更。[P1-06準備書](p1-06-live-preparation.md)11節）。verified_atはPhase 0限定調査日であり本体の正式対応認定日ではない。

operation単位でrequired_fields、optional_fields、conditional_fields（条件・必須・禁止）を定義し、BSON型・JSON型・符号復元・値域・適用条件とhandling（normalized/diagnostic/deferred）を記録する。MongoDBの条件表は通常/Importance/Nemesis・トップレベル/Embedded・Aggregateの区別を反映する。RESTは必要4経路と手数料、NodeWatchは一覧のフィールド表を定義する。未実装経路/項目はdeferredで明示する。NodeWatchの必須は提供元契約であり、欠損時に行全体を破棄する指示ではない。

JSON Schemaはプロファイル定義の契約を検証する。取得元の生BSON/JSONの意味検証は既存の明示コードが担当し、フィールド表から任意クエリ・自動変換・実行許可を生成しない。外部公開統計のJSON Schemaとは別契約。フィールド表の全面的なコード一致・版変更・投影の統合検証はC/P1-03/P1-04で継続する。今回のテストはSchema違反・未承認の有効化・未知source・条件矛盾・主要フィールドの契約を対象とする。P1-03の世代コンテキスト、node/server・node/health、NodeWatch補助経路、指標別品質は未完了。

固定環境でのB-3試験と配布資源の確認は未実施。Cの固定読取操作・隔離試験へ進む前に確認する。実機接続・正式プロファイル有効化・依存変更なし。


## 8. B-3固定環境試験結果

運用者提供ログ（a8a97e4、sakia）: Python 3.15.2、lock 21 packages / 1ms、Ruff lint合格、17 files already formatted、pytest 66/66合格（1.15秒）。追加profile_contracts14件合格。編集可能インストール上の資源読取りは確認済み、wheel同梱は未確認。NodeWatch countの未実装経路表記をP0-06診断コードに合わせて /api/symbol/nodes/count に訂正した。

## 9. C-1 固定HTTP読取境界

RESTの5固定GETとNodeWatchのAPI/Peer固定GETを型付きメソッドで実装し、任意URL/HTTPメソッド/クライアントを公開APIから受け取らない。RESTは明示設定のhost/port/tlsを再検証し、NodeWatchはnetwork別の固定baseを使用する。block Heightは正のsigned int64のみ。公開factoryはenabledと固定候補プロファイルの実行許可を接続前に検査する。現状全候補falseのため実ネットワーク接続不可。内部readerはHTTPX MockTransportでのみ検証する。Python内部属性は任意コード実行を防ぐセキュリティ境界ではない。

接続5秒/読取15秒、pool1、TLS検証有効、環境プロキシ等を無視、リダイレクト追従なし、応答16 MiB上限（Phase 0調査上限を採用）、JSON UTF-8のみ、重複キー/NaN/Infinity拒否、Content-Encodingはidentityのみを許可する。30秒の応答予算は受信中/終了時のチェックであり厳密な実時間強制終了ではない（単一読取タイムアウトとHTTPX内部バッファの影響あり）。再試行は初期実装では0回。予算内最大3試行とバックオフ/全体deadline、負荷検証はP1-04の実行制御で扱う。実装は応答全体を正規化前にメモリへ保持する。

HTTP異常は入力URL/本文を含まないHttpReadErrorに変換し、invalid/unavailableを区別する。正規化エラーも別途保持する。通信失敗からのNodeSnapshot状態生成、NodeWatchの指標別品質統合は後続。node/server・node/health・NodeWatch補助経路は未実装。ログ設定やトレース/外部ライブラリの出力制御、実際のソケット/TLS検証は未検証。C-1のMockTransport試験を追加したが固定環境未実行。C-2 MongoDB固定読取・クエリ計画ガード、C-3 隔離環境と統合受入は残る。実機接続・定期起動・依存変更なし。


## 10. C-1固定環境試験結果

運用者提供ログ（539d5d3、sakia）: Python 3.15.2、lock 21 packages / 1ms、Ruff lint合格、19 files already formatted、pytest 84/84合格（0.98秒）、HTTP読取18件。初回import順序とwith整形差分は7e49899/539d5d3で修正。モック試験であり実ソケット/TLSの検証ではない。

## 11. C-2 固定MongoDB読取境界

catapult固定DB、blocks/transactions/finalizedBlocksのみ。公開factoryはenabled、認証/ホスト設定再検証、候補プロファイルの実行許可を接続前に検査する。現状全falseで実機接続不可。認証情報は接続時のみ指定環境変数から取得し欠損なら停止。無認証リモート禁止、認証リモートTLS、directConnection、SRV/任意URIなし、最大pool2、driver再試行なし。認証DBでの実際の権限・DNSによる接続先の信頼は別途検証する。

固定操作は単一Heightの識別、連続Heightのblocks、同範囲のtransactions、epoch/pointの確定記録、timestamp開始/終了境界。識別用BlockIdentityは取得元非依存としREST既存名は互換alias。HeightのBSON long化、固定projection、既存索引のqueryPlannerを毎回確認し、許可する直列LIMIT/FETCH/PROJECTION/IXSCAN以外、期待索引/キー順/方向不一致、multikey/partial/sparseは停止。SBEのqueryPlanラッパーを許容する。explainと実検索は同一形状だが実行計画を固定・保証するものではない。索引追加/強制hintなし。任意find/commandやMongoClientの公開APIなし。PyMongo内部の接続・認証・カーソル管理コマンドは必要な通信であり業務書込ではない。

暫定ガードはHeight最大2000、Tx文書20000、再BSON化サイズ合計32 MiB（操作別）、batchSize500、30秒のCSOTとmaxTimeMS。Txは上限+1で打ち切り超過拒否、blockは件数/連続Height確認、親子照合は正規化層。上限は運用確定値でなくP1-04で高密度・メモリ・分割再取得等を検証する。32 MiBはPython RSSやドライバー受信バッファの上限ではない。timestamp境界と確定記録はチェーン確定の証明ではない。取得範囲の確定ゲート・世代・実版照合はP1-03、Tx件数/fee/size完全性と実カーソル/予算はP1-04。確定round検索は符号付き非負範囲のみ、上位符号境界は保留。

固定環境未試験。fake DBでクエリ形状、禁止計画、入力検証、上限、秘密非混入、候補実行拒否を確認する試験を追加した。実DBの権限強制、全操作の正規化/投影照合、ログ/traceの秘匿、C-3隔離環境試験、wheel資源同梱は残る。読み取り以外の業務経路を追加せず、実機接続・索引変更・本番timer・依存変更なし。


## 12. C-2固定環境試験結果

運用者提供ログ（ed6774f、sakia）: Python 3.15.2、lock 21 packages / 1ms、Ruff lint合格、21 files already formatted、pytest 106/106合格（1.15秒）、MongoDB読取22件。初回の関数定義の整形差分はed6774fで修正。fake DB試験であり実MongoDBの計画・認証/権限制御の証明ではない。

## 13. C-3 隔離環境・統合受入

固定projectionとプロファイル必須/条件付き項目の一致試験を通常pytestへ追加する。別途 tools/phase1/check_isolated_mongo.py を用意し、ローカルDockerの新規使い捨てMongoDB 7.0.45コンテナのみで実DB試験を実施する。通常checkから自動実行しない。既存ノードのDB/ポート/コンテナ/資格情報を引数に取らず、ローカルDocker socket固定、既存imageのみ（自動pullなし）、ランダム名・資格情報、loopbackランダムポート、tmpfs、1GiB/1CPU上限、識別/label/マウント検証、終了時に生成コンテナIDのみ削除。Docker権限は既存の運用者のみ使用、Report実行ユーザーに付与しない。既存ノードの負荷優先、可能なら別ホストで実行する。新規image取得は運用者判断。

合成データの初期化・索引作成・権限作成は隔離専用試験コードだけで行う。限定find権限のユーザーで6固定操作・親子projection・空Tx・書込/索引/範囲外読取拒否・索引削除後の計画拒否を確認する。これは実ノードの権限や本番データの整合性を証明しない。公開factoryの実行無効は変更しない。スクリプトは内部readerを直接使う。失敗時は詳細な資格情報/URI/コマンド出力を出さず停止。異常終了時は隔離コンテナの残存を確認すること。既存ノードの操作・削除はしない。

実行手順は [C-3隔離試験](p1-02-c3-isolated-tests.md) を参照。固定環境での追加pytest、隔離試験、wheel資源同梱確認は未実施。C-3全条件の確認後にP1-02の移行判定を行う。実ソケットTLS・完全な運用ログ秘匿・実機配置/認証/資源基準は別の受入ゲートに残す。


## 14. C-3初回試験記録

運用者提供ログ（0869a54、sakia）: tsuduriでpytest 109/109合格（1.17秒）、harvestasyaの独立環境でも109/109合格（2.15秒）。両方ともPython 3.15.2、lock 21 packages、Ruff lint/format合格、22 files already formatted。MongoDB 7.0.45の既存image確認済み。試験前available RAM 10 GiB、Mainnet/Testnet MongoDBメモリ使用率63.95%/68.18%。別ユーザーのmise環境未導入による起動エラーは解消した。

隔離試験初回はFAIL。元の出力が一律であり、起動/初期化/クエリ/権限/後処理のどこで失敗したか未判定。固定段階ラベル、固定assert理由、例外クラス、許可した数値エラーコードのみを表示する診断に変更する。資格情報、任意例外メッセージ、Docker inspect全文/ログは表示しない。成功判定・権限制約・本体の実行無効は変更しない。再試験前に残存隔離コンテナと資源状態を確認する。wheel未確認、P1-02受入保留。


## 15. C-3再試験・wheel確認・P1-02受入判定

運用者提供ログ（b561031、sakia、harvestasya）: 再実行前に隔離コンテナ残存なし。MongoDB 7.0.45の新規コンテナ生成、識別/マウント/ポート確認、認証、版確認、合成データ/索引/限定ロール設定、固定6操作、親子projection、空Tx、insert/index作成/対象外コレクション/無制限DB一覧拒否、欠損索引拒否、cleanupが全てPASS。初回失敗の原因は未特定。再試験で成功した事実のみ記録する。

同一運用者がuv build --wheelを実行し symbol_network_report-0.1.0.dev0-py3-none-any.whl の生成成功。schema.json、mongodb.json、symbol-rest.json、nodewatch.jsonの4資源の同梱確認PASS。wheelを別環境にインストールした完全動作試験ではない。

**判定: P1-02の工程内受入合格、P1-03へ移行可。** 通常109件、固定projection契約、実DB隔離権限/固定操作、wheel資源を受入証拠とする。本番プロファイルは全て実行無効。初回隔離試験失敗の再現性、実ソケットTLS、運用ログ/trace全体の秘匿、実配置/認証/同期監視/資源基準、独立Seed/実版/digest根拠、負荷/チャンク完全性は後続の該当ゲートで扱う。未実装補助経路・指標別品質を完了扱いしない。本番ノード変更・実機読取開始・定期起動なし。

2026-11-29追記: Ubuntu 24.04互換性はユーザー指示により受入対象外。その他の未検証事項は維持する。
