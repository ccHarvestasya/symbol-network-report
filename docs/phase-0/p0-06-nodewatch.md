# P0-06 — NodeWatch API調査

- 状態: OpenAPIの全件取得条件・Node/時系列スキーマ確認済み / 両ネットワークの実応答待ち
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
