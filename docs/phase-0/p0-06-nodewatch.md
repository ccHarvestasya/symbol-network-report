# P0-06 — NodeWatch API調査

- 状態: 両ネットワークの主要API調査完了 / 全ロール網羅性・識別・鮮度の制約を保持してP0-07へ移行
- 基本設計: [basic-design.md](../basic-design.md) 3-4、10-1
- 前段: [P0-05](p0-05-period-finalization.md) Testnet主要期間境界確認済み。NodeWatch調査は独立。

## 1. P0-06-1 OpenAPI定義の実取得

基本設計の候補はMainnet `https://nodewatch.symbol.tools/api`、Testnet `https://nodewatch.symbol.tools/testnet/api`。公開資料 [2025年9月の開発報告](https://symbol-community.com/ja/news/326) は両ネットワークへの展開を説明し、[NodeWatch OpenAPIクライアント作成](https://nem-symbol-commons.github.io/docs/references/nodewatch-openapi) は定義のURLを示す。今回の調査環境のWeb取得ではOpenAPI画面およびYAML本体を直接取得できなかった。サービス自体の障害とは断定しない。実稼働契約は未確認。

運用ホストから公式公開YAMLを1回だけ取得し、仕様の版・SHA-256・パス候補を確認する。TLS検証有効、リダイレクトなし、接続5秒・全体30秒・最大2 MiB。個別ノードへのアクセス、SDK生成、追加パッケージの導入、NodeWatchへの書込は行わない。ファイルはmktempで作る一時ディレクトリに保存し、表示後に削除する。

```bash
(
    set -eu
    tmp=$(mktemp -d)
    trap 'rm -f "$tmp/openapi.yaml"; rmdir "$tmp"' EXIT
    curl --fail --silent --show-error \
        --proto '=https' --connect-timeout 5 --max-time 30 \
        --max-filesize 2097152 \
        'https://nodewatch.symbol.tools/static/openapi/openapi.yaml' \
        -o "$tmp/openapi.yaml"
    echo '=== OpenAPI SHA-256 ==='
    sha256sum "$tmp/openapi.yaml" | cut -d' ' -f1
    echo '=== Header ==='
    head -n 25 "$tmp/openapi.yaml"
    echo '=== Path candidates ==='
    grep -nE '^[[:space:]]{1,8}["'\''"]?/[^[:space:]]*' "$tmp/openapi.yaml" | head -n 100
)
```

これはYAMLの概要確認用であり、grep結果だけからパラメーター・参照スキーマ・完全性を確定しない。取得できない場合はHTTPエラー等を記録し、無断で他サービスへ切り替えない。パスが判明した後に該当操作のparameters、responses、参照schemasを確認する。定義本体を保存・共有する場合は公開API仕様として扱い、取得時刻とハッシュを記録する。

## 2. P0-06-2以降（契約確認後）

- 両ネットワークの同じ仕様かどうか、servers/path、全ロール一覧API、既定フィルター・件数上限・ページング・totalの意味を確認。ランダム/SSL限定の接続先選択用APIを全一覧に流用しない。
- Mainnet/Testnet別に固定HTTPS GETで限定取得し、応答構造・件数、識別子/ロール/バージョン/Height/時刻の実型、欠損、重複を確認。実データを全文公開せず、集計と構造のみ記録する。
- 完全一覧の根拠と取得スコープが確立した場合だけcomplete。更新頻度・鮮度・時刻の意味は複数の時点の観測等で確認する。last seenの欠損を現在時刻で補完しない。
- 失敗時は補助観測の品質を隔離し、オンチェーン統計の取得を止めない。NodeWatchの観測範囲をネットワーク全体と同一視しない。個別ノードへ補完アクセスしない。

## 3. P0-06-1 実取得結果（2026-11-28）

運用者提供の取得結果。公式公開YAMLの取得に成功。OpenAPI=3.0.3、info.version=1.0.0、SHA-256=`1d4f07516b49ed13ae951358b82a0c56515420fc6b4f051c1d105936c1dbbfb4`。serversにはMainnet `https://nodewatch.symbol.tools`、Testnet `https://nodewatch.symbol.tools/testnet` が記載され、pathsは /api から始まる。基本設計のベースURL候補と整合する。

| Symbol path | 用途候補 |
|---|---|
| /api/symbol/nodes/api | APIロール一覧 |
| /api/symbol/nodes/peer | Peerロール一覧 |
| /api/symbol/nodes/mainPublicKey/{main_public_key} | Main Public Keyによる検索 |
| /api/symbol/nodes/nodePublicKey/{node_public_key} | Node Public Keyによる検索 |
| /api/symbol/height | Height情報 |
| /api/symbol/nodes/count | ノード数情報 |

NEMの3操作も定義に存在するがReportの初期対象外。今回表示されたpathsにはSymbol全ロール専用一覧はない。API/Peerの統合で全一覧を取得できるかは未確認。countの定義も未確認。パラメーター・既定値・抽出条件・レスポンス・識別子を確認するまで全件性を主張しない。Main/Public Keyのどちらが適切かも現段階では未確定。

## 4. P0-06-2 Symbol操作・参照スキーマの取得

同じ公開YAMLを再取得し、ハッシュとSymbol操作以降の内容を表示する。定義本文は公開資料でありノード実データではない。依存するcomponents等を含めて確認する。YAMLが変更された場合は別版として扱う。ローカルに一時保存するだけで依存パッケージ導入なし。

```bash
(
    set -eu
    tmp=$(mktemp -d)
    trap 'rm -f "$tmp/openapi.yaml"; rmdir "$tmp"' EXIT
    curl --fail --silent --show-error \
        --proto '=https' --connect-timeout 5 --max-time 30 \
        --max-filesize 2097152 \
        'https://nodewatch.symbol.tools/static/openapi/openapi.yaml' \
        -o "$tmp/openapi.yaml"
    sha256sum "$tmp/openapi.yaml"
    echo '=== Symbol paths and schemas ==='
    sed -n '/^  \/api\/symbol\/nodes\/api:/,$p' "$tmp/openapi.yaml"
)
```

公開仕様のparameters、responses、参照schemas等を確認後、文書化された全一覧取得条件があれば使用し、なければcountの対象範囲と一覧サンプルの扱いを分ける。未知のlimit等を勝手に指定したり、多数のランダム抽出を繰り返したりしない。NodeWatchの実API応答、ロールの網羅性、更新頻度は未確認。基本設計は変更しない。

## 5. P0-06-2 OpenAPI詳細の確認結果（2026-11-28）

運用者提供のYAML抜粋。SHA-256はP0-06-1と同一。OpenAPI上の契約は以下。

- nodes/api: API-onlyノード一覧、nodes/peer: Peerノード一覧。両者ともNode配列、only_ssl（boolean、既定false）、limit（整数、最小0、既定0、0は全件）、order（任意、randomのみ列挙）の指定が可能。ページング・最大件数は定義に明記されない。統計取得はonly_ssl=false、limit=0、order省略とする。全ロール専用APIは表示された定義になく、両一覧の和集合でVoting-onlyなどを含められるかは実応答/提供元の根拠待ち。
- Node必須はmainPublicKey、endpoint、name、version、height、finalizedHeight、balance。mainPublicKeyは64桁16進。nodePublicKeyは64桁16進、任意・null可。endpointはURI、versionは文字列、height/finalizedHeightは整数int64かつ1以上、balanceは非負number(double)。残高は初期集計対象外。
- 任意項目はnodePublicKey、finalizedEpoch、finalizedHash（null可）、finalizedPoint、isHealthy（null可）、isSslEnabled（null可）、restVersion（null可）、geoLocation、roles。rolesは任意でinteger、1=Peer、2=API、4=Votingのビット和。組み合わせ別件数と機能別件数を分離する。Votingロールは投票実績ではない。未知ビット・欠損は明示する。
- Nodeのネットワーク識別子・最終観測日時は定義にない。取得元URL別にネットワークを分離するが、チェーン識別値がない場合は取得元が表明するネットワークとして扱う。取得UTC時刻とノード観測時刻を混同しない。geoLocationは都市/国/地域/ISP/推定座標等、初期対象外。
- mainPublicKey、nodePublicKeyの個別検索はそれぞれ64桁16進キー指定、200/400/404。ノードへの個別アクセスや全件補完のための個別検索は行わない。
- height: height/finalizedHeightを持つHeightInfo。説明は既知ノード値の中央値。ローカルの確定Heightやチェーン正当性の判定に置き換えない。
- nodes/count: 日付（date）とvaluesを持つ時系列配列。total必須、キー1〜7はロール組み合わせ別の排他的件数、任意。日付のタイムゾーン、記録時刻、過去の集計条件、更新頻度・保持期間、欠損キーの意味は未定義。欠損を0と補完しない。既存履歴を取り込める候補として調査し、リアルタイム一覧とは別のデータ系列にする。今日の最新時系列値と現在の一覧の一致を必須にしない。

ノード識別はmainPublicKeyとnodePublicKeyの重複・相互対応・endpointの重複を実測してから判断する。mainPublicKeyはアカウント識別であり、単独でノードインスタンスの一意性を保証しない。nodePublicKeyのnull時の自動同一視はしない。

## 6. P0-06-3 両ネットワークの実応答調査

[inspect_nodewatch.py](../../tools/phase0/inspect_nodewatch.py)（コミット `0b0f25bbc5f3d07a8ac4cbdba592de3ab1851834`）を使用。標準Pythonのみ、TLS検証あり、プロキシ/リダイレクトなし、GETのみ。Mainnet/TestnetそれぞれAPI-only一覧、Peer一覧、height、countを各1回、計8リクエスト。各socket timeout15秒、応答上限16 MiB（暫定調査ガード）、外部timeout180秒。自動再試行・ランダム抽出・個別ノードアクセスなし。

出力は応答状態・取得UTC時刻・応答SHA-256・HTTP Date/Last-Modified/Age、一覧件数とフィールド型/欠損・主要フィールドの基本検査、roles/版分布、キー・endpointの重複/相互対応の集計、両一覧間の共通キー数、時系列の端点・日付重複/欠損・ロール別キー出現/総数整合、末尾3記録。実ノードの公開鍵・endpoint・name・balance・地域等の個別値を出力しない。異なる時点での観測を単一の原子的スナップショットとみなさない。

```bash
git pull --ff-only
timeout 180s python3 tools/phase0/inspect_nodewatch.py
```

ツールは診断用であり、OpenAPI全項目の完全な型検証や全件性判定を実装していない。result=observations_onlyは合格・completeを意味しない。鮮度はHTTPヘッダや応答ハッシュのみから断定しない。実機未検証。NodeWatchの網羅性・識別仕様・更新頻度・過去履歴採否は結果確認後に判断する。基本設計は変更しない。

## 7. P0-06-3 初回実応答（2026-11-28 10:35 UTC）

運用者提供結果。8 GET全てHTTP 200。約3秒で取得完了。result=observations_onlyでありcompleteではない。

| 項目 | Mainnet | Testnet |
|---|---:|---:|
| API-only一覧 | 0 | 0 |
| Peer一覧 | 196 | 12 |
| role=1 / 2 / 3 / 4 / 5 / 6 / 7（両一覧の観測行数） | 7 / 0 / 162 / 0 / 5 / 0 / 22 | 0 / 0 / 6 / 0 / 0 / 0 / 6 |
| Peer / API / Votingビット別行数 | 196 / 184 / 27 | 12 / 12 / 6 |
| mainPublicKeyの有効ユニーク数 | 196 | 12 |
| nodePublicKeyの有効ユニーク数 | 185 | 12 |
| nodePublicKeyなし | 9 | 0 |
| nodePublicKey重複グループ | 1 | 0 |
| 非空endpointのユニーク数 | 175 | 10 |
| 中央値Height | 5991843 | 3931123 |
| 中央値Finalized Height | 5991824 | 3931100 |
| nodes/count時系列 | 空配列 | 空配列 |

両一覧ともlimit=0、only_ssl=false、order省略。API-onlyは空配列で、両一覧の共通キー数は0だが空の側との比較のため重複排除方式の実証にはならない。Peer一覧にAPIビット保有者が含まれる。Voting-onlyや未収集ノードの網羅性は未確認。

Mainnet Catapult版分布は1.0.3.11=182、1.0.3.10=4、1.0.3.9=10。REST版は2.5.2=175、2.5.1=11、欠損等=10（型観測はnull10）。Testnet Catapult1.0.3.11=12、REST2.5.2=12。いずれも観測行ベースで物理ノード数・実稼働の独立証明ではない。

Mainnetではheightの正整数条件違反1、finalizedHeightの正整数条件違反1、finalizedAboveHeight1。異常が同じ行に重なるかは初回集計からは不明。全必須項目は型として存在するがcoreFieldsValid=false。isHealthy null13、isSslEnabled null10、restVersion null10、finalizedHash null1。geoLocationは両ネット全件null（OpenAPIではnull許容が明記されない）。両ネットでnetworkIdentifier/lastSeen/lastUpdated/timestampは全件欠如。endpointは全件文字列だが非空数はMainnet175、Testnet10。重複非空endpoint群0であり、空文字列はそれぞれ21/2行と推定できる。空endpointは欠損として扱う。実URI型・値の詳細を追加確認する。

MainnetのnodePublicKeyは187行に存在、185ユニーク、重複群1で複数mainPublicKey・複数endpointと対応。重複群の行数は3と推定できるが対応の詳細は初回結果だけで断定しない。nodePublicKey単独の重複排除は不適切。全mainPublicKeyが一意であっても物理ノード一意性を保証しない。[Symbolネットワーク設定資料](https://docs.symboltest.net/en/devbook/reference/config/network-properties/) にnodeEqualityStrategyという設定が存在し、プロトコル接続同一性とNodeWatch集計レコード同一性は別概念として扱う。NodeWatch提供元の内部集計キーは未確認。

HTTP Dateは取得時刻近傍、Last-Modified/Ageは全応答なし。データ自体の観測日時は不明。時系列空配列は観測履歴なし（unavailable）であってノード数0ではない。API-only空配列も単独では完全性の証明にならない。現在一覧から過去時系列を復元しない。

### 暫定の技術判断

- 集計単位をNodeWatch観測レコードと明示し、mainPublicKeyの正規化値で識別品質を検査する。現段階でmainPublicKeyを物理ノードIDと確定しない。完全同一レコードの重複と、キー共有による冗長構成候補、説明できない属性矛盾を分ける（10節の運用者補足を優先）。異なるmainPublicKeyの行をnodePublicKey一致だけで削除しない。欠損/矛盾を理由付きで保持し、物理ノード一意数は根拠不足ならunavailable。
- 全一覧の条件、対象ロール、鮮度を証明できない場合にcompleteを付与しない。観測行数、版/ロール分布は母集団を明示した診断値。実際の統計では依存指標別にinvalid/partial/unavailableを区別し、異常Heightを0に補正したり中央値に混入させない。異常Heightは識別・版・ロールと別に検証する。
- NodeWatchはオンチェーン取得から独立。時系列の利用可否と観測周期は追加結果に応じる。今回の1回の取得から更新頻度を推定しない。基本設計変更はなし。

## 8. P0-06-4 追加実応答・品質診断

コミット `af1e27354545a31c914285364b5c443708669765` で、同一の8 GETの範囲内でheight/finalizedHeightの0・負値・その他の異常と同一行での重なり、ロール別endpoint（空/HTTP/HTTPS/その他）、任意フィールド値の基本検査、公開鍵重複群のサイズを集計する。--compactは既出のフィールド型表のみ省略する。個別ノードの値は出力しない。追加診断は実機未検証。

```bash
git pull --ff-only
timeout 180s python3 tools/phase0/inspect_nodewatch.py --compact
```

異なる観測時刻の初回結果と比較する。HTTPヘッダ・応答SHA-256・中央値Height・件数などを記録し、内容の変化があっても観測間隔を正確な提供元更新周期とみなさない。応答順だけでもSHA-256が変化するため、ハッシュの変化のみでデータ更新を断定しない。更新頻度・鮮度の上限や時系列保持状況は追加の時点観測または提供元根拠が必要。現時点で定期観測周期は確定しない。観測時刻は実行ログを使用し、取得元の時刻とは区別する。

この追加検証で解決できない内部識別・網羅性・鮮度はP0-08の残課題とし、観測レコード単位の診断値と全ノード確定統計を明確に分離する。時系列の空配列は欠測として保持し、過去値を捏造しない。基本設計の高優先指標の正式採否はP0-08で判定する。NodeWatch取得結果の不足でオンチェーン検証は停止しない。

## 9. P0-06-4 追加実機結果（2026-11-28 10:38 UTC）

初回開始10:35:25.402583 UTC、2回目10:38:02.008290 UTC（差156.606秒）。両回全8 GETがHTTP 200。2回目の全体経過は約3.99秒。両ネットでAPI-only=0、Peer件数・role分布・版分布・識別集計は初回と同一。Peer応答ハッシュは変化したが応答順だけの変化もあり得る。中央値heightはMainnet 5991843→5991849、Testnet 3931123→3931128。中央値finalizedHeightはMainnet 5991824→5991824、Testnet 3931100→3931112。少なくともheight応答の値は異時点で変化した。個別行の観測時刻、最大データ年齢、正確な更新周期は不明。HTTP Dateは取得付近、Last-Modified/Ageなし。時系列は両回・両ネットで空配列。

Mainnetの異常行は2件: heightZero+finalizedHeightZeroが1、finalizedAboveHeightが1。finalizedEpoch/Pointの値域違反も各1（Height異常との重なりは未確認）。nodePublicKey重複群は1群3行、欠損9。mainPublicKeyは196行すべて一意、Testnetは12行すべて一意。nodePublicKeyを使った一律重複排除は採用しない。

| network / roles | HTTP endpoint | HTTPS endpoint | 空 |
|---|---:|---:|---:|
| Mainnet 1 | 5 | 2 | 0 |
| Mainnet 3 | 11 | 131 | 20 |
| Mainnet 5 | 4 | 1 | 0 |
| Mainnet 7 | 5 | 16 | 1 |
| Testnet 3 | 0 | 4 | 2 |
| Testnet 7 | 1 | 5 | 0 |

合計Mainnet HTTP25/HTTPS150/空21、Testnet HTTP1/HTTPS9/空2。URIスキームはisSslEnabledやAPIロールと同義ではない。rolesによる分類を使用する。任意フィールド異常の記録は診断範囲に限定する。

### 主要調査の判定と後続条件

- 取得契約は2一覧のGET、only_ssl=false、limit=0、order省略で採用候補とする。ノード数はNodeWatchの観測レコード数としてのみ扱い、全ネットワーク・物理ノード数とは区別する。mainPublicKeyをネットワーク/観測系列内のアカウント別グルーピングに使用する。レコード識別には単独使用せず、共有キーと真正の属性矛盾を区別する（10節参照）。異なるmainPublicKeyをnodePublicKey一致だけで結合しない。提供元の内部識別と全ロール網羅性は残課題。
- Mainnetは構造上取得できたがHeight等に異常があるため部分品質。Testnetも網羅性と鮮度が未確認であり、全ノードのcompleteとはしない。指標ごとに母数・有効数・欠損理由を保存し、異常値をゼロで補完しない。中央値height APIは提供元の参考値であり、自前の確定ゲートには使用しない。
- 過去ノード数系列は現時点でunavailable。定期バッチで取得した観測値を独立系列に蓄積する。初期観測周期30分を暫定候補とし、オンチェーン周期とは独立設定。更新頻度や制限の確定根拠ではなく、実装後に提供元の根拠と複数時点の観測で検証する。毎回countを取得する必要性はなく、その取り込み方法は別途検討。実際のタイマーはまだ開始しない。
- 鮮度不明をstale（閾値超過を確認）と混同しない。取得時刻と元データの観測時刻を分離し、完全性・鮮度を確認できない場合は理由付きpartial/unavailableとする。高優先指標を削除する決定ではない。P0-08で残課題と採否を整理する。
- P0-06の主要なAPI調査（契約・両ネット実応答・診断）を完了し、独立のP0-07へ進む。基本設計変更なし。実際の更新頻度、全ロール網羅性、内部識別仕様、時系列保持、完全なバリデーションは未確認。

## 10. 運用者補足 — 公開鍵共有と冗長化（2026-11-28）

運用者から、Node Public Keyの共有は1台が停止しても残りのノードでハーベストできるようにする冗長化構成で用いられること、Main Public Keyの共有も冗長構成で行われること、異なるIPで同一Main Public Keyを使う場合は他ノードから接続拒否されるリスクに注意する必要があるとの説明を受けた。これは運用知見として記録する。個別の観測対象が実際に冗長化されているか、接続拒否が発生したか、対象版の具体的な接続判定条件までは独立検証していない。SymbolのnodeEqualityStrategy等の接続同一性とNodeWatchのレコード識別は別概念である。

### 技術判断（7〜9節の識別・品質判断を補足・修正）

- nodePublicKey/mainPublicKey共有はそれ自体を異常・invalid・除外理由としない。冗長構成候補のグループとして記録し、完全同一観測レコードの重複排除、実データの型/値域違反、説明不能な矛盾と区別する。
- 観測行数、ユニークMain Public Key数、ユニークNode Public Key数、キー欠損数、共有グループ数とグループ内行数は独立した診断値として扱う。公開鍵単独を物理ノードや観測レコードの一意IDとしない。異なるendpointの行を同一キーだけで結合しない。完全同一の観測内容についても取得元・観測範囲・時点を保持し、単なる類似を重複とみなさない。
- Main Public Keyが同一で異なるIPを使用する構成は接続競合/拒否リスクの注意候補とする。異なるendpointのホスト名・ポートだけで異なるIPと断定しない。APIにIPの明示情報がなければ確認不能とし、追加DNS解決・個別ノード接続等は行わない。実際の接続拒否や意図的な不正は推定しない。
- Mainnetの観測結果ではMain Public Key共有群0、Node Public Key共有群1（3行）、欠損9行。共有群は冗長化候補であり実構成の確定ではない。独立したHeight異常2行などは従来どおり指標ごとに品質判定する。
- ハーベスト主体・アカウント別集中度はオンチェーンの該当主体定義に従い、NodeWatchの観測行数や共有キー数をハーベスト主体数の代用にしない。運用構成の診断とオンチェーン実績は別系列とする。

既定のノード一覧取得元、個別アクセス禁止、集計品質、公開範囲に変更なし。P0-08でレコード同一性・指標の正式採否を整理する。P0-07の調査は継続する。
