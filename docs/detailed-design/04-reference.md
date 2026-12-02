# 参照詳細設計

- 状態: 策定中（2026-12-02）
- 正本: [参照契約](../basic-design/reference-contract.md)、[基本設計](../basic-design/basic-design.md)
- 依存: [取得](01-acquisition.md)、[統計](02-statistics.md)、[保存](03-storage.md)

| STEP | 項目 | 状態 |
| --- | --- | --- |
| 4-1 | CLI構成・操作体系 | 確定 |
| 4-2 | 指標カタログ・検索条件・対応範囲 | 未着手 |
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
