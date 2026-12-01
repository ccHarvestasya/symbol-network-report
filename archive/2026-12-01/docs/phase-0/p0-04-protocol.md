# P0-04 — ブロック・Tx・プロトコル照合

- 状態: Mainnet/Testnet主要限定実機調査完了（残検証あり）
- 基本設計: [basic-design.md](../basic-design.md) 3-2、3-6〜3-9、10-1
- 前段: [P0-03](p0-03-rest-chain-identity.md) Testnetの初回チェーン照合成功

## 1. P0-04-1 限定サンプルの件数・手数料・構造照合

[inspect_block_tx.py](../../tools/phase0/inspect_block_tx.py) を既存Docker操作権限のある運用者が実行する。実機未検証。標準Pythonのみを使用し、実行時にinspect_chain_identity.pyでチェーン・確定上限を再確認する。確定上限が既知のサンプル範囲を下回れば停止する。

- 以前Txが0件だった3930471〜3930480（10 Height）と、その直前ブロック。
- 3930480以下の最新側Tx文書をmeta.height索引で1件取得し、その所属Heightと直前ブロック、当該Heightの全Tx候補を取得する。両Aggregate種別が含まれるとは限らない。
- 固定クエリ・必要フィールドのみのprojection・queryPlannerによる既存索引確認・maxTimeMS・外部プロセス期限を使用。各範囲最大1001 Tx文書を取得し、1000を超えたら検証中止。取得数制限や単一バッチでの欠落を完全な結果とみなさずメタ件数と照合する。実際の取得件数・負荷が未確認のため範囲拡大はしない。
- Height連続性、前ブロックHash、timestamp順序、network、主要BSON整数型、バイナリ長（Hash/公開鍵32、beneficiaryAddress24）、TxのObjectId・Hash・index重複、Embedded親の存在・種別・Hash/Height一致を確認する。符号付き負値は未対応として停止し、自動補正しない。
- typeCode 16705、16961をAggregate候補としてS（単独）、A（Aggregate）、E（Embedded）に分類。T=S+A、O=S+E、V=T+Eを算出。各HeightのTとmeta.transactionsCount、Vとmeta.totalTransactionsCount、トップレベルのsize×feeMultiplierの総和とmeta.totalFeeを照合する。これは候補式の実測照合であり、稼働版のソースコードによる定義確認は後続。
- 実値として出すのはHeight、blockType、集計件数、手数料合計と一致判定のみ。個別主体やハッシュ、ObjectId、本文は出力・保存しない。候補式不一致を正常扱いしない。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --rest-port 63000 \
    --mongo-container testnet-db-1
```

## 2. 後続作業

P0-04-1の結果を記録した後、実版のソース（Catapult 1.0.3.11相当、版対応の確認が必要）とメタデータ定義・実手数料・容量上限計数・BSON符号表現を照合する。単独/Aggregate Complete/Bonded/EmbeddedやImportance Blockの追加サンプル、内部indexの完全性、cosignature要素/省略条件、block.size/tx.sizeの意味、バイナリサブタイプ・符号付き値の復元根拠を確認する。今回の限定試験で全履歴・全指標の整合性を保証しない。Mainnetは独立に検証する。

## 3. P0-04-1 Testnet実機結果（2026-11-28）

inspect_block_tx.pyの初版による運用者提供結果。チェーン照合を再実施し、確定上限3930872を確認した。対象11ブロック（各範囲直前の参照ブロックを除く）の候補式・構造検査は全件pass。

| サンプル | ブロック数 | S | A | E | T | O | V | 計算手数料 / meta.totalFee |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| 3930471〜3930480 | 10 | 0 | 0 | 0 | 0 | 0 | 0 | 各0 / 0 |
| 3930224 | 1 | 1 | 0 | 0 | 1 | 1 | 1 | 19964 / 19964 |

空ブロック10件はTx取得件数とmeta.transactionsCount、meta.totalTransactionsCount、meta.totalFeeがすべて0で一致した。単独Txブロックの両件数は1、size×feeMultiplierの総和は19964（最小単位）で保存値と一致した。対象11件のblock.typeは33091が10件、33347が1件（3930480、P0-02でImportance固有フィールドを確認した構造に対応）。Height連続性・直前ブロックHash接続・timestamp順序・network・主要BSON整数型と取得したHash/公開鍵/受益者アドレスの長さを検査した範囲で異常なし。Aggregate親子・cosignatureについて今回の対象に実例がないため未検証。メタデータとの一致は取得元内の整合性確認であり、独立したチェーン検証ではない。

T/Vのメタ件数対応はA/Eを含まないためまだ区別できない。Aggregateを含む手数料、親子関係、符号なし値域、サイズ定義、容量計数の根拠は未確定。Mainnetおよび性能実測も未実施。

## 4. P0-04-2 Aggregate Complete / Bonded・Embeddedの限定追加照合

P0-02で型を確認した確定Height以下の最新側30文書を再取得する（meta.height降順、必要フィールドのみ）。トップレベルtypeCode 16705/16961の候補を各1件選び、所属Heightを重複排除して最大2ブロックを既存索引で取得し、各ブロック直前の参照ブロックと当該Height全Tx候補を用いてP0-04-1と同じ構造・件数・手数料検査を行う。取得上限・実行計画ガード・チェーン再確認を維持する。外部コマンドの実行は固定クエリのみ。

追加出力はAggregateタイプ別件数、cosignature件数、トップレベル/親別Embedded indexの0始まり連続性の観測結果、EmbeddedのないAggregate親の数。indexの基数・完全性や空Aggregateの扱いは対象版ソース照合前なので候補観測とし、candidateChecksPassの必須条件にはまだ追加しない。両AggregateコードおよびEmbeddedの実例を取得できなければcoverage_incompleteとして扱う。このカバレッジは各Aggregate種別に必ず子があったことまで保証しないため、追加確認が必要なら別の限定サンプルを選ぶ。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --rest-port 63000 \
    --mongo-container testnet-db-1 \
    --aggregate-samples
```

調査ツール改訂コミット: 08abfa9aa95fab2282f1fd7ee78452154a5f41de。追加モードの実機実行は未検証。基本設計変更は行わない。

## 5. P0-04-2 Testnet実機結果（2026-11-28）

確定上限3930872で再検証し、両AggregateタイプのサンプルとEmbedded 4件を取得。result=pass。

| Height | typeCode | S | A | E | T | O | V | 計算手数料 / meta.totalFee | cosignature数 |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
| 3926457 | 16705 | 0 | 1 | 3 | 1 | 3 | 4 | 999648 / 999648 | 0 |
| 3926542 | 16961 | 0 | 1 | 1 | 1 | 1 | 2 | 51392 / 51392 | 1 |

両HeightでT=meta.transactionsCount、V=meta.totalTransactionsCount、手数料候補式の一致を確認。Embedded親ObjectId、親種別、親Hash、同一Height、重複indexの検査を通過。トップレベルおよび親別Embedded indexの0始まり連続性は両方true。Embeddedなしの親は0。Cosignatureの公開鍵長も実例で確認。Completeの0件はCosignature配列の要素数であり、署名なしを意味しない。これらは限定サンプル結果であり全履歴保証ではない。

## 6. 対応版候補のCatapultソース照合

symbol/symbol の ref `client/catapult/v1.0.3.11` から以下のファイルを実際に取得・確認。REST nodeVersion=16777995 (0x0100030B) と整合する版候補であるが、稼働イメージのビルド由来・コミットの一致はまだ確認していない。以下は当該refの実装の確認結果。

- [BlockMapper.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/BlockMapper.cpp): transactionsCountはCalculateBlockTransactionsInfoのCount、totalFeeはTotalFee、totalTransactionsCountは保存処理から渡される値。
- [MongoBlockStorage.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/MongoBlockStorage.cpp): Txごとに生成されたDB文書数を積算しtotalTransactionsCountへ渡す。
- [TransactionMapper.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/TransactionMapper.cpp)、[AggregateMapper.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/plugins/aggregate/src/AggregateMapper.cpp): 親文書に加え依存文書を生成。Embeddedは親ObjectId、親Hash、Height、0始まりindexを持つ。Aggregateは空でもcosignatures配列を出力する実装。署名者別集計でcosignatureをTx件数に加算しない。
- [BlockUtils.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/model/BlockUtils.cpp)、[FeeUtils.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/model/FeeUtils.cpp): CountはトップレベルTxごとに1、TotalFeeは各トップレベルTxのSize×FeeMultiplierの総和。DeepCountは登録済みプラグインに対し1+embeddedCountを加算。未知プラグインは警告・DeepCountから除外されるため、未知種別の容量計数を推測しない。
- [AggregateTransactionPlugin.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/plugins/txes/aggregate/src/plugins/AggregateTransactionPlugin.cpp): embeddedCountはAggregateの内部Tx数。
- [NotificationPublisher.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/model/NotificationPublisher.cpp): BlockNotification.NumTransactionsへDeepCountを設定。
- [MaxTransactionsValidator.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/plugins/coresystem/src/validators/MaxTransactionsValidator.cpp)、[CoreSystem.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/plugins/coresystem/src/plugins/CoreSystem.cpp): MaxTransactionsPerBlockを上限とする検証を登録し、Nemesisを例外とする。
- [MapperUtils.h](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/MapperUtils.h)、[MapperUtils.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/extensions/mongo/src/mappers/MapperUtils.cpp)、[types.h](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/types.h): uint32/uint64のBaseValueを符号付きBSONへキャスト、読取時に符号なしへ戻す実装。バイナリはgeneric binary subtype。Height、Timestamp、Difficulty、Amountはuint64、FeeMultiplier、FinalizationEpoch/Pointはuint32。個々の型とマッピングを確認してから復元を適用する。
- [SizePrefixedEntity.h](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/model/SizePrefixedEntity.h)、[Block.cpp](https://github.com/symbol/symbol/blob/client/catapult/v1.0.3.11/client/catapult/src/catapult/model/Block.cpp): sizeはentity.Size（uint32）のBSON int表現。ブロック全体はヘッダ/フッタとトップレベルTx列、Tx間8バイト境界padding（末尾paddingなし）で構成される。NemesisとImportanceはImportance footerを持つ。

### 技術判断（対応版候補の実装と実測に基づく）

TとVのメタデータ照合、トップレベルSize×FeeMultiplierの手数料照合を採用する。容量計数は通常/Importanceの既知・対応済みTxではDeepCount=T+E=Vを使用する。これはOではない。Nemesisの容量使用率は適用対象外。対象Heightに適用されたmaxTransactionsPerBlockの根拠が未確認の場合や未対応プラグインの計数を保証できない場合は容量使用率をunavailableとし、現在値を過去に遡及しない。未知種別でも文書件数・共通構造を確認できる場合は基本件数に残す。

BSONの符号なし復元はソースで確認できたフィールドと幅に限定し、負値に2**32または2**64を加える候補とする。元BSON型、符号付き範囲、プロトコル値域をそれぞれ検証。Height/Timestampの符号境界越えを既存索引の自然順序で扱うことは保証しないため初期対応範囲外として停止する。Difficultyの範囲、サイズ、件数等の意味上の制約を別に適用する。全負値を一律に変換しない。実機で負値の例を強制取得するための全件走査・書込は禁止。符号境界ケースは合成データでテストする。

残検証: 稼働ビルド由来、実機の数値/バイナリサブタイプ・サイズ照合、Importance固有フィールドの実値制約、index生成箇所の追加確認、設定適用履歴（P0-05）、Mainnet、負荷。P0-04の完了扱いにはしない。

## 7. P0-04-3 サイズ・Importance構造・binary subtypeの追加検証

コミット `7158e714fab4f9b51f9aa4742b88f9825140ce67` でinspect_block_tx.pyを改訂。既存のサンプルを再使用し、追加範囲・ノード設定変更なしで次を確認する。

- 対応版候補のブロックヘッダ構造に基づき通常376 bytes、Importance 424 bytesを検証候補とする。トップレベルTxのsizeの合計に最終Tx以外の各8バイト境界paddingを加え、block.sizeと一致するか確認する。EmbeddedおよびCosignatureを別途加算しない（親TxのSizeに含まれる）。
- Importance固有の4フィールドの存在、BSON型・非負値・ハッシュ長を検証し、通常ブロックにこれらがないことを確認する。値の意味上の制約や適用設定は未確定。
- 検査対象のHash/公開鍵/受益者アドレスのgeneric binary subtype 00および長さを確認する。符号境界の負値は既存の調査コードでは依然停止し、復元処理は本体実装と合成試験で検証する。
- index順でTxサイズを加算。サンプルには複数トップレベルTxのあるブロックが含まれていないため、非ゼロのpadding実例は別途必要となる可能性がある。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py --rest-port 63000 --mongo-container testnet-db-1
timeout 200s python3 tools/phase0/inspect_block_tx.py --rest-port 63000 --mongo-container testnet-db-1 --aggregate-samples
```

改訂ツールは実機未検証。別途、既存ノードの稼働イメージ・バイナリの版/ビルド由来を運用者確認する。基本設計は変更しない。

## 8. P0-04-3 Testnet実機結果（2026-11-28）

通常モード・Aggregateモードともにresult=pass。確定上限3930888。前段の13対象ブロック（参照用の直前ブロックを除く）に対して全件blockSizeMatch、importanceFieldsMatch、genericBinarySubtypeMatch、件数および手数料照合がtrue。

| サンプル | 件数 | ヘッダ bytes | トップレベルTxサイズ合計 bytes | 実測/計算ブロックサイズ bytes |
|---|---:|---:|---:|---|
| 通常空 3930471〜3930479 | 9 | 376 | 0 | 376/376 |
| Importance空 3930480 | 1 | 424 | 0 | 424/424 |
| 単独 3930224 | 1 | 376 | 217 | 593/593 |
| Complete 3926457 | 1 | 376 | 432 | 808/808 |
| Bonded 3926542 | 1 | 376 | 352 | 728/728 |

すべてのinterTxPaddingBytesは0。単独Txの217 bytesは8の倍数ではないため、末尾にpaddingを付加しない挙動の実例となる。複数トップレベルTx間の非ゼロpaddingは未確認。Importance固有4項目の存在・型・非負値・Hash長と通常ブロックの欠如、取得バイナリのsubtype 00・長さは限定サンプルで確認済み。意味上の全値域・負値復元・過去設定・全履歴での保証は未完了。

ブロック/トップレベルTxサイズ、タイプ別手数料、Importance固有情報の取得・算出はTestnetで実装可能と判断する。ただし正式採否はMainnet・対象版・性能・必要設定の検証と合わせてP0-08で記録する。容量使用率は設定適用履歴等が未確認のため引き続き条件付き。基本設計は変更しない。

## 9. P0-04-4 非ゼロTx間Paddingと稼働ビルド由来

コミット `13c2c4fee8ec3a224a05e86b08763f97a4cf6c20` の追加モードで、以前の確定Height以下の最新側100 Tx文書を既存meta.height索引で取得し、親文書のHeight/index/sizeをクライアント側で整理する。複数トップレベルTxが観測され、最終観測Txより前に8の倍数でないsizeがあるHeightを最大1件選ぶ。対象Heightの全Tx候補と直前ブロックを既存制約で取得し、同一の構造・件数・手数料・サイズ照合を行う。トップレベル2件以上、index連続、非ゼロpadding実例が得られなければcoverage_incomplete。検索は100文書までとし、自動拡大しない。limitにより適切な候補が見つからない可能性を許容し、該当ブロックが存在しないとは断定しない。改訂版は実機未検証。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --rest-port 63000 --mongo-container testnet-db-1 --padding-sample
```

稼働ビルド由来の初回確認は運用者が既存Docker権限でコンテナ名とイメージ参照だけを確認する。

```bash
docker ps --filter name=testnet --format '{{.Names}}\t{{.Image}}'
```

公開記録ではホスト/コンテナ名等を除外し、Catapult API/peerのイメージ版・必要に応じイメージdigest・公開ビルド根拠を確認する。タグ名だけでソースコミットの一致を保証しない。調査でコンテナを再起動したりイメージをpullしたりしない。P0-05で日時境界/確定履歴/設定適用根拠へ進む。符号境界の復元はソース確認済みフィールドに対する合成試験で行う（Phase 1実装時の受入条件として残す）。Mainnet・負荷検証も未完了。

## 10. P0-04-4 Testnet実機結果（2026-11-28）

確定上限3930888、Height 3929617で非ゼロTx間Paddingの実例を確認。単独Tx 2、Aggregate 0、Embedded 0、T=O=V=2。トップレベルindexの0始まり連続性、構造、件数・手数料・サイズの照合が全てtrue。

| 項目 | 値 |
|---|---:|
| ヘッダ | 376 bytes |
| トップレベルTxサイズ合計 | 426 bytes |
| Tx間padding | 6 bytes |
| 計算ブロックサイズ | 808 bytes |
| 実測ブロックサイズ | 808 bytes |
| 計算手数料 / meta.totalFee | 195108 / 195108 |

nonzeroInterTxPaddingCovered=true、result=pass。過去の13対象ブロックと合わせ14の異なるHeightで代表構造・サイズ・件数・手数料の照合成功。各範囲の参照用直前ブロックはこの件数に含めない。末尾paddingなしと非ゼロのTx間paddingを実機で確認したため、サイズ式の採用根拠が揃った。

### 稼働版確認

運用者提供のDocker一覧ではCatapult client/brokerが `symbolplatform/symbol-server:gcc-1.0.3.11`、RESTが `symbolplatform/symbol-rest:2.5.2`、MongoDBが `mongo:7.0.45`。REST nodeVersionの版候補および調査した公開ソースrefとCatapultの版タグが一致した。digest/ビルドコミットの完全一致、公式イメージの来歴、過去Heightの実行版は未確認。版タグと実機結果を対応プロファイルの根拠とし、ビルドの暗号学的証明と区別する。

TestnetのP0-04主要限定実機調査を完了としP0-05へ移行する。全値域・符号境界の合成試験、未確認Txタイプ/版差、設定適用履歴、Mainnet、性能、Report本体の実装試験、必要に応じたビルド由来の精査は残す。正式対応プロファイルと条件付き指標の採否はP0-08にて整理。基本設計は変更しない。

## 11. Mainnet P0-04開始（2026-11-28）

P0-02で主要索引・通常ブロック・単独/Complete/Embeddedの代表BSON型、P0-03で同一性・確定上限・設定値の取得を確認済み。コミット `5aa152f3ed524ffbb687ceb90ec95878598392bd` で inspect_block_tx.py に明示 --network mainnet を追加。確認済みMainnetの直接loopbackポートの組み合わせのみ許容し、各実行でチェーン照合を再実行する。ブロックおよびTxのnetwork値は明示ネットワークと比較。Testnet固有の固定大範囲/分割モードはMainnetで拒否する。既存Testnetコマンドのdefaultを維持する。すべてのサンプルモードの最終判定にトップレベル/Embedded index連続性も含めた。

初回Mainnetサンプルは既測確定Height5991920以下に固定。5991911〜5991920の10 Heightと直前参照、最新側Tx文書1件の所属Height、block.type+Height複合索引で取得した最新Importance候補1件の所属Heightを順次照合する。各所属Heightの全Tx候補は1001文書で打ち切り、1000超で停止。固定projection、期待索引のqueryPlanner、5秒maxTimeMS、有限プロセスを維持。Importance候補がない場合はcoverage_incomplete（他の試験結果も報告）とし、索引不適合・確定上限不足は停止する。実機未検証。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --network mainnet --rest-port 53000 --mongo-port 27017
```

初回結果を確認してから既存のAggregate/非ゼロPadding候補探索をMainnetで追加実行する。最新30/100 Tx文書に限定し、未出現なら未確認として扱う。Mainnetは既存の同期/負荷を事前確認し、異常時は停止。固定100/500/2000 HeightモードはTestnet用のまま。新しいMainnet性能試験範囲はP0-07で別に決める。基本設計変更なし。

## 12. Mainnet P0-04-1/3 初回実機結果（2026-11-28）

運用者提供結果。明示Mainnet・候補OSユーザーの直接loopback接続。確定上限5991944、result=pass、importanceSampleCovered=true。12の異なる対象Heightで照合成功（直前参照は件数に含めない）。

| サンプル | 対象Height | 件数 | S/A/E | ヘッダ bytes | Txサイズ合計 bytes | Padding bytes | 計算/実測サイズ bytes | 計算/実測手数料 |
|---|---|---:|---|---:|---:|---:|---|---|
| 通常空 | 5991911〜5991920 | 10 | 各0/0/0 | 376 | 0 | 0 | 各376/376 | 各0/0 |
| Standalone | 5991799 | 1 | 1/0/0 | 376 | 197 | 0 | 573/573 | 19700/19700 |
| Importance空 | 5991840 | 1 | 0/0/0 | 424 | 0 | 0 | 424/424 | 0/0 |

全サンプルのcandidateChecksPass、blockSizeMatch、topLevelCountMatch、totalCountMatch、feeMatch、importanceFieldsMatch、genericBinarySubtypeMatch、topLevelIndexZeroBasedContiguous、embeddedIndexZeroBasedContiguousはtrue。既存クエリ計画ガードを通過。Importanceの4フィールドと通常ブロックでの欠如を検証。単独Txのサイズ197 bytesは8の倍数ではなく、末尾にpaddingを加えない式の実例。今回の実手数料19700は最小単位。空ブロックはメタ件数と照合済み。Embedded・Aggregate・Cosignatureは今回0件であり、空集合のindex検査等を実例の検証と混同しない。

次は既存の --aggregate-samples と --padding-sample を明示Mainnet・同じ固定確定上限5991920以下の候補探索で順次実行する。最新側30/100 Tx文書、最大2/1所属Height、各範囲Tx1000文書上限。未出現はcoverage_incompleteとして記録し、自動拡大しない。両Aggregate種別の実例が不足した場合は、既存索引で負荷を限定可能な追加探索のみ検討する。Mainnetの初回実行は合格したが追加モードは未実機検証。容量上限の過去設定・全値域・全履歴・性能保証は未確認。基本設計・調査コード変更なし。

## 13. Mainnet Aggregate Complete・非ゼロTx間Padding実測（2026-11-28）

運用者提供結果。両モードの確定上限5991944。Aggregateモードは5991795のComplete(16705)を確認、S/A/E=0/1/4、T/O/V=1/4/5、cosignatureCount=0、aggregateParentsWithoutEmbedded=0。メタ件数1/5、ヘッダ376、トップレベルTxサイズ648、Padding0、計算/実測サイズ1024/1024、計算/実測手数料66744/66744（最小単位）。candidateChecksPass=true、index連続性・親子関係・全照合合格。aggregateTypeCoverage=[16705]、embeddedSampleCount=4。Bondedは30文書の候補に現れずresult=coverage_incompleteであり、不整合ではない。

Paddingモードは5991789でS/A/E=2/0/0、T/O/V=2/2/2、ヘッダ376、Txサイズ合計322、Padding7、計算/実測サイズ705/705、計算/実測手数料19642/19642。全照合・index連続性合格、nonzeroInterTxPaddingCovered=true、result=pass。12節と合わせ14の異なる対象Heightで照合成功。Importance未出現のモード結果は既確認のImportance合格を取り消さない。

両ネットワークでサイズ式、末尾paddingなし、非ゼロTx間padding、Complete親子計数・手数料照合の実例が揃った。MainnetのBondedとCosignature非空配列は未確認。共通ロジック候補を維持し、全履歴・全版・値域・設定適用履歴・高負荷性能は保証しない。

## 14. Mainnet Bonded限定探索

コミット `47a71010a0676c21a91c79bcc24be4099f5fc738` で --bonded-sample を追加。Mainnet明示指定限定。既存transaction.type_1の等値16961、順序指定なし、最大30文書、固定投影（Height/aggregateId/type/Cosignature件数）、queryPlannerガード、maxTimeMS 5000msを使用する。Heightの追加ソートや広範囲探索はしない。取得した最大30候補からクライアント側で親文書かつHeight2〜既測確定上限5991920のものに限定し、可能ならCosignature非空候補を1件選択する。選択順は最新順を保証しない。対象1 Heightと直前参照、Tx1000文書上限で既存照合。Bonded・Embedded実例および親に子が存在することを要求する。Cosignature非空は独立した観測事項。候補なしはcoverage_incompleteで終了し、再探索・範囲拡大しない。索引不適合時は停止。初回実機未検証。

```bash
git pull --ff-only
timeout 200s python3 tools/phase0/inspect_block_tx.py \
    --network mainnet --rest-port 53000 --mongo-port 27017 \
    --bonded-sample
```

基本設計変更なし。歴史的な古いサンプルが選ばれ得るため現在のネットワーク設定の適用を仮定しない。

## 15. Mainnet Bonded・Cosignature実測とP0-04判定（2026-11-28）

運用者提供結果。限定型索引探索モードの確定上限5991944、対象Height193、result=pass。S/A/E=0/1/1、T/O/V=1/1/2、Aggregate Bonded(16961) 1、Cosignature 2、aggregateParentsWithoutEmbedded=0。メタ件数1/2、ヘッダ376 bytes、トップレベルTxサイズ480 bytes、Padding0、計算/実測ブロックサイズ856/856 bytes、計算/実測手数料48000/48000（最小単位）。全件数・手数料・サイズ・index連続性・親子関係・取得対象バイナリ長/subtypeの照合合格。Cosignatureの2は署名文書内の件数であり、ユニーク署名者数や署名の暗号学的検証を意味しない。importanceSampleCovered=false、nonzeroInterTxPaddingCovered=falseは今回のモードのカバレッジであり以前の合格を取り消さない。

Mainnetの15対象Height、Testnetの14対象Heightで、通常/Importance、単独/Complete/Bonded/Embedded、Cosignature非空、末尾paddingなし、非ゼロTx間paddingの代表実例が揃った。T/Vとメタ件数、実支払手数料、サイズ計算の共通ロジックを維持する。Mainnet Bondedはチェーン初期の保存データであり現行版で生成されたことや全歴史版との互換性を意味しない。過去設定の遡及適用はしない。符号境界の合成試験、未知タイプ・版差、設定適用履歴、実装性能、正式対応プロファイルは残課題とする。P0-04の両ネットワーク主要限定実機調査を完了し、Mainnet P0-05へ移行する。基本設計変更なし。
