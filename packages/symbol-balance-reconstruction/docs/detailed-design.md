# Symbol残高復元パッケージ — 詳細設計書

- 状態: 案（2026-12-29作成、独立レビュー前）
- 正本: [要件定義 v0.3](requirements.md)、[基本設計](basic-design.md)（いずれも確定済み。本書では変更しない）
- 参照実装: Catapult `client/catapult/v1.0.3.11`（`4e27a429aac13b870e6dac5e29eb53ecab41bd67`）。ソースパスは `client/catapult/` からの相対パスとする
- 利用者: Reportの[M13詳細設計](../../../docs/detailed-design/07-voting-finalization.md)。本書はReportの取得・保存・投票評価に依存しない

本書は、基本設計13章が引き継いだ項目名・型・エラー識別子、直列化の定義、カタログの機械可読形式、RIPEMD-160の方式、固定データの形式を定める。残高変動の意味、カタログの区分、起点と保証の条件、三つの評価の意味は基本設計を正本とし、ここでは繰り返さない。

## 1. 構成

```text
packages/symbol-balance-reconstruction/
  pyproject.toml  CHANGELOG.md
  src/symbol_balance_reconstruction/
    __init__.py       公開する名前だけを再輸出
    model.py          入出力の型
    errors.py         例外と理由コード
    catalog.py        カタログ・対応表・規則版（定義データ）
    codec.py          バイト列の組立、hash、Merkle根、Patricia経路、RIPEMD-160
    checks.py         検査層
    extraction.py     抽出層
    restoration.py    復元層
    state.py          再開用の状態と、構造化データへの変換
  tests/
```

| 規則 | 内容 |
| --- | --- |
| 依存の向き | extraction → checks → codec・catalog・model。restorationはmodelだけに依存し、codec・catalog・checksを読み込まない。逆向きの依存を試験で検出する |
| 実行時の依存 | 標準ライブラリだけ。ファイル、環境変数、時計、乱数、通信、スレッドを使わない。定義データはPythonの定数とし、実行時にファイルを読まない |
| 公開範囲 | `__init__.py` が再輸出する名前だけ。他のモジュールの直接利用は契約外 |
| 型 | 入出力は、キーワード引数だけで作る変更不能なdataclass。集合の順序が結果に影響する場所では、必ず正準順に並べる |

## 2. 公開操作

| 関数 | 入力 | 出力 |
| --- | --- | --- |
| `extract_changes` | ProtocolContext、BlockRecordの列、FailureNoticeの列 | ExtractionResult |
| `restore_balances` | ProtocolContext、ExtractionResult、RestoreRequest | RestoreResult |
| `process_chunk` | ProtocolContext、BlockRecordの列、FailureNoticeの列、RestoreRequest | ProcessResult（ExtractionResultとRestoreResultの組） |
| `describe_support` | なし | SupportInfo（対応表、カタログ、4つの版、既知の制約） |

- `process_chunk` は、`extract_changes` と `restore_balances` を順に呼んだ結果と完全に一致する。
- 起点の検査（7章）はchecksに置く。`restore_balances` と `process_chunk` は公開操作の入口で起点を検査し、合格した残高だけを復元層に渡す。復元層はSymbol固有の検査を行わない。
- 1回の呼出しは、連続した1チャンクを処理する。長い区間は、返された再開用の状態（6.4）を渡して続ける。
- `extract_changes` は起点を必要としない。抽出だけの利用では、全アカウント・全モザイクの変動と、その根拠・不足を返す。

## 3. 入力の型

### 3.1 共通の値

| 値 | 型と検査 |
| --- | --- |
| 整数 | `int`。`bool`、`float`、文字列、`Decimal` は不正入力。項目ごとにU8・U16・U32・U64の範囲を検査する |
| hash・鍵・アドレス | `bytes`。長さは32・32・24（署名は64、VRFの検証hashは16）。文字列は受け取らない |
| モザイクID | U64の整数。未解決値は最上位ビットが1 |
| 任意の項目 | 値がないことは `None` で示す。`None` を0・空と解釈しない |
| 列 | `tuple`。空の列は「0件」、`None` は「渡されていない」を表す |

### 3.2 ProtocolContext

| 項目 | 型 | 内容 |
| --- | --- | --- |
| network | `"mainnet"` / `"testnet"` | 対応表の照合に使う |
| network_identifier | U8 | Mainnet 0x68、Testnet 0x98 |
| nemesis_block_hash、generation_hash_seed | bytes32 | 世代 |
| nemesis_signer_public_key | bytes32 | レンタル料が発生しない署名者の判定（5.5） |
| harvesting_mosaic_id、currency_mosaic_id | U64 | 解決済みのID |
| fork_heights | (名前, U64の列) の列 | 適用されるフォーク高の全件。1項目に複数の高さがあり得る |
| max_mosaic_atomic_units | U64 | 残高の上限 |
| catapult_version | 文字列 | 適用版 |
| verifiable_state、verifiable_receipts | bool | 検証用の設定 |
| evidence_refs | (項目名, 根拠識別子) の列 | 上の各項目に1件以上。欠ければ不正入力 |

対応表との照合は、network、世代、harvesting_mosaic_id、catapult_version、fork_heights、対象範囲の順に行う。一致しない項目は `unsupported` の理由とし、全対象を算出不能とする。世代だけは `contradiction` とする。

### 3.3 BlockRecord

| 項目 | 型 | 内容 |
| --- | --- | --- |
| height、block_hash | U64、bytes32 | 利用者が採用したブロックの識別 |
| header | BlockHeader / None | 下の全項目 |
| transactions | TransactionRecordの列 / None | トップレベルをindex順に並べたもの |
| transactions_count、total_transactions_count | U32 / None | トップレベル件数、Embeddedを含む総数 |
| statements | BlockStatements / None | 下記 |
| content_assurance | ContentAssurance / None | 取引内容の利用者の保証（4.4） |

BlockHeaderの項目は、signature、signer_public_key、version、network、type、height、timestamp、difficulty、proof_gamma、proof_verification_hash、proof_scalar、previous_block_hash、transactions_hash、receipts_hash、state_hash、beneficiary_address、fee_multiplierと、Importance・Nemesisだけが持つimportance（voting_eligible_accounts_count、harvesting_eligible_accounts_count、total_voting_balance、previous_importance_block_hash）とする。種別に合わないimportanceの有無は不正入力とする。

BlockStatementsは次の三つの列を持つ。入力の順序は問わず、5.3の正準順に並べ直す。同じキーが2件あれば矛盾とする。

| 列 | 要素 |
| --- | --- |
| transaction_statements | source（primary、secondary）と、記録順のReceipt |
| address_resolutions | unresolved（bytes24）と、記録順の（source、resolved） |
| mosaic_resolutions | unresolved（U64）と、記録順の（source、resolved） |

Receiptは、version、typeと、種別の系統に応じた項目（基本設計5.2の種別。系統と項目は5.3の表）を持つ。カタログにない種別・版のReceiptは、versionとtypeだけを持たせて渡す。利用者が取り除いたり、不正入力として扱ったりしない。

TransactionRecordは、index、transaction_hash、merkle_component_hash、type、version、size、signer_public_key、body、embeddedを持つ。EmbeddedRecordは、index、type、version、signer_public_key、bodyを持つ。

| bodyの型 | 対象の種別 | 項目 |
| --- | --- | --- |
| TransferBody | 0x4154 | recipient、mosaics（id、amountの列） |
| HashLockBody | 0x4148 | mosaic_id、amount |
| SecretLockBody | 0x4152 | mosaic_id、amount、recipient |
| SecretProofBody | 0x4252 | recipient |
| MosaicDefinitionBody | 0x414D | mosaic_id |
| NamespaceRegistrationBody | 0x414E | registration_type、duration（ルートだけ） |
| SupplyChangeBody | 0x424D | mosaic_id、action、delta |
| SupplyRevocationBody | 0x434D | source_address、mosaic_id、amount |
| NoBalanceBody | カタログで非変動とした種別、Aggregate | なし |

利用者は、種別に対応するbodyを渡す。取得した項目が欠ける場合は `body=None` とする。`NoBalanceBody` を残高に影響する種別に渡した場合は不正入力とする。

### 3.4 起点

起点は次の三つの型のいずれかとし、共通の「残高だけの型」を設けない。

| 型 | 項目 |
| --- | --- |
| StateProofOrigin | height、block_hash、header、subcache_merkle_roots（bytes32の列）、account（AccountState）、merkle_path（bytes）、evidence_ref |
| AssertedOrigin | address、height、block_hash、balances（モザイク、残高の列）、coverage、value_meaning、processed_history、independence、evidence_ref |
| ResumeState | 6.4の全項目 |

- AccountStateは、address、address_height、public_key、public_key_height、account_type、linked、node、vrf（各bytes32 / None）、voting_keys（public_key、start_epoch、end_epochの列）、importance（value、height / None）、activity_buckets（start_height、total_fees_paid、beneficiary_count、raw_scoreの列）、mosaics（id、amountの列）。列は取得元の順序を保つ。
- AssertedOriginのcoverageは `all_mosaics`（記録にないモザイクは0）または `listed_mosaics`。value_meaningは `actual_balance` だけを受け付ける。independenceは、取得元と取得方法の説明を持つ必須の項目とし、`derived_from_reconstruction` がtrueなら起点不明とする。processed_historyがtrueなら、0と記録のないモザイクを起点に使わない。
- 復元結果（6.3のBalanceResult）を起点の型へ変換する関数を提供しない。

### 3.5 RestoreRequest

| 項目 | 内容 |
| --- | --- |
| direction | `backward` / `forward` |
| origins | StateProofOrigin・AssertedOriginの列。再開時は空にできる |
| resume_state | ResumeState / None |
| resume_mode | `same_request` / `new_origin`（6.4） |
| targets | アドレス、モザイクID、対象高の三つの集合。`same_request` の再開では、前回の集合と一致しなければならない |
| finality | FinalityEvidence / None。確定済みと主張する最高ブロックのheight、block_hash、evidence_ref |
| finality_links | 区間の上端から確定根拠までの (height, block_hash, header) の列 |

- 逆算で起点より高い対象高、順算で起点より低い対象高は不正入力とする。
- 同じアドレスに複数の起点がある場合は、値が一致していても不正入力とする。一方を照合値に使う場合は、利用者が結果と比べる。
- FailureNoticeは、高さ、記録の種類（header、transactions、statements、account_state）、説明の識別子を持つ。取得に失敗したことを利用者が示すために使い、理由 `acquisition_failed` になる。渡されない場合の不足は `missing` とする。

## 4. 検査層

### 4.1 検査の順序

チャンクの各ブロックについて、次の順に検査する。前の検査が成立しなければ、それに依存する後の検査を「未実施」とし、一致とも不一致ともしない。

| 番号 | 検査 | 不成立の理由 |
| --- | --- | --- |
| K-1 | 型・範囲・必須項目 | 例外 InvalidInputError（計算を始めない） |
| K-2 | 高さが1ずつ増える | InvalidInputError |
| K-3 | headerがある | missing: `header_missing` |
| K-4 | ヘッダから求めたhashがblock_hashと一致（5.1） | contradiction: `block_hash_mismatch` |
| K-5 | previous_block_hashが直前のblock_hash、または再開状態の端と一致 | contradiction: `chain_link_mismatch` |
| K-6 | headerのheight、networkが文脈・位置と一致 | contradiction: `header_context_mismatch` |
| K-7 | statementsのMerkle根がreceipts_hashと一致（5.3） | 欠落は missing: `statements_missing`、不一致は contradiction: `receipts_hash_mismatch` |
| K-8 | merkle_component_hashのMerkle根がtransactions_hashと一致（5.2） | missing: `transactions_missing`、contradiction: `transactions_hash_mismatch` |
| K-9 | トップレベル件数、総数、index、Embeddedのindexが0から連続 | contradiction: `transaction_count_mismatch`、`embedded_index_mismatch` |
| K-10 | 取引があるブロックに、範囲を覆う成立した保証がある（4.4） | missing: `content_assurance_missing` |
| K-11 | 取引・Receiptの種別と版がカタログにある | unsupported: `unknown_transaction`、`unknown_receipt` |
| K-12 | 残高に影響する種別のbodyがある | missing: `body_missing` |

- K-3〜K-6の不成立は、そのブロックより先（起点から遠い側）の全対象に影響する。K-7〜K-12の影響は5.6に従う。
- 取引が0件であることは、K-4とK-8が成立し、transactions_hashが0の場合だけ認める。このとき、transactionsが空の列であれば保証を必要としない。
- receipts_hashが0で、statementsに要素がある場合は `receipts_hash_mismatch` とする。verifiable_receiptsがfalseの文脈では、K-7を検査による根拠にできないため `receipts_not_verifiable`（missing）とする。初期版はStatementの利用者の保証を受け付けない。
- カタログにない種別・版のReceiptを含むブロックは、バイト列を定められない。K-7を未実施とし、K-11の `unknown_receipt` だけを返す。`receipts_hash_mismatch` としない。

### 4.2 起点の検査

StateProofOriginは、基本設計6.1の7項目を次の識別子で順に照合する。

| 照合 | 識別子 |
| --- | --- |
| 1・2: 状態のhashと葉の値 | `state_leaf_mismatch` |
| 3: 経路とアドレスのhash | `state_path_mismatch` |
| 4: 節のhashと親のリンク | `state_node_mismatch` |
| 5: 根とルート一覧の先頭 | `state_root_mismatch` |
| 6: ルート一覧とstate_hash | `state_hash_mismatch` |
| 7: ヘッダとblock_hash | `block_hash_mismatch` |

- 一つでも不一致なら `origin_unknown` とし、詳細に最初に不成立となった識別子を付ける。経路が葉に達せずに終わる非包含の証明は `state_absence_unsupported` とし、残高0としない。
- 合格した起点は、そのアカウントの全モザイクを収録したものとし、mosaicsにないモザイクは0とする。同じモザイクIDが2回現れる場合は不正入力とする。
- 起点のblock_hashは、その高さのブロック（チャンク内のブロック、または隣のブロックのprevious_block_hash）と一致しなければならない。一致しなければ contradiction: `origin_chain_mismatch`。
- AssertedOriginは、3.4の必須項目と独立性の明示を検査する。不足は `origin_unknown`（`origin_evidence_missing`、`origin_not_independent`、`processed_zero_not_accepted`）とする。

### 4.3 確定根拠の検査

1. finalityがなければ、確定状態を不明とし、理由 `finality_evidence_missing` を付ける。
2. 依存範囲のうち最も高いブロックTと、finalityの高さFを比べる。
3. F<Tなら、Fの高さのブロックが依存範囲にある場合はhashを照合し、一致すれば暫定とする。Fが依存範囲より下なら、照合せずに暫定とする。
4. F≧Tなら、F=Tのhashの一致、またはfinality_linksによるTからFまでの連続（各ヘッダをK-4・K-5と同じ方法で検査）を要する。成立すれば確定、リンクが不足すれば不明（`finality_link_missing`）とする。
5. 同じ高さでhashが異なる場合は contradiction: `finality_hash_mismatch` とし、依存する全対象を算出不能とする。

依存範囲は対象ごとに求め、再開用の状態から引き継いだ範囲を含める。確定状態だけを後から判定し直すときは、ブロックを0件とし、resume_state、finality、finality_linksを渡して `restore_balances` を呼ぶ。残高は変わらない。

### 4.4 取引内容の保証

ContentAssuranceは、基本設計6.2の5項目に対応する次の項目を持つ。

| 項目 | 内容 |
| --- | --- |
| source | basis、説明、参照実装の版、evidence_ref |
| acquisition | basis、説明、evidence_ref |
| block_binding | basis、説明、evidence_ref |
| field_completeness | basis、説明、evidence_ref |
| scope | 高さとblock_hashの列、取引種別の集合または `all_catalogued`、`embedded_included`（bool） |

basisは次の列挙値とする。

| 項目 | 受け付ける値 |
| --- | --- |
| source | `official_node_storage`、`other_stated` |
| acquisition | `complete_range_read`、`other_stated` |
| block_binding | `merkle_and_parent_binding`、`other_stated` |
| field_completeness | `typed_fields_and_embedded_sequence`、`other_stated` |
| 全項目 | `count_match`、`fee_total_match`、`surrounding_hash_match` は、入力はできるが保証の根拠として認めない |

- 4項目すべてが認められる値で、説明と根拠識別子が空でなく、scopeが対象ブロックの高さ・hash・全取引種別・Embeddedを覆う場合だけ成立とする。`other_stated` は、利用者が内容を説明した場合に限り認め、結果の根拠に残す。
- 保証が成立しても、K-8、K-9、5.5の照合は省略しない。照合の不一致は、保証より優先して矛盾とする。

## 5. 直列化・照合・抽出

整数はすべてリトルエンディアンの固定長とする。hash関数はSHA3-256とする。

### 5.1 ブロックhash

次の順に連結したバイト列のhashを、ブロックhashとする（`model/EntityHasher.cpp`、`model/Block.h`、`model/Block.cpp`、`model/EntityBody.h`）。

| 順 | 項目 | バイト数 |
| --- | --- | --- |
| 1 | signature | 64 |
| 2 | signer_public_key | 32 |
| 3 | version | 1 |
| 4 | network | 1 |
| 5 | type | 2 |
| 6 | height | 8 |
| 7 | timestamp | 8 |
| 8 | difficulty | 8 |
| 9 | proof_gamma、proof_verification_hash、proof_scalar | 32、16、32 |
| 10 | previous_block_hash、transactions_hash、receipts_hash、state_hash | 各32 |
| 11 | beneficiary_address | 24 |
| 12 | fee_multiplier | 4 |
| 13 | Importance（0x8243）・Nemesis（0x8043）だけ: voting_eligible_accounts_count、harvesting_eligible_accounts_count、total_voting_balance、previous_importance_block_hash | 4、8、8、32 |

size、予約領域、Normal（0x8143）の末尾の予約4バイト、取引本体は含めない。

### 5.2 Merkle根と取引集合

Merkle根は次のとおり求める（`crypto/MerkleHashBuilder.cpp`）。

- 要素が0件なら32バイトの0。1件ならその値。
- 2件以上なら、隣り合う2件を連結してhashを取る操作を、1件になるまで繰り返す。各段で件数が奇数なら、最後の要素を複製して対にする。

取引集合の根は、トップレベル取引の `merkle_component_hash` をindex順に並べて求める。Embeddedは含めない。

### 5.3 Statement

Receiptのバイト列は、version（2）、type（2）の後に次を続ける。sizeは含めない（`model/Receipt.h`、`model/TransactionStatement.cpp`）。

| 系統 | 種別 | 続く項目 |
| --- | --- | --- |
| BalanceTransfer | 0x124D、0x134E | mosaic_id（8）、amount（8）、sender（24）、recipient（24） |
| BalanceChange | 0x2143、0x2248、0x2252、0x2348、0x2352、0x3148、0x3152 | mosaic_id（8）、amount（8）、target（24） |
| Inflation | 0x5143 | mosaic_id（8）、amount（8） |
| ArtifactExpiry | 0x414D、0x414E、0x424E | artifact_id（8） |

| Statement | hashの対象 |
| --- | --- |
| 取引Statement | version=1（2）、type=0xE143（2）、source primary（4）、secondary（4）、記録順の全Receiptのバイト列 |
| アドレス解決 | version=1（2）、type=0xF143（2）、unresolved（24）、記録順の全項目のprimary（4）、secondary（4）、resolved（24） |
| モザイク解決 | version=1（2）、type=0xF243（2）、unresolved（8）、記録順の全項目のprimary（4）、secondary（4）、resolved（8） |

ブロックのreceipts_hashは、次の順に並べたStatementのhashのMerkle根である（`model/BlockStatement.cpp`）。

1. 取引Statement: (primary, secondary) の昇順
2. アドレス解決: unresolvedのバイト列の辞書順
3. モザイク解決: unresolvedの符号なし整数の昇順

Receiptと解決項目は記録順のまま使い、並べ替えない。Receiptの種別が昇順でない場合も、hashの一致だけで判定する。

### 5.4 状態証明

アカウント状態のバイト列は次のとおりとする（`cache/CacheSerializerAdapter.h`、`state/AccountStateSerializer.cpp`）。

| 順 | 項目 | バイト数 |
| --- | --- | --- |
| 1 | 状態の版 = 1 | 2 |
| 2 | address、address_height、public_key、public_key_height | 24、8、32、8 |
| 3 | account_type | 1 |
| 4 | 形式。importanceがあれば1、なければ0 | 1 |
| 5 | 補助鍵のマスク（linked 0x01、node 0x02、vrf 0x04の論理和） | 1 |
| 6 | 投票鍵の件数 | 1 |
| 7 | linked、node、vrfのうち存在するもの | 各32 |
| 8 | 投票鍵ごとに public_key、start_epoch、end_epoch | 32、4、4 |
| 9 | 形式が1の場合だけ: importanceのvalue、height | 8、8 |
| 10 | 形式が1の場合だけ: activity bucket 5件。各 start_height、total_fees_paid、beneficiary_count、raw_score | 8、8、4、8 |
| 11 | モザイクの件数 | 2 |
| 12 | モザイクごとに id、amount。取得元の順序のまま | 8、8 |

形式が1でactivity bucketが5件でない場合は、項目の欠落として `origin_unknown`（`state_fields_missing`）とする。件数を0で補わない。

経路（merkle_path）は、根から葉までの節を連結したものとする（`tree/PatriciaTreeSerializer.cpp`）。

| 節 | 形式 |
| --- | --- |
| 枝 | 0x00、桁数（1）、桁（2桁で1バイト、奇数なら下位を0で埋める）、リンクの有無（2、ビットiがリンクi）、存在するリンクのhash（各32、番号の昇順） |
| 葉 | 0xFF、桁数（1）、桁、値（32） |

節のhashは、符号化した桁と内容を連結して求める（`tree/TreeNode.cpp`）。符号化した桁の先頭バイトは、葉なら0x20、枝なら0x00とし、桁数が奇数なら0x10と最初の桁を加える。残りの桁は2桁ずつ1バイトにする。内容は、葉なら値、枝なら16個のリンク（ないものは32バイトの0）とする。

照合では、アドレス24バイトのSHA3-256を64桁として使う。枝の桁を順に消費し、次の1桁でリンクを選び、そのリンクが次の節のhashと一致することを確認する。葉の桁を消費した時点で、ちょうど64桁になることを要する。余りのバイト、不正な標識、0でない埋め草は `state_path_mismatch` とする。

公開鍵からのアドレスは、鍵のSHA3-256、そのRIPEMD-160（20バイト）、先頭にnetwork_identifierを付けた21バイト、そのSHA3-256の先頭3バイト、の順に求める（`model/Address.cpp`）。RIPEMD-160は、実行環境のOpenSSLの構成によって使えないことがあるため、常にパッケージ内の実装を使う。実行環境による分岐を設けない。同じ呼出しの中では、鍵ごとに1回だけ計算する。

### 5.5 残高変動の抽出

BalanceChangeの項目は、address、mosaic_id、height、block_hash、amount（符号付き）、event_id（E-01など）、position、evidence（`checked` / `asserted`）とする。positionは (transaction_index, embedded_index, receipt_index, leg) で、該当しない番号は `None`、legは同じ記録から複数の変動が出る場合の番号とする。ブロックに起因する変動のtransaction_indexは `None` とし、sourceのsecondaryとreceipt_indexで区別する。

| ID | 計上する変動 | 位置 |
| --- | --- | --- |
| E-01 | モザイクごとに、署名者へ−amount、解決した宛先へ＋amount。0は変動を作らない | 取引、モザイクの番号とlegで区別 |
| E-02 | 署名者へ−(size×fee_multiplier) | 取引 |
| E-03 | 0x2143のtargetへ＋amount | Receipt |
| E-05、E-08 | 0x3148・0x3152のtargetへ−amount | Receipt |
| E-06、E-07、E-09、E-10 | 0x2248・0x2348・0x2252・0x2352のtargetへ＋amount | Receipt |
| E-11、E-12 | 0x124D・0x134Eのsenderへ−amount、recipientへ＋amount | Receiptとleg |
| E-13 | actionが1なら署名者へ＋delta、0なら−delta | 取引 |
| E-14 | 解決した回収元へ−amount、署名者へ＋amount | 取引とleg |

E-04、E-16〜E-20は変動を作らない。E-15は高さ1だけで、対応範囲の外である。Embeddedの署名者は、Embedded自身の公開鍵とする。

Receiptの位置は、sourceのprimaryが0ならブロック、1以上なら取引（primary−1）、secondaryが1以上ならEmbedded（secondary−1）とする。存在しない取引を指すsourceは `receipt_source_invalid`（contradiction）とする。

別名の解決は、未解決値に対応するStatementの項目のうち、取引の位置以前で最も大きいsourceの値を使う。位置は、トップレベルが (index+1, 0)、Embeddedが (親のindex+1, index+1) とする。該当がなければ `resolution_missing`（contradiction）とする。解決済みの値は、そのまま使う。

照合は次のとおりとする。いずれも不一致は contradiction とする。

| 照合 | 内容 | 識別子 |
| --- | --- | --- |
| 総額 | 0x2143の合計 = E-02の合計 + 0x5143の合計。通貨モザイクについて行う | `fee_total_mismatch` |
| Hash Lock | 同じ位置の0x3148と、件数1、署名者、解決したモザイク、額が一致 | `lock_receipt_mismatch` |
| Secret Lock | 同じ位置の0x3152と、同上 | `lock_receipt_mismatch` |
| Aggregate Bonded | 同じ位置の0x2248が1件 | `lock_receipt_mismatch` |
| Secret Proof | 同じ位置の0x2252が1件で、targetが解決した受取人と一致 | `lock_receipt_mismatch` |
| レンタル料 | 同じ位置の0x124D・0x134Eが1件で、senderが署名者と一致。署名者がNemesis署名者の場合と、durationが0のルートNamespaceは、0件であること | `rental_receipt_mismatch` |
| 重複 | 同じposition・event_idの変動が2件ない | `duplicate_change` |

### 5.6 不足の影響範囲

ExtractionResultは、変動とは別にImpediment（不足）の列を返す。Impedimentは、reason（6.2）、code、height、block_hash、accounts（集合または全体）、mosaics（集合または全体）、detail（安全な固定項目だけ）を持つ。

| 不足 | accounts | mosaics |
| --- | --- | --- |
| K-3〜K-6 | 全体 | 全体 |
| K-7（Statement全体） | 全体 | 全体 |
| K-8〜K-11 | 全体 | 全体 |
| bodyの欠落、宛先・回収元が不明 | 全体 | モザイクが確定していればそのモザイク、不明なら全体 |
| モザイクが不明で、関与するアカウントがすべて確定 | そのアカウント | 全体 |
| 総額の不一致 | 全体 | 通貨 |
| 個別のReceiptの不一致 | 関与し得るアカウントが全部確定していればその集合、確定しなければ全体 | 確定していればそのモザイク、確定しなければ全体 |

範囲を限定できる根拠がなければ全体とする。不足のあるブロックでも、確定した変動は返す。ただし、復元では不足の影響を受ける対象に使わない。

## 6. 復元と結果

### 6.1 計算

チャンクを、逆算では高い方から、順算では低い方から1ブロックずつ処理する。

1. 走査位置が起点の高さに達したアカウントを、計算の対象に加える。
2. 対象のアカウント・モザイクについて、ブロック内の変動を合計する。
3. 逆算では、そのブロックの適用後の残高から合計を引き、1つ低い高さの適用後の残高とする。順算では合計を足し、そのブロックの適用後の残高とする。
4. 得た残高が0以上、max_mosaic_atomic_units以下であることを検査する。違反は `balance_out_of_range`（contradiction）とし、その高さと、起点から見てその先の対象高に影響させる。
5. ブロックのImpedimentが対象と重なれば、起点から見てその先の対象高に影響させる。逆算では、高さkのブロックの不足は高さk−1以下の対象高に影響し、高さkの対象高には影響しない。順算では、高さk以上に影響する。
6. 対象高に達したら結果を作る。対象高のblock_hashは、そのブロック、または1つ上のブロックのprevious_block_hashから得る。

- 影響を受けた対象も、確定状態の判定と理由の収集のために走査を続ける。ただし、残高の値は以後保持しない。
- 起点と対象高が同じ場合は、変動もブロックも使わず、起点の値と品質を返す。起点自身の残高も4の検査を受ける。
- 逆算に必要なのは h+1 から H、順算に必要なのは L+1 から h のブロックである。必要のないブロックの不足は影響させない。

### 6.2 理由

| reason | 算出可否への影響 | 主なcode |
| --- | --- | --- |
| acquisition_failed | 算出不能 | `declared_failure` |
| missing | 算出不能 | `header_missing`、`statements_missing`、`receipts_not_verifiable`、`transactions_missing`、`content_assurance_missing`、`body_missing`、`range_incomplete` |
| unsupported | 算出不能 | `network_not_supported`、`height_out_of_support`、`fork_not_supported`、`mosaic_not_supported`、`catapult_version_not_supported`、`unknown_transaction`、`unknown_receipt` |
| contradiction | 算出不能 | 4.1〜4.3、5.5、6.1の不一致、`generation_mismatch` |
| origin_unknown | 算出不能 | 4.2の識別子、`origin_missing` |
| finality_evidence_missing | 影響しない（確定状態を不明にする） | `finality_missing`、`finality_link_missing` |

同じ対象に複数の理由があれば、すべてを返す。codeの追加は互換とし、意味の変更はパッケージのメジャー版を上げる。

### 6.3 出力

| 型 | 項目 |
| --- | --- |
| ExtractionResult | 処理した高さ範囲と両端のhash・直前hash、BalanceChangeの列、Impedimentの列、ブロックごとの根拠（ヘッダ・Statement・取引集合・取引内容の種別と識別子）、versions |
| BalanceResult | address、mosaic_id、height、block_hash、computable、balance、finality、reasons、provenance |
| RestoreResult | BalanceResultの列（到達した対象高だけ）、未到達の対象、resume_state、versions |
| versions | package_version、rules_version、catalog_version、catapult_version、catapult_commit |

- computableがfalseのとき、balanceは必ず `None`。trueのとき、balanceは整数（0を含む）。finalityは `finalized` / `provisional` / `unknown` とする。算出不能の対象にも、判明した確定状態を付ける。
- provenanceは、起点の由来（`state_proof` / `asserted`）と高さ・hash・evidence_ref、引継ぎの有無、依存する高さ区間と両端のhashの列、最も高い依存ブロック、使った確定根拠、明細の根拠（`checked_only` / `includes_asserted`）、保証のevidence_refの集合を持つ。
- 列は、対象高、address、mosaic_idの昇順に並べる。

### 6.4 再開用の状態

ResumeStateは次の全項目を持つ。基本設計6.1の引継ぎと8.3の再開を、一つの形で満たす。

| 項目 | 内容 |
| --- | --- |
| schema_version、versions | 形式の版と4つの版 |
| context_digest | ProtocolContextの正準形のSHA3-256 |
| direction、targets | 要求の内容 |
| lowest、highest | 処理済み区間の両端の高さ・hashと、下端のprevious_block_hash |
| accounts | 対象ごとの現在の高さ・残高（算出不能ならNone）、理由、provenance |
| pending_origins | まだ走査が達していない起点（検査済みの残高と根拠） |
| finality | 判定に使った確定根拠。なければNone |

- 再開時に、schema_version、versions、context_digest、direction、targetsが一致しなければ、StateMismatchErrorとする。次のチャンクが端のhashと連続しない場合は `chain_link_mismatch` とし、区間が離れている場合は `range_incomplete` とする。
- 計算を終えた状態を別の対象高・方向の起点に使うときは、RestoreRequestのresume_stateに渡し、resume_modeを `new_origin` とする（既定は `same_request`）。この場合だけ、directionとtargetsの不一致を許す。元の起点、依存区間の列、確定根拠、理由は、すべて引き継ぐ。方向を変えた場合の依存範囲は、過去の全区間の和とする。
- `to_plain(value)` と `from_plain(type, value)` で、JSONにできる構造へ変換する。整数は10進文字列、bytesは小文字hex、キーは固定し、未知のキーと欠落を拒否する。変換しても結果は変わらない。
- 状態の改変は検出しない。保存と保護は利用者の責務である。

### 6.5 例外

| 例外 | 条件 |
| --- | --- |
| InvalidInputError | 型・範囲・必須項目・組合せの違反。code と項目の位置（path）を持つ。値そのものは含めない |
| StateMismatchError | 再開用の状態の版・文脈・要求の不一致 |
| InternalInvariantError | 内部の不変条件の違反。部分結果を返さない |

欠損・非対応・矛盾は例外にせず、結果で返す。例外の場合は、結果も再開用の状態も返さない。利用者は、直前の状態から同じ入力で再実行できる。

## 7. 定義データ

カタログは `catalog.py` の変更不能な定数とし、`describe_support()` が同じ内容を構造化データで返す。基本設計5.2の表を初版とし、実装後はこの定義データを正本とする。

| 型 | 項目 |
| --- | --- |
| CatalogEntry | event_id、rules_version、source_paths、publisher、condition、effect、mosaic_scope（currency / any / none）、accounted_by、checked_by、status（supported / no_change / out_of_scope / not_supported / unresolved）、rationale |
| TransactionKind | type、versions、body型、event_ids、embedded可否 |
| ReceiptKind | type、version、系統、event_id |
| SupportRange | network、network_identifier、generation_hash_seed、nemesis_block_hash、harvesting_mosaic_id、lowest_height、known_forks、catapult_versions |

- TransactionKindは、参照実装の全取引種別を載せる。残高を変えない種別も、E-20の根拠とともに明示する。載っていない種別・版は `unknown_transaction` とする。版は、Aggregate（0x4141、0x4241）が1〜3、その他が1とする。
- statusが `not_supported` または `unresolved` の項目に該当する処理があれば、非対応の理由を返す。初版にこの状態の項目はない。
- 次を試験で確認する。全ReceiptKindと全TransactionKindが、いずれかのCatalogEntryに対応する。supportedの全項目に抽出規則と固定データの試験がある。抽出規則が参照するevent_idはすべてカタログにある。
- カタログ・対応表を変えるときは、rules_versionまたはcatalog_versionと、固定データ、CHANGELOGを同じ変更で更新する。版の更新時は、参照実装の `credit` / `debit` の呼出し一覧を取り直し、カタログとの差を0にする。

## 8. 固定データ

`tests/fixtures/<network>/<名前>/` に置く。

| ファイル | 内容 |
| --- | --- |
| `manifest.json` | 形式の版、network、世代、目的、高さ範囲、取得日、参照実装の版、各ファイルのSHA-256、満たすAC、含まれるevent_id、期待値の由来 |
| `context.json` | ProtocolContext |
| `blocks.json` | BlockRecordの列 |
| `origins.json` | 両端の状態証明 |
| `finality.json` | 確定根拠とリンク |
| `expected.json` | 期待する残高・状態 |

- 形式は `to_plain` と同じとする。接続先、ノードの識別、内部パスを含めない。
- 実チェーンの期待値は、もう一方の端の状態証明から作る。抽出・復元の結果から作らない。仮想データの期待値は、手計算の根拠をmanifestに記す。
- 実チェーンの固定データは、基本設計10章のAC-BAL-06の条件をすべて満たすものを、ネットワークごとに1組以上用意する。実データで確認できないevent_idはmanifestに列挙し、仮想データだけで確認した範囲として示す。

## 9. 検証条件

| 受入条件 | 条件 | 期待結果 |
| --- | --- | --- |
| AC-BAL-01 | カタログと、参照実装から取り直した呼出し一覧 | 7章の対応がすべて成立し、差がない |
| AC-BAL-02 | E-01〜E-14の各イベント。トップレベルとEmbedded | 主体・符号・額・モザイク・位置が一致する |
| 同上 | 同じ宛先・同額の送金2件、同じモザイクを2回含む送金、自己送金 | 2件とも残る。自己送金の純変動は0 |
| 同上 | 拘束・料金の取引とReceiptの両方がある | Receiptからだけ計上する |
| 同上 | 同じ別名が、同じブロックの途中で別の値に変わる | 位置ごとに正しい値を使う |
| 同上 | 額だけ、所有者だけ、件数だけが異なるReceipt | 5.5の識別子で矛盾となる |
| AC-BAL-03 | 両端の状態証明による逆算と順算 | 反対側の状態証明とアカウント別に一致する |
| 同上 | 起点と対象が同じ高、変動なし、残高0、上限ちょうど、上限+1、途中だけ負 | 前の4つは算出可能。後の2つは、違反した高さから先だけが算出不能 |
| 同上 | アカウントごとに起点の高さが異なる | 個別に計算した結果と一致する |
| AC-BAL-04 | 要件6章の受入例の全件 | 表の期待結果と一致する |
| 同上 | 状態証明の7項目を1つずつ壊す、経路の余り、非包含 | 4.2の識別子で起点不明となり、残高を返さない |
| 同上 | 保証の5項目を1つずつ欠く。根拠が件数・手数料総額・前後のhashだけ | 欠損。照合が一致しても算出可能にならない |
| 同上 | 件数は同じで、内部のReceipt・解決項目が1件欠落、または別フォークのもの | `receipts_hash_mismatch` |
| 同上 | カタログにない種別・版の取引またはReceiptを含む | `unknown_transaction`、`unknown_receipt`。Merkle根の不一致とせず、そのブロックを区間に含む全対象を算出不能とする |
| 同上 | 高さkのブロックだけが不足 | 逆算では高さk以上、順算では高さk−1以下の対象高は算出可能のまま |
| 同上 | 未確定の起点から求めた値の再利用、2回の再利用、方向の変更、後からの確定 | 暫定を引き継ぎ、最も高い依存ブロックまでの連続を示したときだけ確定になる |
| 同上 | 算出不能と確定根拠の不足が同時にある | 両方の理由を返し、balanceはNone |
| AC-BAL-05 | パッケージだけを導入した環境。通信・ファイル・時計を禁止 | ビルドと全試験が通る |
| 同上 | 同じ区間を1、7、500ブロックで区切る。途中で構造化データへ変換して戻す | すべての出力が一致する |
| 同上 | 入力の列・集合の順序を変える | 出力が一致する |
| 同上 | 基本設計8.4の条件 | 30秒以内、追加メモリ512MiB以内 |
| 同上 | bool・float・範囲外・欠落・余分なキー | InvalidInputErrorとなり、計算を始めない |
| 同上 | 1章の依存規則、RIPEMD-160の公開試験ベクトル、参照実装の既知のアドレス | 違反がなく、一致する |
| AC-BAL-06 | Mainnet・Testnetの実チェーン固定データ | 基本設計10章の条件をすべて満たして一致する |

本書の直列化は、公式ソースとの照合で確認した。実データでの確認は基本設計11章の範囲にとどまる。送金・供給変更・回収・Secret Lockの作成と失効・レンタル料の実データでの照合は未実施であり、固定データの作成時に行う。成立しない場合は、保証範囲を縮小せず作者に判断を求める。

## 10. 基本設計との対応

| 基本設計 | 本書 |
| --- | --- |
| 2 構成と責務 | 1、2 |
| 3 対応表 | 3.2、7 |
| 4 入力契約 | 3 |
| 5 抽出 | 5.5、5.6、7 |
| 6.1 起点 | 3.4、4.2、5.4、6.4 |
| 6.2 明細の根拠 | 4.1、4.4、5.1〜5.3 |
| 7 結果の状態 | 4.3、6.2、6.3 |
| 8 復元 | 6 |
| 9 公開契約・版 | 2、6.3、7 |
| 10 検証 | 8、9 |
| 13 引継ぎ事項 | 3、5、6、7、5.4（RIPEMD-160）、8 |

## 11. 変更記録

| 日付 | 内容 |
| --- | --- |
| 2026-12-29 | 初稿 |
