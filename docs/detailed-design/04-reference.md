# 参照詳細設計

- 状態: 改訂中（2026-12-29着手。前版は2026-12-02に確定・凍結）
- 正本: [参照契約](../basic-design/reference-contract.md)、[基本設計](../basic-design/basic-design.md)
- 依存: [取得](01-acquisition.md)、[統計](02-statistics.md)、[保存](03-storage.md)、[M13](07-voting-finalization.md)

| STEP | 項目 | 状態 |
| --- | --- | --- |
| 4-1 | CLI構成・操作体系 | 確定 |
| 4-2 | 指標カタログ・検索条件・対応範囲 | 確定 |
| 4-3 | 入出力JSON Schema・数値型・品質情報 | 確定 |
| 4-4 | 参照ID・改訂・ページング・変更履歴 | 確定 |
| 4-5 | エラー処理・処理上限・アクセス制御 | 確定 |
| 4-6 | 静的出力・外部連携・参照契約の確定 | 確定 |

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

M13には、上の9操作とは別に9章の専用固定操作を加える。9操作の意味と要求は変えない。

引数の厳密な必須性・許容組合せは4-2/4-3、ページと変更モードは4-4。status/list-networksは全ネットワークの明示的な一覧を許容し、統計/観測事実の検索は単一network必須。generation省略は指定networkの現行登録世代を選択する。ただしM05/M11の時点観測およびstatusの観測部分は、登録世代がなくてもnetwork単位の世代未確認系列を参照可能とする。解決済み系列は7に従い明示する。旧世代は明示指定。世代未確認の時点観測は指定networkの観測系列として明示し、現行世代の確定データに帰属させない。異なる世代やネットワークを暗黙に混ぜない。確定系の既定はfinalized、暫定は明示要求、M05/M11はnot_applicable。混在する指標要求では指標別に適用し、矛盾する指定は非対応として返す。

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

list-metricsは統計設計3〜6とM13詳細設計8章の全metric_idを正本とする。M13の指標は、operationsに9章の操作だけを示し、latest・aggregate・timeseries・compareでは`unsupported_condition`とする。初期定義版1。M12はcompareの比較契約であり独立した指標群を複製しない。旧17系列は比較互換プロファイルとして対応表を公開し、別の意味の指標を同じIDに混ぜない。各項目にmetric_id、definition_version、description、unit、value_type、operations、filters（型、既定、組合せ制約）、granularities、finalities、composition_kind、availability、limitationsを持たせる。定義上の対応と実データの取得/保持/品質を区別する。network未指定時は定義のみ、指定時は世代・利用可能範囲・欠損の概要も返す。詳細な区間はstatusで取得する。定義はコードと保存定義版に照合し、利用者の要求で自動追加しない。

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

定義・操作・フィルターの適合を先に検証し、次に世代/条件/確定境界、保持とcoverageを照合する。Bは保持済みブロック明細から任意境界、Tは実際の保持明細から任意境界、Wは整列15分かつ対応条件の正確な中間値のみ。120暦日＋当日は保持保証であり、それ以前でも明細が残れば利用可能。古い明細削除済みで端数や条件を復元できない場合はout_of_retention、未収集ならnot_acquired、定義上非対応ならunsupported_condition。複数区間の一部のみ利用可能ならpartial_resultと不足範囲。完全評価済みの空集合だけno_matches/正常0。非対応条件を黙って無視したり、期間を丸めたり、別指標へ置換したりしない。時点観測の世代未確認はnetwork観測として明示し、旧世代指定時に混ぜない。明示世代なしの観測検索は現行世代（存在する場合）と未確認観測を別系列として返す。latestの最新点・最新試行、timeseriesの窓内最終点、statusの観測状態は各系列で独立判定する。未登録でも未確認系列に保存済み観測があれば値と品質を返し、登録世代を必要とする指標のみnot_acquiredとする。混在要求は利用可能な部分をpartial_resultで返す。未確認系列のgenerationはnull、identity_statusと理由を明示し、架空の世代IDを発行しない。明示世代指定時は未確認系列を除外する。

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

次の三つを、互いに別の項目で返す。どれかを他の値から推測させない。

| 項目 | 内容 |
| --- | --- |
| quality | 下記の状態と理由 |
| adoption | 現行の値として使えるか（3.6） |
| outcome | 呼出しの結果 |

qualityは acquisition(acquired/not_acquired/failed/out_of_retention), completeness(complete/partial/gap/mismatch/not_computable/unverified), finality(finalized/provisional/revoked/not_applicable、採用なしnull), requested_finality, freshness(normal/delayed/unknown), source_freshness, reasons（取得設計7.3のコード配列）を持つ。鮮度判定時刻はevaluated_at、収集時刻・元観測時刻・最終成功時刻を区別し不明null。outcomeは呼出の軸でありqualityに混ぜない。結果単位で必要ならoutcomeも付与する。coverageはrequested_period、対象/採用/欠損/未確認/保持範囲外の区間、母集団別expected/valid/missing/invalid/not_applicable件数（不明null）、確定/暫定内訳、lower_boundフラグを持つ。区間は時刻または高さの半開区間で型を明示し、重複計上しない。evidenceはsource_kind、run_idまたは入力manifest識別、設定版、条件版、H/F/Pと確認hash、入力改訂/範囲の要約を持つ。取得根拠のない項目はnull。巨大な入力一覧は応答上限に従い要約し、根拠省略を明示する。完全空集合の件数/総量は"0"、未取得や未定義値はnull。部分値を完全値として返さない。動的鮮度は採用改訂を変更しない。

evidenceには、値が依存した採用境界と、照合に使ったノードのnode_ref、照合の状態（matched / evidence_missing / single_node / mismatched）、照合した項目を含める。node_refは不透明なIDとし、接続先・運営者・名前を返さない。ノードごとの報告値（M05、statusのノード観測）は、採用境界と別の項目に置き、どのノードの値かをnode_refで示す。完全性の判定は統計設計2.7.1に従い、参照層で独自に緩めない。

### 3.6 現行採用状態

結果の行ごとに `adoption` を付ける。判定は保存設計6.7の順とし、値・head・再計算待ち・矛盾・coverage・境界を同じ読取りトランザクションで読む。

| state | 条件 | value |
| --- | --- | --- |
| current | 現行の採用値、または安全な現行入力から動的に計算した値 | 返す |
| unavailable | 未照合、再計算待ち、矛盾、境界外のため、現行値として使えない | null。reasonsとblocking_rangesを返す |
| past_revision | get_referenceで過去の改訂を明示して指定した | 当時の値。現在の状態をcurrent_statusに分けて返す |
| none | 採用した値がない | null |

- 項目は `{state, reasons, blocking_ranges, computed}` とする。computedは、保存済み（stored）か動的（dynamic）かを示す。past_revisionだけは、current_statusと、存在すれば現行の参照IDも返す。
- unavailableの値を、直前の改訂、別の期間、別のノードの値で埋めない。過去の改訂が存在することと、その参照IDは示してよい。
- 一部の範囲だけが使えない期間統計は、統計設計2.7に従い、使える範囲から正確に計算できる場合だけ部分値を返す。このときstateはcurrent、completenessはpartialとし、使えない範囲をblocking_rangesに示す。範囲に矛盾があれば、completenessはmismatchとし、値を返さない。
- 停止中でも、影響を受けない保存済みの値はcurrentとして返し、停止の理由をissuesに示す。
- 正常な0件、未取得、算出不能、復元できない欠損、訂正できない欠損は、completenessとreasonsで区別する。取得元に残っていないために訂正できない範囲は `source_missing` を付け、再試行できるものと区別する。
- 理由コード `not_cross_checked`、`recomputation_pending`、`open_contradiction`、`boundary_changed` をadoptionに使う。

statusは、これに加えて、ノード別の最終報告（高、確定高、観測時刻）、採用境界、照合の状態、解消していない矛盾（種類、範囲、検出時刻、影響するデータ種別）、再計算待ちの件数と範囲、作業区分ごとの未処理と最後に処理した時刻を返す。

通常の詳細設計判断として正準整数文字列、既約有理数、UTC日時、共通応答形式を採用。実際のschema作成・検証は実装工程、基本設計変更・実機検証・試験は行わない。次は4-4。

## 4. STEP 4-4 参照ID・改訂・ページング・変更履歴（確定）

### 4.1 不変参照

保存設計4.4の正準符号化を使用する。公開IDは snr1.<kind>.<payload>.<digest> とする。kindは aggregate/event/chain/node/dynamic/comparison/voting の固定値、payloadは正準JSONのbase64url（paddingなし）、digestは領域識別子・codec版・kind・payloadの正準内容をSHA-256した64桁小文字hex。payloadは安定論理キー、定義版、採用改訂番号（動的はnull）、入力digest、内容digestを含む。論理キーは世代・指標・期間・確定区分・正規化条件、事実ではevent_id、観測ではnetworkと不変観測識別子、votingでは世代・結果の種類・対象（M13詳細設計6.3のsubject）。観測識別子は収集runのUUIDとscope/観測種別を用い、内部連番単独に依存しない。動的は正規化された単一結果要求と入力manifest digestを含む。比較は方式・両期間・比較契約版を含む。複数結果には行ごとにIDを付け、応答全体のIDを必須にしない。内容digestは値・静的品質・coverage・意味のある根拠を含み、評価時刻・動的鮮度・ページ位置を除く。欠損区間も入力manifestに含む。採用なしはIDなし。IDは認証・署名ではない。

get-referenceは形式・長さ・digest・正準性を検証し、固定検索で論理キーと改訂を解決し、保存内容と入力digestを照合する。保存済み旧改訂は現行headに置換せず返す。動的結果は保持された現行入力で同一manifestと内容を再現できる場合に限り返す（旧入力の探索や全改訂組合せ探索は初期非対応）。再現不能はtemporarily_unavailableではなくout_of_retention（削除確認時）またはnot_acquired（復元等で当該改訂不存在）、理由reference_unavailable/input_revision_unavailableを付す。形式不正はinvalid_input。旧定義を再計算する実装がなければunsupported_condition。保存済み旧結果は定義版を付して返す。現在の鮮度・取消状態は別欄で示し、当時の値・確定状態を改変しない。復元で同じ改訂番号に異なる内容が採用されてもdigest不一致により別IDとなる。参照時に永続化しない。ハッシュ衝突が確認された場合は失敗とし別内容を同一視しない。

### 4.2 通常ページング

offsetではなく安定キーによるkeyset方式。timeseriesは窓開始/実観測時刻、metric_id、世代系列、安定結果キーの昇順。events currentは根拠時刻（範囲事実は後端時刻、正確な発生時刻とはしない）、event_id昇順。明細は高さ、block hash、親index、内部index（親を先にする固定順）、metric_id。statusはnetwork、generation、data_kind、scope、区間開始、安定キー。各順序は完全順序とする。page={limit,returned,has_more,next_cursor}、件数は制御値整数、総件数は必須にしない。limit+1で継続判定し、上限で切った結果を全件と表示しない。

cursorは版付き正準JSONのbase64urlとSHA-256検査値、操作、正規化要求digest（page除外）、DB incarnation、対象データ版、最終キーを含む。不透明として扱い、任意SQLやパスに展開しない。検査値は認証ではない。通常ページは同一read transaction内のglobal data_revisionを固定し、次回に異なる場合はtemporarily_unavailable/cursor_staleで先頭から再取得を要求する。参照間でDB接続やsnapshotを保持しない。データ版は参照可能な内容/状態の変更と同一writer transactionで増加し、ログのみの変更では増加させない。鮮度は各呼出時点で評価し、ページ間で異なり得る。カーソルの要求不一致・形式不正はinvalid_input。復元incarnation不一致はcursor_reset_required。頻繁な更新で通常ページを完走できない場合は期間を縮小する。初期は長寿命snapshotやサーバー側セッションを設けない。

### 4.3 観測事実の差分

events mode=changesは採用改訂の追加順に返し、発生時刻順や壁時計順を使用しない。新規・訂正・確定化・取消をすべて含める。保存側event_revisionsに一意のchange_seq（正の単調増加INTEGER）を追加し、採用と同一transactionで割り当てる。同一入力再試行では増加しない。変更種別はcreated/corrected/finalized/revoked、複合変更は取消・確定化を優先し理由を付す。各改訂のreference_idとevent_id、revision、前改訂参照（存在時）、関係を返す。フィルターは不変のnetwork/generation/event_type/condition_id/versionのみ、finalityと発生期間はchangesで禁止し取消を取りこぼさない。初回は保存済み履歴の先頭から開始する。page.cursorに前回の走査済みchange_seqを指定し、同じ条件で継続する。各呼出で上限seqを固定し、対象外改訂も含め走査済み位置を進める（未走査の一致行を越えない）。has_more=falseでも継続cursorを返し、次回の新規改訂取得に利用できる。通常ページのglobal data_revisionによる失効は適用しない。変更履歴は無期限保持。seqは公開時に十進文字列。利用側は処理成功後にcursorを保存し、reference_idで冪等処理する。Reportに人格別既読を持たせない。

統計訂正はlatest/aggregate/timeseriesのreference_id・revision比較とget-referenceで追跡する。初期は全統計の変更フィードを追加しない。statusで再計算待ち・停止を確認できる。必要になった場合に独立した契約拡張とする。

### 4.4 復元と保存側引継ぎ

単一DBにreference_state（singleton, incarnation UUID, data_revision INTEGER, last_change_seq INTEGER）を追加。初期化時にincarnationを生成し、復元時は保守ゲート内で新UUIDに置換してから参照を再開する。復元候補の検証失敗で旧DBへ戻す場合も、公開済み状態を巻き戻した可能性があれば新incarnationとする。参照IDにはincarnationを含めず同一根拠の再参照を維持する。cursorには必須。復元後の旧cursorはtemporarily_unavailable/cursor_reset_required、利用側は条件を維持して履歴先頭から再同期し、保存済みreference_idで重複排除、失われた旧参照は明示的に未確認扱いとする。復元前に通知済みの事実が復元後に存在しないことだけで取消を生成しない。変更履歴の索引はevent_revisions(change_seq)一意、通常ページは保存設計6.4の索引を利用し、必要な安定キーの追加は実装時に固定クエリと照合する。seq/data_revisionの上限到達時は書込停止し暗黙に巻き戻さない。

通常の詳細設計判断として内容digest付き参照ID、keyset、更新時の通常cursor失効、事実のみの差分feed、復元incarnationを採用。通常ページは更新頻度によって再取得が必要となり、旧動的結果は再現できない場合がある。基本設計変更、実装、実機検証、試験は行わない。次は4-5。

## 5. STEP 4-5 エラー処理・処理上限・アクセス制御（確定）

### 5.1 終了コード

stdoutは通常操作につき単一JSON文書、stderrは安全な診断のみ。終了コードは次の固定対応とし、呼出側はJSONのoutcomeと併用する。

| exit | outcome |
| --- | --- |
| 0 | success / partial_result / no_matches |
| 2 | invalid_input / unknown_metric / unsupported_condition |
| 3 | out_of_retention / not_acquired |
| 4 | temporarily_unavailable |
| 5 | failed |

部分結果は利用可能な部分がある場合のみ。全体が予算超過で計算未完了ならtemporarily_unavailableとし、途中の総和を完成値として返さない。複数指標の定義/条件検証は処理前に行い、不正要求全体を拒否する。取得状態の違いによる部分結果は行別outcomeと不足範囲を付す。全行利用不能で理由が異なる場合は failed > temporarily_unavailable > not_acquired > out_of_retention の順で代表outcomeを選び全理由を残す。正常空集合はno_matches、定義されたゼロ値はsuccess。未定義比率はnullと品質理由。外部kill、起動失敗、stdout破損、契約不一致はアダプター側の実行失敗であり正常空結果としない。--help/--versionは通常JSON契約の例外。

### 5.2 初期上限

以下は初期運用値であり性能保証ではない。管理設定で安全側に調整可能、要求側は引き上げ不可。カタログ/statusに適用上限を公開する。既存の取得側予算とは独立。

| 項目 | 初期上限 |
| --- | --- |
| JSON要求 | UTF-8 64 KiB、深さ32 |
| 指標数 | 1要求8 |
| 参照ID/カーソル | 各16 KiB |
| 通常ページ | 既定100、最大500行 |
| 非ページ集計結果 | 最大8指標（内部構造も出力制限対象） |
| aggregate/compareの各期間 | 366日 |
| timeseries/events current/statusの明示期間 | 366日 |
| 取引明細に依存する任意条件/端数処理 | 明細走査対象期間31日（保持済み中間値だけの範囲は除く） |
| 時系列の要求窓数 | 10000（ページ単位の返却は上記） |
| 明細/集合等の内部処理 | 1要求100万入力要素、SQL走査は時間予算も適用 |
| JSON応答 | UTF-8 4 MiB |
| 参照処理 | 10秒、SQLite busy待機最大1秒かつ残予算以内 |
| 同時参照 | 2プロセス |

日次互換比較は既定の120日入力を許容し、中間値を優先する。期間制限はUTC経過時間で判定し、日次互換の暦日定義は変更しない。events changesは期間上限でなくchange_seq走査を1要求最大10000改訂に制限し、対象外行も走査予算に数える。status/list系の期間なしは概要のみ、詳細区間はページ化。全履歴の暗黙展開は禁止。明細処理期間は実際に明細が必要な部分の合計で判定し、明細走査を分割して制限を回避しない。集合の合成は厳密な値を維持し、上限時に近似へ切り替えない。大きな分布や根拠の内部構造も予算に含める。根拠は仕様で許容された要約と省略フラグのみ、値そのものを黙って切らない。

### 5.3 予算超過・再試行

要求の構造/型/期間/粒度/件数上限はDBアクセス前に可能な限り検証する。超過はinvalid_input（request_limit_exceeded）と適用上限を返す。実データ量で初めて判明する処理/応答超過はtemporarily_unavailable（query_budget_exceeded/response_limit_exceeded）と期間短縮等の機械可読な対処候補を返す。ページ型は完成行のみを出力し、応答上限前に区切って最後の走査済みキーを返す。単一行が収まらない場合は明示失敗し、飛ばさない。変更フィードの走査上限到達はhas_moreと継続cursorを返す。時間切れで安全な継続位置を確定できない場合は元cursorを維持する。予算は単調時計で測定し、SQLite progress handlerとPythonループの定期確認で中断、接続を閉じる。JSONは上限付きバッファで完成後に出力する。外部アダプターは15秒程度のプロセス期限とstdout/stderr上限を設定し、異常終了を検知する。厳密なOS資源隔離を保証するものではない。

理由コードの追加: request_limit_exceeded, query_budget_exceeded, response_limit_exceeded, reader_busy, maintenance_active, database_unavailable, cursor_stale, cursor_reset_required, reference_unavailable, input_revision_unavailable, contract_version_unsupported。既存取得理由とは名前衝突を避ける。issuesにretryableとaction（retry/restart_pagination/resync_changes/narrow_request/check_catalog/check_status/contact_admin/none）を付与可能。busy/保守は時間を置いて再試行、cursor_staleは先頭、resetは差分再同期、予算超過は同一要求の無限再試行を避ける。Reportは参照要求を自動再試行・外部調査へ転送しない。

### 5.4 アクセス境界

参照CLIは固定操作、許可リスト、型検証、パラメータ束縛SQLのみ。ユーザー入力をSQL識別子やシェルに連結しない。mode=ro、query_only、拡張ロード無効、固定DBパス、外部通信なし。管理入口は別console script、アダプターの許可リストに登録しない。環境変数や入力でDB/設定/接続先を任意指定させない。参照側には元DB資格情報を読み込ませない。設定・DB・バックアップ・ロックは所有者限定。参照プロセスは保守共有ゲートと2枠の非待機OSロックを取得し、満杯はreader_busy、保守中はmaintenance_active。終了時にOSがロックを解放する方式とし、収集writerの排他とは分離する。ロックファイルの存在だけで稼働判定しない。直接SQLite操作や任意シェルを持つ同一OSユーザーに対する強制隔離ではない。必要なら利用側で別権限・サンドボックスを設けるが初期必須としない。

出力・診断には認証情報、接続先設定、ファイルパス、例外trace、メッセージ本文/暗号文を含めない。観測由来文字列はデータとして扱い、命令実行しない。入力原文をエラーに反射しない。Nodewatchの公開観測項目と内部接続先設定は区別する。利用側のツール予算・呼出頻度・直接調査権限は利用側責務。

通常の詳細設計判断として終了コード、有限予算、2並列、固定SQL/読み取り専用境界を採用。上限は実測未実施の初期値であり、実装後の通常運用で必要に応じ調整する。基本設計変更、実装、実機検証、試験は行わない。次は4-6。

## 6. STEP 4-6 静的出力・外部連携・参照契約の確定

### 6.1 静的出力

主契約は参照CLI。静的出力は任意有効化の管理側機能とし、通常参照CLIにファイル書込み操作を追加しない。初期は無効。管理設定で登録した固定プロファイル（安全なID、network、generation選択、指標、条件、形式）に基づく最新状態の出力を対象とする。初期対象はlist_networks/list_metrics/status/latestの非ページ応答。任意履歴の一括ダンプ、公開サーバー、記事生成は対象外。実行は管理者の明示exportまたは有効化済み収集後処理とし、STEP 5で実行予算・設定を具体化する。元DBを問い合わせず、採用済みデータを共通参照処理で読む。通常参照と同じ上限・品質判定を適用する。複数出力は同一SQLite read transactionで評価し、評価時刻とdata_revisionを固定する。世代指定を省略したプロファイルは2.4/7と同じ未確認観測系列を出力でき、登録世代のないnetworkでも観測値を失わない。明示世代プロファイルには混入させない。JSONで系列種別・品質を明示し、CSVのgenerationは未確認時に空欄、理由はreasons_jsonに保持する。予算超過時は出力を中止し、収集済みコミットを巻き戻さない。

JSONは参照契約v1の完全な応答をそのまま保存する。CSVはlatestのスカラー値のみを初期対象とし、分布・明細を平坦化して意味を変えない。UTF-8、ヘッダーあり、RFC4180の引用規則、CRLF、BOMなし。列はcontract_version,network,generation,metric_id,definition_version,period_start,period_end,observed_at,filters_json,unit,value_type,value_integer,numerator,denominator,value_decimal,value_boolean,value_timestamp,revision,reference_id,acquisition,completeness,finality,requested_finality,freshness,source_freshness,outcome,reasons_json。値型に対応する列のみ使用し、nullは空欄、0は文字列0、boolはtrue/false。整数・有理数は正確な十進表現。近似値の精度契約はJSON側に従う。CSVには対応する完全JSONを必ず同梱し、coverage/evidence/最新試行/近似精度等はJSONを正本とする。CSVだけで完全な参照契約を再構成できるとはしない。自由文字列・外部ラベル・観測endpointをCSV列に含めない。表計算ソフトでの自動型変換を避けるため文字列としてインポートする旨を文書化する。CSVの文字列セルは数式解釈を誘発する先頭文字を許可しない（固定型の正準負数は数値として区別）。未対応値型を指定したCSVプロファイルは事前拒否する。

### 6.2 公開単位と鮮度

設定済み所有者限定ディレクトリの固定プロファイル配下に出力する。要求から任意パスを指定できない。出力一式は不変の世代ディレクトリとし、manifestにexport_format_version=1、contract_version、profile_id、export_id(UUID)、evaluated_at、DB incarnation/data_revision、正規化要求、ファイル名/サイズ/SHA-256、各outcomeを記録する。接続設定・秘密情報を含めない。一時ディレクトリに書き、同期・検証後に同一FSでrenameし、current.jsonポインターを一時ファイルから原子的に置換する。親ディレクトリ同期を行う。利用側はポインターを一度読み、その世代のmanifestとファイルを照合する。複数ファイルを個別に上書きしない。初期保持は直近2成功公開世代、現行は削除しない。旧世代の読取り中に整理された場合はcurrentから再試行する。静的出力はバックアップではない。

success/partial_result/no_matchesおよび正常に判定されたnot_acquired/out_of_retentionは状態を明示して公開可能。構造不正、予算超過、DB障害等は公開失敗として旧ポインターを維持し、管理履歴/安全なログに記録する。旧ファイルの評価時刻を更新しない。静的ファイルのfreshnessは評価時点の値であり、読取り時点の鮮度を保証しない。利用側はevaluated_atと観測時刻を確認し、最新状態はCLI status/latestを使用する。復元後は旧incarnationの出力を現行扱いしないよう保守中にcurrentを無効化し、再生成成功後に公開する。過去ファイルは当時の根拠として扱う。公開ディレクトリへの外部配信・アクセス権付与は管理者の責務。

### 6.3 外部連携

シノノメエンジンは別工程で操作別schemaを利用したツールアダプターを実装する。固定実行ファイルと許可操作の引数配列、stdin JSON、shellなし、期限・出力上限、終了コードと応答schemaの照合を使用する。契約版不一致は失敗とし暗黙変換しない。list_metricsで対応条件を確認し、必要な指標だけ取得する。記事・記憶には値、単位、期間、network/generation、定義版、品質、reference_idを関連付ける。events changesのカーソルは利用側で条件/ネットワーク別に保持し、処理完了後に進める。復元時は4.4に従う。Reportに人格別状態、通知、LLM推論、MCP、HTTPを必須化しない。直接調査は別権限の別ツールで行い、Report由来と区別する。

### 6.4 契約版と実装引継ぎ

初期CLI契約v1、参照ID形式snr1、静的出力形式v1、指標定義版・比較契約版は独立。互換性を壊す要求/応答変更は新契約版とし、既存版の意味を無断変更しない。カタログ追加は既存指標の意味を変えない範囲で行う。実装工程では操作別JSON Schema、指標カタログ、終了コード、固定SQLと索引、参照ID正準化、ページ順序、静的出力の対応を機械的に照合する。参照設計内の明細型ページング、変更フィードの継続、復元時のincarnation、保守ゲートを保存/運用設計へ引き継ぐ。全領域の整合レビューはSTEP 6で実施する。

STEP 4完了。通常の詳細設計判断として任意の管理側静的出力、スカラーCSVと完全JSON同梱、世代単位公開を採用。初期は無効、外部公開は自動化しない。基本設計変更、実装、実機検証、試験は行わない。次はSTEP 5。

## 7. STEP 6-3 参照継続契約の補足

世代省略は初回要求時のみ解決する。通常ページのcursorにはnetworkごとの解決済み系列集合（登録世代IDまたは世代未確認観測を示す内部タグ unverified_observation）を固定する。時点観測・statusの観測部分では未確認系列を含め、登録世代がない場合は未確認系列だけを固定できる。タグは世代IDではなく、オンチェーン統計・events changesには使用しない。継続要求は元のnetwork/条件/世代指定の有無と解決済み集合を照合し、同一要求ならcursorの集合に固定する。明示世代変更はinvalid_input。keysetの系列順はnetwork、登録世代（ID昇順）、未確認系列の順とし、NULLのSQL比較に依存しない。通常ページは4.2のdata_revision・incarnation検証を維持する。events changesは従来どおり単一登録世代へ固定し、未登録の場合はnot_acquired、cursorを発行しない。登録世代を必要とする他の操作も未登録ならnot_acquired。現行世代切替で旧feedを暗黙に切り替えない。応答の正規化要求は元の世代指定と区別できる解決済み系列集合（network、generation: IDまたはnull、系列種別）を明示する。利用側はnetwork/世代または未確認系列/条件別にcursorを保存する。復元後は通常ページを先頭から、変更feedは元の登録世代で再同期する。
参照可能な管理状態、保持可否、採用版、pending、設定適用、観測試行等の変更はdata_revisionを更新する。単なる壁時計経過・診断ログは更新しない。保守中の参照はtemporarily_unavailable/maintenance_active、破損で安全な読取り不能ならfailed/database_unavailable。外部停止マーカーがある場合は安全に読める既存結果と停止理由を区別し、正常稼働と表示しない。参照はマーカー解除・修復を行わない。

## 8. STEP 6-4 実装範囲の限定

参照処理は固定操作・指標カタログ・許可条件による分岐と共通の型/品質/集計処理で実現する。汎用クエリ言語、動的プラグイン、任意式評価、サーバー側セッション、全統計の変更feedを設けない。静的出力は既存参照処理を再利用し、別の集計実装を持たない。保存済み採用結果と動的結果の参照ID契約は維持する。

## 9. M13の参照（Voting・Finalization健全性）

### 9.1 操作

参照契約6章の論理機能を、次の専用固定操作で提供する。いずれも保存済みの結果だけを読み、取得、再計算、シナリオの登録・実行を行わない。

| CLI名 / 論理操作 | 必須 | 任意 | 返す内容 |
| --- | --- | --- | --- |
| voting-accounts / voting_accounts | network | generation, address, epoch, observed_start, observed_end, key_basis, page | 台帳、鍵、鍵期限、ノード対応、初回・最終の観測、資格の履歴 |
| voting-epoch / voting_epoch | network | generation, epoch, address, basis, scenario_id, scenario_version, page | 参照高、W、T、有資格数、網羅性、アカウント別の資格・重み、復元の根拠 |
| voting-proofs / voting_proofs | network | generation, epoch, point, stage, target, address, page | Proofの観測、4指標、証拠の状態、アカウント別の収録・鍵対応 |
| voting-evaluations / voting_evaluations | network | generation, epoch, epoch_start, epoch_end, evaluated_start, evaluated_end, stage, scenario_id, scenario_version, basis, page | A・N・U、上下限、余力、不足、区分、仮定、分類の根拠 |

- epochは正のU32。省略時は、各操作の最新の対象Epochを選び、`resolved_epoch` と、選んだ理由（active_round_epoch、最後に採用したEpoch）を返す。現在Epochの採用値がない場合に、直前のEpochの値を現在の値として返さない。直前の採用Epochは `last_adopted_epoch` に番号と参照IDだけを示す。
- basisは `adopted`（既定）または `projected`。projectedではscenario_idを必須とする。key_basisは `voting_set` または `latest_registered`（既定）。
- scenario_versionを省略すると、有効な最新版を選んで版を返す。未登録のシナリオは `unsupported_condition` とする。
- stageは `prevote` / `precommit`、targetは `{height, hash}`、または既定の `finalized_block`。
- epoch_startとepoch_endは対で指定する。両端を含む。

### 9.2 応答

3.4の共通形式を使い、dataは `{results: [...], resolved_epoch, collection}` とする。各行は次を持つ。

| 項目 | 内容 |
| --- | --- |
| subject | network、generation、対象Epoch、Point、段階、投票対象、アドレスのうち該当するもの |
| times | 評価対象時点、評価の実行時刻、入力の観測時刻。不明はnull |
| applied | 参照高・hash、h+Iの高さ・hash、network設定版、finalization設定版、シナリオIDと版、指標定義版 |
| metrics | 指標ID、定義版、単位、値、quality、adoptionの列 |
| proof_state | 9.3の5項目 |
| coverage_check | (a)・(b)それぞれの状態、件数差、残高差、調べた高さの範囲 |
| evaluation | 区分と理由。仮定は、登録した固定項目をそのまま返す |
| restoration | 直接取得か復元か、起点の由来・高さ・hash、対象高・hash、復元区間、確定状態、明細の根拠の種別、保証の識別子、不足理由、パッケージの4つの版 |
| evidence、reference_id、revision | 3.4・4章と同じ |

- 重み・余力・不足は符号付きを含む正準十進文字列とし、単位atomic_unitとharvesting mosaicのIDを付ける。W・Tが不明なら、依存するすべての値をnullとする。0で返さない。
- 件数と重みのqualityは別々に付ける。`signature_verified_key_matched` の2指標は、常にカタログと応答に載せ、値をnull、署名検証を `not_performed` とする。
- `proof_recorded_key_matched` の2指標には、`source_trusted=true` と署名検証の状態を付ける。
- 復元の根拠が利用者の保証を含む場合は `includes_asserted` とし、検査済みと表示しない。
- collectionは、有効化の時刻・高・Epoch、最初の成功、取得可能な範囲、最終成功、最終試行、欠損の範囲と理由を返す。データ元は種類とnode_refだけで示す。
- 鮮度、収集の欠損、未収録、鍵対応の不明、ノードの消失は、別の項目で返す。最後に成功した観測を、現在確認済みの状態として返さない。

### 9.3 証拠の状態

| 項目 | 値 |
| --- | --- |
| proof_acquisition | acquired、not_acquired、failed、source_unavailable、confirmed_absent、existence_unknown |
| proof_structure | consistent、invalid、unverified |
| inclusion | recorded、not_recorded、undetermined、not_applicable |
| key_match | confirmed、unknown（理由付き）、unconfirmed |
| signature_verification | not_performed、succeeded、unavailable_insufficient、unavailable_unsupported、failed |

意味と条件はM13詳細設計4章に従う。not_recordedには、不投票を意味しないことをlimitationsで示す。inclusionのnot_applicableは、対象Epochに適用鍵がないアカウントだけに使う。

### 9.4 既存操作との接続

| 操作 | M13の扱い |
| --- | --- |
| list_metrics | M13詳細設計8章の全指標。4つの固定IDは参照契約6.1のIDと定義版1を変えずに載せる。M13の無期限の保持が、取引明細の120日保証と別であることを示す |
| events | M13詳細設計5.6の種別を加える。改訂・変更順・cursorは既存と同じ |
| get_reference | kind=votingの改訂を返す。旧定義版・旧パッケージ版の結果は、当時の版を付けて返す |
| status | M13の有効・無効、有効化の記録、Epochごとの作業状態、欠損、停止理由、最終成功 |
| 静的出力 | 初期対象に含めない |

### 9.5 上限・順序・エラー

- ページ、処理時間、応答の大きさ、同時実行数は5章と同じとする。epoch_startからepoch_endまでは最大400 Epoch、観測期間は最大366日とする。
- 順序は、Epochの降順、Point、段階、投票対象、アドレス、評価対象時点、シナリオ、改訂の昇順とし、cursorは4.2と同じ条件で失効する。
- 終了コードとoutcomeは5.1に従う。数値評価ができないだけの場合は、理由と鍵期限等の利用可能な部分を付けて `partial_result` とする。M13が無効で保存済みの結果もなければ `not_acquired`、保守中は `temporarily_unavailable` とする。
- 秘密鍵、ノードの接続先・内部ファイル、管理者が登録した根拠の原文は返さない。根拠は識別子で示す。

## 10. 検証条件（改訂分）

| 条件 | 期待結果 |
| --- | --- |
| 値があり、依存範囲が再計算待ち・矛盾・境界外 | stateがunavailable、値がnullで、旧値を現行値として返さない |
| 同じ旧改訂を参照IDで指定 | 当時の値と根拠を返し、現在の状態を別に示す |
| 読取り中に採用・矛盾の登録・解消が起きる | 1応答の中の値、adoption、coverageが、同じ時点の状態になる |
| 影響のない範囲の停止・矛盾 | 値はcurrentのまま |
| 参照操作の前後 | DBの内容が変わらず、外部通信・収集・再計算が起きない |
| node_ref・根拠・エラーの出力 | 接続先、認証情報、内部パスを含まない |
| M13の値が不明（網羅性未確認、設定未登録、W=0） | W・T・余力がnullで、0にならない |
| 現在Epochが未採用で、直前のEpochが採用済み | 現在Epochは採用値なしとし、直前のEpochは番号と参照IDだけを示す |
| 4つの固定ID | カタログのID・定義版が参照契約6.1と一致し、署名検証の2指標がnullと未実施を返す |
| 証拠の5項目の全組合せ | 一つの値にまとめず、M13詳細設計4章の条件と一致する |
| 9操作への既存の要求 | adoptionなど追加した項目を除き、要求・意味・終了コードが前版と同じ |

## 11. 変更記録

| 日付 | 内容 |
| --- | --- |
| 2026-12-02 | 初版の確定 |
| 2026-12-11 | 世代未確認の観測の扱い（1.2、2.4、6.1、7）を補正 |
| 2026-12-29 | 再確定した参照契約3.2・6に合わせて改訂。現行採用状態（3.6）、照合とノード別観測の根拠（3.5）、M13の操作・応答・証拠状態（9章）、検証条件（10章）を追加。CLI契約v1は未公開のため、版を上げずに応答へ項目を加える。既存9操作、5軸、参照ID形式、上限は変えていない |
