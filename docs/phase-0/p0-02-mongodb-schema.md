# P0-02 — MongoDB実スキーマ・インデックス調査

- 状態: Testnet主要構造確認済み / Mainnet主要構造確認済み / P0-03へ移行可能（Importance/Bonded等は後続確認）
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

## 3. P0-02-1 Testnet実機結果（2026-11-28）

運用者が既存Docker権限でMongoDBコンテナ内のmongoshを実行した結果、pingとlistDatabasesはともにok: 1。Symbol対象DB名はcatapultと確認した。管理・内部DBは調査対象外とする。mongoshがローカル設定ディレクトリを作成できないEACCES警告が出たが、取得処理は成功した。権限・所有者変更は不要。Report実行ユーザーからのホスト側loopback接続は未検証。Mainnetの対象DB名・接続は未確認。

## 4. P0-02-2/3 コレクション一覧・既存索引

次の固定コマンドでcatapultのコレクション名と主要3コレクションの索引メタデータだけを取得する。コンテナ名は実機で確認したものを使用する。権限変更・文書検索・索引変更はしない。カーソルに続きがある場合は部分結果とし、別途確認する。

```bash
timeout 30s docker exec "$MONGO_CONTAINER" mongosh \
  --norc --quiet \
  'mongodb://127.0.0.1:27017/?directConnection=true&serverSelectionTimeoutMS=5000&connectTimeoutMS=5000&socketTimeoutMS=10000' \
  --eval '
const d = db.getSiblingDB("catapult");
const r = d.runCommand({
  listCollections: 1, nameOnly: true,
  cursor: {batchSize: 200}, maxTimeMS: 5000
});
if (!r.ok || r.cursor.id.toString() !== "0")
  throw Error("collection listing incomplete");
const names = r.cursor.firstBatch.map(x => x.name).sort();
print("=== Collections ===");
printjson(names);
for (const name of ["blocks", "transactions", "finalizedBlocks"]) {
  print("=== Indexes: " + name + " ===");
  if (!names.includes(name)) {
    print("collection not found");
    continue;
  }
  const q = d.runCommand({
    listIndexes: name, cursor: {batchSize: 200},
    maxTimeMS: 5000
  });
  if (!q.ok || q.cursor.id.toString() !== "0")
    throw Error("index listing incomplete");
  printjson(q.cursor.firstBatch.map(x => ({
    name: x.name, key: x.key, unique: !!x.unique,
    sparse: !!x.sparse, partial: !!x.partialFilterExpression,
    hidden: !!x.hidden
  })));
}
'
```

索引の先頭キー・複合キー順・unique/sparse/partial/hiddenの有無からクエリ候補を判断する。partial等の特殊条件があれば必要に応じ定義を追加確認する。存在確認だけで索引使用や負荷を保証せず、次に固定クエリのqueryPlannerを確認する。実行結果が得られるまでは未検証。

## 5. P0-02-2/3 Testnet実機結果（2026-11-28）

運用者提供のgetCollectionNames/getIndexes結果により、catapult内20コレクションと主要3コレクションの索引を確認した。MongoDB 7.0.45。mongoshのローカル設定ディレクトリ警告は継続したが一覧取得は成功。Mainnetは未確認。

コレクション（20件）: accountRestrictions, accounts, addressResolutionStatements, blocks, chainStatistic, finalizedBlocks, hashLocks, metadata, mosaicResolutionStatements, mosaicRestrictions, mosaics, multisigs, namespaces, partialTransactions, secretLocks, system.profile, transactionStatements, transactionStatuses, transactions, unconfirmedTransactions。

初期取得対象はblocks、transactions、finalizedBlocks（履歴の用途は条件付き）。transactionStatements/addressResolutionStatements/mosaicResolutionStatementsは後続候補。chainStatisticは存在のみ確認し用途・採否は保留。他コレクションへの取得範囲拡大は行わない。

### 既存索引（全件、v:2）

| コレクション | キー（順序含む） | Unique | Partial条件 |
|---|---|---|---|
| blocks | _id:1 | 暗黙 | なし |
| blocks | block.signerPublicKey:1 | なし | なし |
| blocks | block.timestamp:-1 | あり | なし |
| blocks | block.height:-1 | あり | なし |
| blocks | block.type:1, block.height:-1 | あり | なし |
| blocks | block.signerPublicKey:1, block.height:-1 | あり | なし |
| blocks | block.beneficiaryAddress:1, block.height:-1 | あり | なし |
| transactions | _id:1 | 暗黙 | なし |
| transactions | transaction.signerPublicKey:1, _id:-1 | なし | なし |
| transactions | transaction.recipientAddress:1, _id:-1 | なし | なし |
| transactions | meta.hash:1 | あり | meta.hash exists:true |
| transactions | meta.addresses:1 | なし | meta.addresses exists:true |
| transactions | meta.aggregateId:1 | なし | meta.aggregateId exists:true |
| transactions | meta.height:-1 | なし | なし |
| transactions | transaction.deadline:-1 | なし | なし |
| transactions | transaction.cosignatures.signerPublicKey:1 | なし | transaction.cosignatures.signerPublicKey exists:true |
| transactions | transaction.id:1, transaction.type:1 | なし | transaction.id exists:true |
| transactions | transaction.mosaics.id:1 | なし | なし |
| transactions | transaction.type:1 | なし | なし |
| finalizedBlocks | _id:1 | 暗黙 | なし |
| finalizedBlocks | block.finalizationEpoch:-1 | なし | なし |
| finalizedBlocks | block.height:-1 | なし | なし |
| finalizedBlocks | block.finalizationEpoch:-1, block.finalizationPoint:-1 | あり | なし |

### 技術判断

- 基本設計の主要索引候補は全て存在する。現段階で索引追加は不要。索引の存在はクエリプラン・性能・型・データ完全性を保証しない。
- blocksはHeight範囲と昇順、transactionsは同じHeight範囲とHeight昇順（ブロック内順序はクライアント側）を候補とする。meta.height+meta.indexの複合索引は存在しないためDB側の複合ソートは要求しない。チャンク内Txを親子照合しN+1検索を避ける。meta.aggregateIdの部分索引は限定的な補助調査候補とし、全Tx取得のために強制使用しない。
- timestampの一意降順索引は開始/終了境界検索候補。逆方向走査を含め実行計画で確認する。finalizedBlocksのHeight索引は非一意なので1 Heightに1記録と仮定しない。finalizationEpoch/Pointの複合索引は降順の最新記録候補。実データの意味・型・保持範囲は後続確認。
- block.type+heightはImportance Block等のサンプル探索候補。種別値の確認後に使う。
- 取得結果のBSON型、必須フィールド、親子構造、計数、実測負荷はまだ未検証。

## 6. P0-02-4 queryPlanner（候補クエリ）

以前取得したREST確定Height 3930480の直近10 Heightを計画確認用の値とする。Timestamp境界は形状確認用の仮値であり実日時の対応を主張しない。NumberLongは型候補でありBSON型の確認は後続。hintを付けずに選択計画を確認し、winningPlanのstage/indexName/directionのみ出力する。queryPlannerは結果文書やexecutionStatsを取得しないが、プラン評価に伴う負荷までゼロとは保証しない。実際の文書取得は索引付きの計画を確認してから行う。

```bash
timeout 30s docker exec "$MONGO_CONTAINER" mongosh --norc --quiet \
  'mongodb://127.0.0.1:27017/?directConnection=true&serverSelectionTimeoutMS=5000&connectTimeoutMS=5000&socketTimeoutMS=10000' \
  --eval '
const d = db.getSiblingDB("catapult");
const lo = NumberLong("3930471");
const hi = NumberLong("3930480");
const ts = NumberLong("100000000000");
function summarize(node) {
  if (!node || typeof node !== "object") return [];
  const out = [];
  if (node.stage) out.push({
    stage: node.stage, indexName: node.indexName,
    direction: node.direction
  });
  for (const v of Object.values(node))
    if (v && typeof v === "object") out.push(...summarize(v));
  return out;
}
function plan(label, q) {
  print("=== " + label + " ===");
  const r = d.runCommand({
    explain: q, verbosity: "queryPlanner", maxTimeMS: 5000
  });
  if (!r.ok || !r.queryPlanner?.winningPlan)
    throw Error("queryPlanner failed");
  const winning = r.queryPlanner.winningPlan;
  printjson(summarize(winning.queryPlan || winning));
}
plan("blocks / height range", {
  find: "blocks",
  filter: {"block.height": {$gte: lo, $lte: hi}},
  sort: {"block.height": 1},
  projection: {_id: 0, "block.height": 1, "block.timestamp": 1, "meta.hash": 1}
});
plan("transactions / height range", {
  find: "transactions",
  filter: {"meta.height": {$gte: lo, $lte: hi}},
  sort: {"meta.height": 1},
  projection: {"meta.height": 1, "meta.index": 1, "meta.aggregateId": 1, "transaction.type": 1}
});
plan("blocks / timestamp start", {
  find: "blocks",
  filter: {"block.timestamp": {$gte: ts}},
  sort: {"block.timestamp": 1},
  projection: {_id: 0, "block.height": 1, "block.timestamp": 1},
  limit: 1
});
plan("blocks / timestamp end", {
  find: "blocks",
  filter: {"block.timestamp": {$lt: ts}},
  sort: {"block.timestamp": -1},
  projection: {_id: 0, "block.height": 1, "block.timestamp": 1},
  limit: 1
});
plan("finalizedBlocks / height range", {
  find: "finalizedBlocks",
  filter: {"block.height": {$gte: lo, $lte: hi}},
  sort: {"block.height": 1},
  projection: {_id: 0, "block.height": 1, "block.finalizationEpoch": 1, "block.finalizationPoint": 1}
});
'
```

期待結果はIXSCANと対応索引、不要なSORT/COLLSCANがないこと。FETCHは非被覆クエリで正常に生じ得る。実際のprojection・型・範囲で再確認する必要がある。計画不適合なら文書取得を保留し、索引追加ではなくクエリ形状を先に見直す。統計用取得・照合はP0-03のチェーン一致・確定確認後とする。

## 7. P0-02-4 Testnet実行計画結果（2026-11-28）

運用者提供のProjectionなし・hintなしのqueryPlanner結果。5件すべてIXSCANを選択し、winningPlanにCOLLSCAN/SORTはなかった。各IXSCANは非multikey。計画検証のみで取得速度・走査件数・実データ型は未測定。

| クエリ | winningPlan（外側から） | indexName | direction |
|---|---|---|---|
| Blocks Height | FETCH → IXSCAN | block.height_-1 | backward |
| Transactions Height | FETCH → IXSCAN | meta.height_-1 | backward |
| Timestamp Start | LIMIT → FETCH → IXSCAN | block.timestamp_-1 | backward |
| Timestamp End | LIMIT → FETCH → IXSCAN | block.timestamp_-1 | forward |
| Finalized Blocks | FETCH → IXSCAN | block.height_-1 | backward |

Height範囲は3930471〜3930480（以前のREST確定Height以下、両端含む）、timestampは計画確認用の仮値。既存索引、Height昇順、timestamp境界検索、Txのクライアント側順序整理・親子照合を取得方針とする。現段階でhintによる強制指定や索引追加は行わない。実際のProjection付きクエリでも実行計画を再確認し、不適合時は取得を保留する。Mainnet未確認。

## 8. P0-02-5〜7 BSON型調査（限定サンプル）

型の判定はmongoshのJavaScript変換ではなくMongoDBサーバー側のfind projectionで$typeを使う。int/long/double/binData/objectId/missing等を区別する。型だけを取得し、ハッシュ、公開鍵、個別アドレス、文書本文は出力しない。各クエリは同一形状のqueryPlannerを先に確認し、想定IXSCAN以外、SORT/COLLSCAN、計画不明時は停止する。これはスキーマの小範囲確認のみであり、チェーン一致・統計確定・全範囲の完全性はP0-03以降で検証する。以前の確定Heightを超えない。Txのサンプル数は全Tx件数を意味しない。finalizedBlocksは該当範囲に記録がない可能性があるため、確定Height以下の最新1件を取得する。

```bash
timeout 60s docker exec "$MONGO_CONTAINER" mongosh --norc --quiet \
  'mongodb://127.0.0.1:27017/?directConnection=true&serverSelectionTimeoutMS=5000&connectTimeoutMS=5000&socketTimeoutMS=10000' \
  --eval '
const d = db.getSiblingDB("catapult");
const lo = NumberLong("3930471");
const hi = NumberLong("3930480");
function inspect(name, field, filter, direction, limit, fields) {
    const projection = {_id: 0};
    for (const f of fields)
        projection[f.replaceAll(".", "__")] = {$type: "$" + f};
    const q = {
        find: name, filter,
        sort: {[field]: direction},
        projection, limit, batchSize: limit, singleBatch: true,
        maxTimeMS: 5000
    };
    const e = d.runCommand({
        explain: q, verbosity: "queryPlanner", maxTimeMS: 5000
    });
    if (!e.ok || !e.queryPlanner?.winningPlan)
        throw Error("explain failed: " + name);
    const p = e.queryPlanner.winningPlan;
    const stages = [];
    function walk(x) {
        if (!x || typeof x !== "object") return;
        if (x.stage) stages.push(x);
        for (const v of Object.values(x)) walk(v);
    }
    walk(p.queryPlan || p);
    const expected = field + "_-1";
    const scans = stages.filter(x => x.stage === "IXSCAN");
    if (scans.length !== 1 || scans[0].indexName !== expected ||
        stages.some(x => ["COLLSCAN", "SORT"].includes(x.stage)))
        throw Error("unsafe query plan: " + name);
    const r = d.runCommand(q);
    if (!r.ok || !r.cursor) throw Error("find failed: " + name);
    const rows = r.cursor.firstBatch;
    const shapes = new Map();
    for (const row of rows) {
        const k = JSON.stringify(row);
        shapes.set(k, (shapes.get(k) || 0) + 1);
    }
    print("=== " + name + " ===");
    printjson({sampleCount: rows.length, shapes:
        Array.from(shapes, ([k, count]) => ({count, types: JSON.parse(k)}))
    });
}
inspect("blocks", "block.height",
    {"block.height": {$gte: lo, $lte: hi}}, 1, 10,
    ["_id", "block.height", "block.timestamp", "block.difficulty",
     "block.signerPublicKey", "block.beneficiaryAddress",
     "block.feeMultiplier", "block.size", "block.type", "block.network",
     "block.version", "block.previousBlockHash",
     "block.harvestingEligibleAccountsCount", "block.votingEligibleAccountsCount",
     "block.totalVotingBalance", "block.previousImportanceBlockHash",
     "meta.hash", "meta.generationHash", "meta.transactionsCount",
     "meta.totalTransactionsCount", "meta.totalFee"]);
inspect("transactions", "meta.height",
    {"meta.height": {$gte: lo, $lte: hi}}, 1, 30,
    ["_id", "meta.height", "meta.index", "meta.hash",
     "meta.aggregateId", "meta.aggregateHash", "transaction.type",
     "transaction.version", "transaction.network",
     "transaction.signerPublicKey", "transaction.size",
     "transaction.maxFee", "transaction.cosignatures"]);
inspect("finalizedBlocks", "block.height",
    {"block.height": {$lte: hi}}, -1, 1,
    ["_id", "block.height", "block.finalizationEpoch",
     "block.finalizationPoint", "block.hash"]);
'
```

サンプル0件は該当構造の未確認を意味する。通常/Importance Blockや単独/Aggregate/Embeddedの代表例が不足した場合は、実版の種別・索引を確認後に別の限定サンプルで追加検証する。binDataの長さ、整数の符号・ビット表現、親子関係、設定/確定情報との照合は後続で検証する。実機結果待ち。

## 9. P0-02-5〜7 Testnet限定BSON型確認結果（2026-11-28）

運用者提供のサーバー側$typeによる結果。計画ガードを通過した3クエリは成功した。対象Height 3930471〜3930480のblocksは10件（通常構造9件、Importance固有4項目あり1件）、transactionsは0件、確定Height以下のfinalizedBlocksは1件。通常/Importanceの判定はフィールド構造による暫定分類で、実typeコードとの照合は未実施。

| blocksのフィールド | BSON型 |
|---|---|
| _id | objectId |
| block.height, block.timestamp, block.difficulty | long |
| block.signerPublicKey, block.beneficiaryAddress, block.previousBlockHash | binData |
| block.feeMultiplier, block.size, block.type, block.network, block.version | int |
| meta.hash, meta.generationHash | binData |
| meta.transactionsCount, meta.totalTransactionsCount | int |
| meta.totalFee | long |
| block.harvestingEligibleAccountsCount, block.totalVotingBalance | long（Importance構造のみ、通常構造はmissing） |
| block.votingEligibleAccountsCount | int（Importance構造のみ、通常構造はmissing） |
| block.previousImportanceBlockHash | binData（Importance構造のみ、通常構造はmissing） |

| finalizedBlocksのフィールド | BSON型 |
|---|---|
| _id | objectId |
| block.height | long |
| block.finalizationEpoch, block.finalizationPoint | int |
| block.hash | binData |

Python内部モデルは既定方針どおり整数をint、バイナリをbytesとし、ObjectIdは取得層に閉じ込める。BlockRecordとImportanceBlockDataの分離を維持する。block.sizeの存在とBSON型は確認したが、シリアライズサイズとしての意味・値域は対象版のプロトコル照合待ち。finalizedBlocksで調査したフィールドに観測時刻は含まれないため、観測UTC時刻を別途保存する方針を維持する。全フィールド列挙・全履歴の型保証、バイナリの長さ/サブタイプ、整数の符号・ビット表現、必須/任意の最終判定、設定やチェーン識別の照合は未完了。

Tx 0件は当該検索で文書が得られなかったことを示す。ブロックのTx件数メタデータとの照合は未実施なので、正常な空ブロック10件と確定しない。Txの型・親子構造は未確認。

## 10. P0-02-6 追加Txサンプル調査

確定Height以下の最新側から最大30文書を取得する。Height降順の既存索引による上限付き検索を使用し、元の狭い範囲にTxがなかったことを理由に全件走査しない。型とTxタイプコードのみ出力し、同じ構造をまとめる。limit付きの構造サンプルであり、件数・親子完全性の検証には使用しない。統計用取得・照合はP0-03以降。

```bash
timeout 30s docker exec "$MONGO_CONTAINER" mongosh --norc --quiet \
  'mongodb://127.0.0.1:27017/?directConnection=true&serverSelectionTimeoutMS=5000&connectTimeoutMS=5000&socketTimeoutMS=10000' \
  --eval '
const d = db.getSiblingDB("catapult");
const fields = [
    "_id", "meta.height", "meta.index", "meta.hash",
    "meta.aggregateId", "meta.aggregateHash",
    "transaction.type", "transaction.version", "transaction.network",
    "transaction.signerPublicKey", "transaction.size",
    "transaction.maxFee", "transaction.cosignatures",
    "transaction.cosignatures.signerPublicKey"
];
const projection = {_id: 0, typeCode: "$transaction.type"};
for (const f of fields)
    projection[f.replaceAll(".", "__")] = {$type: "$" + f};
const q = {
    find: "transactions",
    filter: {"meta.height": {$lte: NumberLong("3930480")}},
    sort: {"meta.height": -1},
    projection, limit: 30, batchSize: 30,
    singleBatch: true, maxTimeMS: 5000
};
const e = d.runCommand({
    explain: q, verbosity: "queryPlanner", maxTimeMS: 5000
});
if (!e.ok || !e.queryPlanner?.winningPlan)
    throw Error("explain failed");
const p = e.queryPlanner.winningPlan;
const stages = [];
function walk(x) {
    if (!x || typeof x !== "object") return;
    if (x.stage) stages.push(x);
    for (const v of Object.values(x)) walk(v);
}
walk(p.queryPlan || p);
const scans = stages.filter(x => x.stage === "IXSCAN");
if (scans.length !== 1 || scans[0].indexName !== "meta.height_-1" ||
    stages.some(x => ["COLLSCAN", "SORT"].includes(x.stage)))
    throw Error("unsafe query plan");
const r = d.runCommand(q);
if (!r.ok || !r.cursor) throw Error("find failed");
const rows = r.cursor.firstBatch;
const shapes = new Map();
for (const row of rows) {
    const k = JSON.stringify(row);
    shapes.set(k, (shapes.get(k) || 0) + 1);
}
printjson({sampleCount: rows.length, shapes:
    Array.from(shapes, ([k, count]) => ({count, types: JSON.parse(k)}))
});
'
```

必要なTx構造が不足した場合は、対象版のタイプコードとtransaction.type等の索引を踏まえた限定検索を追加する。cosignatures.signerPublicKeyの$typeは配列経由のパスの型であり、個々の要素の型は別途確認する。Mainnetは未調査。

## 11. P0-02-6 追加Tx実機結果（2026-11-28）

運用者提供の型投影結果。確定Height以下の最新側30文書を取得し、計画ガードを通過した。単独構造17、Aggregate構造4、Embedded構造9。限定サンプルのためネットワーク全体の利用比率・親子完全性・全Tx件数を意味しない。

| typeCode | 文書数 | 構造 |
|---|---:|---|
| 16724 | 16 | 単独 |
| 16712 | 1 | 単独 |
| 16961 | 1 | Aggregate |
| 16705 | 3 | Aggregate |
| 16725 | 1 | Embedded |
| 16963 | 3 | Embedded |
| 16716 | 3 | Embedded |
| 16972 | 2 | Embedded |

| フィールド | 単独 | Aggregate | Embedded |
|---|---|---|---|
| _id | objectId | objectId | objectId |
| meta.height | long | long | long |
| meta.index | int | int | int |
| meta.hash | binData | binData | missing |
| meta.aggregateId | missing | missing | objectId |
| meta.aggregateHash | missing | missing | binData |
| transaction.type/version/network | int | int | int |
| transaction.signerPublicKey | binData | binData | binData |
| transaction.size | int | int | missing |
| transaction.maxFee | long | long | missing |
| transaction.cosignatures | missing | array | missing |
| transaction.cosignatures.signerPublicKey（パス型） | missing | array | missing |

基本設計3-2/3-7のモデル分離と親子識別方針を維持。Embeddedのsize/maxFee欠損は構造上正常な候補でありトップレベルにのみ要求する。meta.aggregateIdは存在と型の両方を検証し、親の_id/Hash/Height/typeと内部indexの整合を確認する。Cosignature配列の要素型・空配列や省略条件、typeCodeの正式な対応名/対象版意味、親子の値の一致、サイズと手数料の意味、値域・バイナリ長、完全性・負荷は後続検証とする。

Testnetの初回8調査項目（接続、DB名、コレクション、索引、計画、blocks/transactions/finalizedBlocksの代表BSON型）は確認済み。これは対象版の全面的な対応プロファイル確定やP0-02全ネットワーク完了を意味しない。P0-03のREST/DB同一チェーン・確定確認へ進み、その後P0-04/05で追加サンプルと整合性・値域を確認する。Mainnetの同等調査とReport実行ユーザーの直接接続は未実施。

## 12. Mainnet P0-02-1〜3 コレクション・既存索引実測（2026-11-28）

運用者提供結果。候補OSユーザーから確認済みMainnetのloopbackへ無資格情報で接続し、固定catapultに対するlistCollections/listIndexesが成功した。両カーソルの終了確認を通過。認証設定自体は未照合であり書込拒否の証明ではない（P0-01 13節）。コレクション20件は5節のTestnet一覧と全件一致。主要索引blocks 7、transactions 12、finalizedBlocks 4の合計23件は、5節の定義と名前・キー順・明示unique・partial条件が一致。partialはtransactionsの5件のみで条件はすべて対象フィールドのexists:true。Mainnetではsparse/hiddenはいずれもfalse。_id_のunique:falseは明示属性を真偽値変換した出力であり、_id索引の暗黙一意性を否定しない。v等の今回未出力属性は比較対象外。Testnet側の既存記録でsparse/hiddenの明示比較が不足する場合も全面互換を主張しない。

索引追加は不要。Height・timestamp・finalizationの取得候補は維持し、共通アダプター候補とする。実データ型、計画、プロトコル照合、確定境界、負荷は独立に確認する。

### Mainnet P0-02-4〜7 次の限定型調査

前回REST確定Height5991920以下に限定する。blocksは5991911〜5991920の10件、transactionsは確定Height以下の最新30文書（親子完全性や実件数の検証ではない）、finalizedBlocksは確定Height以下の最新1件。8/10節のサーバー側$type投影方式を再利用し、タイプコードのみ追加で取得する。各findの前に同一形状queryPlannerを確認し、期待索引以外、COLLSCAN/SORT、multikeyの想定外使用、計画不明は停止。追加でTx Height範囲と日時境界のqueryPlannerを確認する。日時境界のtimestampは形状確認用の仮値（100000000000）であり日時への対応は主張しない。生文書・鍵・Hash・主体IDは出力しない。通常/Importance/Aggregate/Embedded等の不足は未確認として扱う。統計用の値取得と完全性照合はP0-03以降。基本設計・調査コード変更なし。

## 13. Mainnet P0-02-4〜7 実行計画・BSON型実測（2026-11-28）

運用者提供結果。固定範囲5991911〜5991920、既測確定上限以下。実行計画6件が期待索引の単一IXSCANを選択し、COLLSCAN/SORT/multikeyのガードを通過。

| クエリ | indexName | direction | stages（外側から） |
|---|---|---|---|
| Tx height range | meta.height_-1 | backward | FETCH / IXSCAN |
| Timestamp start | block.timestamp_-1 | backward | LIMIT / FETCH / IXSCAN |
| Timestamp end | block.timestamp_-1 | forward | LIMIT / FETCH / IXSCAN |
| blocks | block.height_-1 | backward | LIMIT / PROJECTION_DEFAULT / FETCH / IXSCAN |
| transactions | meta.height_-1 | forward | LIMIT / PROJECTION_DEFAULT / FETCH / IXSCAN |
| finalizedBlocks | block.height_-1 | forward | LIMIT / PROJECTION_DEFAULT / FETCH / IXSCAN |

blocks 10件、すべて通常型33091、9節の通常構造と全型一致。Importance固有4フィールドmissing。finalizedBlocks 1件の型も9節と一致。transactionsは最新側30文書、単独20、Aggregate Complete2、Embedded8。11節の対応構造のBSON型と全て一致。

| typeCode | 単独 | Aggregate | Embedded |
|---|---:|---:|---:|
| 16724 | 14 | 0 | 2 |
| 16705 | 0 | 2 | 0 |
| 16716 | 2 | 0 | 2 |
| 16963 | 2 | 0 | 2 |
| 16972 | 2 | 0 | 2 |

同じtypeCodeが単独/Embedded双方に現れることを確認。meta.aggregateIdの存在/型を基準に親子を識別する。サンプルの件数は全体の構成比・親子完全性を示さない。Importance、Aggregate Bondedは未出現のためP0-04に持ち越す。バイナリ長/サブタイプ、値域、実値・親子・計数/手数料/サイズ照合、実行性能は未検証。

P0-02の両ネットワーク主要構造調査を完了。共通取得アダプター候補を維持する。全履歴・全プロトコル互換性を保証しない。MainnetのP0-03へ進む。統計用取得はチェーン照合合格後。索引やDB設定変更なし。
