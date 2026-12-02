# 参照詳細設計

- 状態: 策定中（2026-12-02）
- 正本: [参照契約](../basic-design/reference-contract.md)、[基本設計](../basic-design/basic-design.md)
- 依存: [取得](01-acquisition.md)、[統計](02-statistics.md)、[保存](03-storage.md)

| STEP | 項目 | 状態 |
| --- | --- | --- |
| 4-1 | CLI構成・操作体系 | 確定 |
| 4-2 | 指標カタログ・検索条件・対応範囲 | 確定 |
| 4-3 | 入出力JSON Schema・数値型・品質情報 | 確定 |
| 4-4 | 参照ID・改訂・ページング・変更履歴 | 未着手 |
| 4-5 | エラー処理・処理上限・アクセス制御 | 未着手 |
| 4-6 | 静的出力・外部連携・参照契約の確定 | 未着手 |

## 1. STEP 4-1 CLI構成・操作体系

### 1.1 入口と責務

Pythonパッケージの独立console scriptとして symbol-network-report（参照）と symbol-network-report-admin（管理）を提供する。管理側の操作はSTEP 5。参照側は管理サブコマンドを登録しない。共通の内部型・計算定義を利用しても参照側から収集/管理処理を呼び出さない。設定済みローカルDBへのmode=ro/query_only接続、保守共有ゲート、短いread transactionで一貫したhead/coverage/pendingを読む。DB不存在時に作成しない。外部通信、任意SQL、任意パス、任意シェル、設定変更、参照結果の永続化を禁止する。同一OSユーザーでの機能境界であり強制的なOS権限隔離ではない。

### 1.2 操作

| CLI名 | 論理操作 | 主な引数 |
| --- | --- | --- |
| list-networks | list_networks | network（任意） |
| list-metrics | list_metrics | network, generation, metric（任意） |
| latest | latest | network, generation, metrics, finality, filters |
| aggregate | aggregate | network, generation, metrics, start, end, finality, filters |
| timeseries | timeseries | network, generation, metrics, start, end, granularity, finality, filters, page |
| compare | compare | network, generation, metric, comparison mode, periods/base date, finality, filters |
| events | events | network, generation, range, event types, condition, finality, change mode, page |
| get-reference | get_reference | reference_id |
| status | status | network, generation, metrics（任意） |

引数の厳密な必須性・許容組合せは4-2/4-3、ページと変更モードは4-4。status/list-networksは全ネットワークの明示的な一覧を許容し、統計/観測事実の検索は単一network必須。generation省略は指定networkの現行登録世代を選択し、実際の世代を必ず返す。旧世代は明示指定。世代未確認の時点観測は指定networkの観測系列として明示し、現行世代の確定データに帰属させない。異なる世代やネットワークを暗黙に混ぜない。確定系の既定はfinalized、暫定は明示要求、M05/M11はnot_applicable。混在する指標要求では指標別に適用し、矛盾する指定は非対応として返す。

### 1.3 呼出方式

基本形は symbol-network-report <operation> --request-json '<JSON object>'。同じ要求を --request-stdin で標準入力から受け取れる。両者は排他。引数なしは空要求として検証する。JSONは4-3の操作別schemaで検証し、未知フィールド・重複キーを拒否する。AIアダプターは許可された操作を固定引数配列で起動し、shell=False相当、JSONはstdinで渡すことを推奨する。入力でDBパス/接続先を選択させない。 --help / --version は人間向けの例外であり通常操作のstdoutは単一JSON文書、診断はstderr。契約版は応答に付与する。通常操作に対する不正引数も可能な限り構造化エラーとする。人間向け表形式は初期必須としない。

例（引数名の最終schemaは4-3）:
```sh
symbol-network-report list-networks
symbol-network-report list-metrics --request-json '{"network":"mainnet"}'
symbol-network-report aggregate --request-json '{"network":"mainnet","metrics":["block.count"],"start":"2026-12-01T00:00:00+09:00","end":"2026-12-02T00:00:00+09:00","finality":"finalized"}'
```

### 1.4 外部連携

シノノメエンジンのツールアダプターは操作別schemaを使用し、許可された操作だけ登録する。Reportは人格、LLM、MCP、HTTPサーバーに依存しない。非対応/未取得の場合も直接調査へ自動フォールバックしない。利用側が別の権限・予算で調査を選択し、Reportの根拠と区別する。観測文字列はデータであり命令ではない。CLI契約版と指標定義版は独立。実行ファイル名・JSON要求方式・9操作は通常の詳細設計判断。実装・実機検証は行わない。次は4-2。

## 2. STEP 4-2 指標カタログ・検索条件・対応範囲（確定）

### 2.1 カタログ

list-metricsは統計設計3〜6の全metric_idを正本とする。初期定義版1。M12はcompareの比較契約であり独立した指標群を複製しない。旧17系列は比較互換プロファイルとして対応表を公開し、別の意味の指標を同じIDに混ぜない。各項目にmetric_id、definition_version、description、unit、value_type、operations、filters（型、既定、組合せ制約）、granularities、finalities、composition_kind、availability、limitationsを持たせる。定義上の対応と実データの取得/保持/品質を区別する。network未指定時は定義のみ、指定時は世代・利用可能範囲・欠損の概要も返す。詳細な区間はstatusで取得する。定義はコードと保存定義版に照合し、利用者の要求で自動追加しない。

### 2.2 指標別許可条件

以下の表の条件のみ初期対応。各行の指標IDは統計設計の列挙に限定し、接頭辞による任意ID受付はしない。B=ブロック明細、T=取引明細、W=対応する15分中間値、S=時点観測。複合条件は必要な全入力が揃い意味が維持される場合のみ許可する。

| 指標 | 許可フィルター | 入力 |
| --- | --- | --- |
| block.*（互換間隔除く） / difficulty.* | block_type | B |
| block.interval_within_period_mean | なし | B |
| transaction.top_level_count / embedded_count / total_count / count_by_type | transaction_type（選択されたplacementの意味を維持） | T/W |
| transaction.aggregate_complete_count / aggregate_bonded_count | なし | T/W |
| transaction.embedded_count_by_parent | parent_hash | T |
| transaction.transfer_count / encrypted_format_transfer_count | placement | T/W |
| transaction.capacity_* | block_type | B |
| fee.total / multiplier_distribution_all / multiplier_distribution_nonempty | block_type | B |
| fee.transaction_paid | transaction_type, parent_hash | T |
| fee.transaction_paid_total / transaction_mean | transaction_type（top-levelのみ） | T/W |
| harvest.* | block_type | B |
| transfer.xym_count / total / max | placement, sender_address, recipient_address | T/W（Wはplacementのみ） |
| watch.related_transaction_count | condition_id, condition_version, transaction_type | T/W |
| watch.xym_* | condition_id, condition_version, placement | T/W |
| account.unique_involved_address_count | transaction_type, involved_address | T/W（Wは全体のみ） |
| account.unique_transaction_signer_count | placement, transaction_type | T/W（Wはplacementのみ） |
| operation.* | placement, operation_kind, mosaic_id, namespace_id（当該操作に意味のあるもの） | T/W（Wはplacement/分類のみ） |
| chain.* | なし | S |
| node.* | scope | S |

固定指標の意味を変更する条件は拒否する。例: capacity_utilizationにtransaction_type、fee.transaction_meanにembedded、互換間隔にblock_type、related_transaction_countにembedded。block_typeはU16コード、transaction_typeもU16コード、未知有効コードを許容する。placementはtop_level/embedded/total（既定total、固定母集団指標では指定不可）、scopeはapi/peer/combined（既定combined）。operation_kindは統計設計4.5の固定分類。hashは32bytes小文字hex、アドレスは検証済み実アドレスの24bytes小文字hex（involved_addressのみ未解決識別子も可）、mosaic_id/namespace_idはU64正準十進文字列。送金方向は歴史的解決済み実アドレスに対して判定する。監視指標は登録済みcondition_id必須、condition_version省略時は現行版を明示して返す。旧版は明示指定。未登録アドレスをwatch条件として自動登録しない。任意アドレスの送金調査はtransfer系の保持明細に限る。条件の意味が変わる期間を暗黙に結合しない。各filterは単一値、複数条件はAND、任意式・OR・正規表現・SQLを受け付けない。複数指標要求では全指定指標が対応する共通filterのみ許可し、異なる条件は別要求とする。

### 2.3 操作と期間

latestは期間指標では最新の採用済み標準30分窓を返し、最新試行・最後の利用可能窓・鮮度を区別する。時点指標は最新観測点と最新試行を区別する。aggregateは期間指標の半開区間[start,end)を必須とし、時点観測の加算は非対応。timeseriesは期間指標に15m/30m/day/week/monthを許可（UTC固定窓、JST暦日、日曜始まり週、JST暦月）。端数窓は要求範囲との交差を明示し保持明細で算出可能な場合のみ返す。時点指標はobservations（既定）または同じ粒度の窓内最終観測点を返す。欠測を補間しない。fee.transaction_paidとtransaction.embedded_count_by_parentはaggregateの期間内明細型結果に限定し、ページング必須、latest/timeseries/compare非対応。分布型指標はcompareの初期対象外。compareは統計設計6の同幅期間スカラー比較と17日次互換系列のみ、比較可能な固定カテゴリを明示し、M05/M11非対応。期間比較は両側同じ条件・世代・定義・単位、暫定は明示指定かつ統計設計6の短周期条件。日次平均は完了JST日と確定値に限定する。

eventsはevent_type、condition_id/version、finality、期間を指定可能。範囲インフレ変更は根拠区間との重なりで選択し正確な発生時刻を捏造しない。取消は既定除外、変更モードで取得する。statusはネットワーク/世代/指標別の取得範囲、保持範囲、欠損、再計算待ち、鮮度、停止理由を返す。全期間無制限要求は許可せず上限は4-5。

### 2.4 利用可能範囲の判定

定義・操作・フィルターの適合を先に検証し、次に世代/条件/確定境界、保持とcoverageを照合する。Bは保持済みブロック明細から任意境界、Tは実際の保持明細から任意境界、Wは整列15分かつ対応条件の正確な中間値のみ。120暦日＋当日は保持保証であり、それ以前でも明細が残れば利用可能。古い明細削除済みで端数や条件を復元できない場合はout_of_retention、未収集ならnot_acquired、定義上非対応ならunsupported_condition。複数区間の一部のみ利用可能ならpartial_resultと不足範囲。完全評価済みの空集合だけno_matches/正常0。非対応条件を黙って無視したり、期間を丸めたり、別指標へ置換したりしない。時点観測の世代未確認はnetwork観測として明示し、旧世代指定時に混ぜない。明示世代なしの観測検索は現行世代と未確認観測を別系列として返す。

通常の詳細設計判断として許可リスト、単一値AND、共通filter、粒度、明細型操作の制約を採用する。初期は汎用検索言語を導入しない。指標ごとの実装schemaとカタログの機械的整合確認は実装工程。基本設計変更、実装、実機検証、試験は行わない。次は4-3。

## 3. STEP 4-3 入出力JSON Schema・数値型・品質情報（確定）

### 3.1 スキーマ構成

JSON Schema Draft 2020-12、CLI契約版1。実装時に schemas/reference/v1/ に common.schema.json、各論理操作の request/response.schema.json、指標値・事実payloadの定義を配置し、ローカル参照で解決する。ネットワークからschemaを取得しない。要求はadditionalProperties:false（合成型ではunevaluatedProperties:false）、重複キー、非有限値、型の暗黙変換を拒否。応答も版ごとの固定契約。指標定義版と比較契約版は独立。schemaの構造検証に加えて、期間順序、数値範囲、アドレスchecksum、指標と条件の対応、世代整合を意味検証する。schemaファイルそのものの実装は後工程。

### 3.2 要求契約

共通の任意contract_versionは整数1（省略1）。networkはmainnet/testnet、generationはgeneration_idの64桁小文字hex、definition_versionは正整数（省略は現行定義）。metricsは重複なしの非空ID配列、metricは単一ID。filtersは2.2の許可型のみ、既定空。finalityはfinalized/provisional/not_applicable（events変更モードではrevokedも可）、省略時は指標別既定。明示指定は全対象に適合すること。期間はoffset必須のRFC3339日時、秒以下最大3桁、実在日時、start<end、半開区間。UTCに正規化する。日付のみはbase_dateに限定しJST暦日。nullは明示許可した項目以外入力不可。

| 操作 | 必須 | 任意（共通contract_version除く） |
| --- | --- | --- |
| list_networks | なし | network |
| list_metrics | なし | network,generation,metric,definition_version |
| latest | network,metrics | generation,definition_version,finality,filters |
| aggregate | network,metrics,start,end | generation,definition_version,finality,filters,page |
| timeseries | network,metrics,start,end | generation,definition_version,finality,filters,granularity,page |
| compare | network,mode | generation,definition_version,finality,filters,metric,legacy_series,period,baseline,base_date |
| events | network | generation,start,end,event_types,condition_id,condition_version,finality,mode,page |
| get_reference | reference_id | なし |
| status | なし | network,generation,metrics,start,end,page |

generation指定にはnetwork必須。start/endは対で指定。eventsの通常mode=currentは期間必須、mode=changesの開始位置・上限は4-4/4-5。pageはlimit（正整数）とcursor（不透明文字列）、対応操作のみ、aggregateでは明細型のみ。compareのmode=period_aggregateはmetricとperiod={start,end}必須、baseline省略は直前同幅、base_date/legacy_series禁止。daily_value_meanは旧17系列のlegacy_series必須、base_date省略は直前完了JST日、period/baseline/metric禁止、互換プロファイルに反するfilter禁止。granularity省略は期間系30m、観測系observations、混在時は明示共通粒度必須。明細型と通常集計の混在要求は拒否。定義版は各指標に適合する共通版のみ指定可。ページングの継続条件と上限は後続工程。

### 3.3 数値・識別子

| 型 | JSON表現 |
| --- | --- |
| count/height/byte/ms/atomic_unit/difficulty_raw等の整数値・集計件数 | 正準十進文字列 |
| 符号付き差分 | 正準十進文字列（負値可） |
| 正確な平均・比率・中央値 | {numerator:string,denominator:string}（既約、分母正） |
| 非有理数の近似（標準偏差等） | {decimal:string,precision:50,rounding:"half_even",approximate:true} |
| 小型制御値（版、U8/U16/U32コード、page limit等） | JSON integer、型別範囲内 |
| 時刻 | UTC RFC3339、ミリ秒3桁、Z |
| hash/key/generation | 固定長小文字hex |
| address | 48桁小文字hex |
| bool | JSON boolean |
| 不明・算出不能 | null |

整数文字列は0または先頭ゼロなしの数字、符号付きは負号可、-0禁止。U64は上限を意味検証、総和は任意精度。浮動小数JSON numberを統計値に使用しない。比率は0..1（相対変化は定義に従う別単位）、百分率/percentage_pointを混同しない。原子単位値はcurrency_mosaic_id、divisibility（不明null）、設定根拠を伴う。換算表示は任意補助で原値を置換しない。utc_ms指標の値はUTC日時文字列としunitはutc_ms、value_typeはtimestampと明示する。分布は型付きkey/valueの配列と母数、順序は定義の安定順、未知コードを保存。明細は安定キーと値・根拠を持つ行配列。近似Decimalは統計設計6の50桁演算契約に従い、正確な有理数と区別する。

### 3.4 応答共通形式

通常応答は単一JSON object。必須 contract_version, operation, outcome, evaluated_at, request, data, issues, page。requestは検証済み正規化要求（不正入力時null、入力原文を反射しない）。dataは操作別objectまたはnull、pageは非ページ操作null、対応操作は4-4の継続情報。issuesはcode、severity、safe field、対象metric/range、説明、必要なら対応条件を持つ構造化配列。資格情報、接続先、ファイルパス、例外trace、原文を含めない。operation不明時はnull。outcomeは取得設計7.2の10値を使用する。複数結果の一部利用可能ならpartial_result、全体不正入力はdata=null。正常な空一覧と失敗を区別する。

dataの操作別必須構造: list_networks={networks:[]}; list_metrics={metrics:[]}; latest/aggregate/timeseries={results:[]}; compare={comparison:{...}}; events={events:[],coverage:{...}}; get_reference={reference:{...}}; status={networks:[]}。結果行はnetwork,generation,metric_id,definition_version,period（時点はnull）,observed_at（期間はnull）,filters,unit,value_type,value,quality,coverage,evidence,reference_id,revisionを持つ。観測の未確認世代はnull。動的集計のrevisionはnull、reference_idは4-4に従う。採用結果なしでは両方null。latestはlatest_attemptとlast_usableの別情報、timeseriesは要求窓と実際の観測点/有効範囲を区別する。compareは両側の結果行、方式、比較契約版、差、相対差、日次互換では統計設計6の各窓・有効日数・標準偏差・偏差・連続日数を持つ。eventsはevent_id/revision/type/condition_id/version/network/generation/height/hash/時刻または根拠区間/payload/quality/evidence/reference_id/relationsを持つ。statusは取得・保持区間、最終試行/成功、停止・pending、境界を含む。list系は2.1の定義と状態を返す。

### 3.5 品質と根拠

qualityは acquisition(acquired/not_acquired/failed/out_of_retention), completeness(complete/partial/gap/mismatch/not_computable/unverified), finality(finalized/provisional/revoked/not_applicable、採用なしnull), requested_finality, freshness(normal/delayed/unknown), source_freshness, reasons（取得設計7.3のコード配列）を持つ。鮮度判定時刻はevaluated_at、収集時刻・元観測時刻・最終成功時刻を区別し不明null。outcomeは呼出の軸でありqualityに混ぜない。結果単位で必要ならoutcomeも付与する。coverageはrequested_period、対象/採用/欠損/未確認/保持範囲外の区間、母集団別expected/valid/missing/invalid/not_applicable件数（不明null）、確定/暫定内訳、lower_boundフラグを持つ。区間は時刻または高さの半開区間で型を明示し、重複計上しない。evidenceはsource_kind、run_idまたは入力manifest識別、設定版、条件版、H/F/Pと確認hash、入力改訂/範囲の要約を持つ。取得根拠のない項目はnull。巨大な入力一覧は応答上限に従い要約し、根拠省略を明示する。完全空集合の件数/総量は"0"、未取得や未定義値はnull。部分値を完全値として返さない。動的鮮度は採用改訂を変更しない。

通常の詳細設計判断として正準整数文字列、既約有理数、UTC日時、共通応答形式を採用。実際のschema作成・検証は実装工程、基本設計変更・実機検証・試験は行わない。次は4-4。
