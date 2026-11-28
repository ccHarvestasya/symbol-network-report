# P0-06 — NodeWatch API調査

- 状態: OpenAPI 3.0.3 / API 1.0.0 実取得済み・Symbol操作定義確認待ち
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
