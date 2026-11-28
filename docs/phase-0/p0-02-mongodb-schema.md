# P0-02 — MongoDB実スキーマ・インデックス調査

- 状態: メタデータ確認手順確定・実機結果待ち
- 前提: [基本設計](../basic-design.md) 3-2、3-6、10-1、[P0-01](p0-01-environment.md)
- Testnetから開始。Mainnetは独立して検証する。

## 1. 接続・DB一覧

認証なしのTestnetは承認済みB案に従い、同一ノードホストのloopbackへ固定の読取操作で接続する。ホストにmongoshがあれば、運用者確認済みのローカルポートを用いる。

```bash
timeout 30s mongosh --norc --quiet 'mongodb://127.0.0.1:27018/?directConnection=true&serverSelectionTimeoutMS=5000&connectTimeoutMS=5000&socketTimeoutMS=10000' --eval '
const a = db.getSiblingDB("admin");
printjson(a.runCommand({ping: 1}));
const r = a.runCommand({listDatabases: 1, nameOnly: true, maxTimeMS: 5000});
if (!r.ok) throw Error("listDatabases failed");
printjson(r.databases.map(x => x.name));
'
```

ホストにmongoshがない場合は既存のDocker操作権限を持つ運用者のみ、MongoDBコンテナ内部のmongoshとloopbackの27017で同じ確認を行える。コンテナ名は運用者がローカルで設定する。

```bash
timeout 30s docker exec "$MONGO_CONTAINER" mongosh --norc --quiet 'mongodb://127.0.0.1:27017/?directConnection=true&serverSelectionTimeoutMS=5000&connectTimeoutMS=5000&socketTimeoutMS=10000' --eval '
const a = db.getSiblingDB("admin");
printjson(a.runCommand({ping: 1}));
const r = a.runCommand({listDatabases: 1, nameOnly: true, maxTimeMS: 5000});
if (!r.ok) throw Error("listDatabases failed");
printjson(r.databases.map(x => x.name));
'
```

コンテナ内での成功はReport実行ユーザーからのホスト側接続成功とは区別する。追加インストール・権限変更は不要。失敗時に他のDB/接続先へ自動切替しない。認証済み環境ではこの無認証手順を流用しない。pingは書込拒否の検証ではない。

## 2. 後続手順

DB名の確認後、対象DBのコレクション一覧とblocks/transactions/finalizedBlocksの索引メタデータを確認する。索引のキー順、種類、部分索引等を確認し、既存索引を使用する固定クエリを選ぶ。データ文書の読み出しは索引確認・queryPlanner確認後の限定範囲のみ。統計用の取得・照合はP0-03のチェーン一致・確定確認後とする。countDocuments({})、全件走査、書込、インデックス変更は禁止する。

公開記録にはSymbolの対象DB名・コレクション・索引定義・BSON型等必要な情報だけを残す。他用途のDB名、接続情報、個別主体識別子、未加工の文書は除外する。実機結果が得られるまで対応プロファイルを確定しない。
