# 参照詳細設計

- 状態: 策定中（2026-12-02）
- 正本: [参照契約](../basic-design/reference-contract.md)、[基本設計](../basic-design/basic-design.md)
- 依存: [取得](01-acquisition.md)、[統計](02-statistics.md)、[保存](03-storage.md)

| STEP | 項目 | 状態 |
| --- | --- | --- |
| 4-1 | CLI構成・操作体系 | 確定 |
| 4-2 | 指標カタログ・検索条件・対応範囲 | 確定 |
| 4-3 | 入出力JSON Schema・数値型・品質情報 | 未着手 |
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
