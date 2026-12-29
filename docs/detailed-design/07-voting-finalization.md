# Voting・Finalization健全性（M13）詳細設計

- 状態: 案（2026-12-29作成、独立レビュー前）
- 正本: [要件定義](../requirements.md) 6.1・8.1、[基本設計](../basic-design/basic-design.md) 10章、[統計指標設計](../basic-design/metrics-design.md) 8章、[参照契約](../basic-design/reference-contract.md) 6章
- 依存: [取得](01-acquisition.md)、[統計](02-statistics.md)、[保存](03-storage.md)、[参照](04-reference.md)、[運用](05-operations.md)、[パッケージ詳細設計](../../packages/symbol-balance-reconstruction/docs/detailed-design.md)

計算式、証拠水準、4つの固定ID、成立余力の意味は正本に従い、本書では変えない。取得項目は取得設計、残高の計算はパッケージ、改訂・矛盾・現行利用可否は保存設計を正本とし、ここではM13固有の契約だけを定める。

## 1. 構成と責務

| 部分 | 責務 | 入力 | 出力 |
| --- | --- | --- | --- |
| 台帳 | 既知のアカウント、鍵操作、ノード対応を消さずに保持する | 鍵操作、報酬の宛先、Nodewatch、管理者の登録 | 候補集合、鍵の履歴 |
| 重み計算 | 対象Epochの鍵・資格・重み・W・Tを求める | 起点、明細、finalization設定 | 投票セット |
| Proof評価 | 構造の検証、収録と鍵対応の判定、4指標 | Proof、投票セット | 収録・対応の明細、指標 |
| 成立評価 | シナリオごとのA・N・U、上下限、区分 | 投票セット、シナリオ、収録の明細 | 評価 |
| パッケージ接続 | 保存済みの明細を入力の型へ変換し、結果と再開用の状態を保存する | 採用ブロック、明細、保証 | 残高、変動、品質 |

- 台帳から成立評価までの依存は一方向とする。下流の失敗で上流の採用結果を取り消さない。
- M01〜M12の処理は、M13の表・パッケージ・状態を読まない。M13は、M01〜M12の採用データとM05・M11の観測を読むだけとする。
- パッケージは公開操作だけを使う。残高の計算、別名の解決、状態証明の照合をReport側に複製しない。取得設計が行うヘッダ・取引集合・Statementの検査は、M01〜M12の採用にも使うため、Reportの取得層が自身の実装を持つ（パッケージに依存させない）。規則の正本はパッケージ詳細設計5章とし、同じ固定データで両方の結果が一致することを試験する。パッケージへ渡すときも、Reportの検査結果を根拠として渡さず、パッケージに検査させる。

## 2. 有効化と処理の対象

### 2.1 有効化

- 運用設定の `voting.enabled` を初めてtrueにして収集を開始した実行で、ネットワーク・世代ごとに有効化記録を1件作る。時刻、採用境界のH・F、対象Epoch、設定版を固定し、以後変更しない。
- 初回の取得に失敗しても有効化記録は残し、失敗した範囲を欠損とする。成功した時刻で置き換えない。無効化した期間は欠損として残し、再び有効にしても有効化記録を作り直さない。
- 境界が確定していない実行では有効化記録を作らず、試行の失敗だけを残す。有効化の要求時刻は、最初に試行した時刻とする。

### 2.2 対象Epoch

G・I・h・Bは基本設計10.9の記号とする。次の三つを区別して保存し、応答でも分ける。

| 名前 | 求め方 |
| --- | --- |
| last_finalized_epoch | 主ノードが報告した最新確定ラウンドのEpoch（取得設計4.5）。Proofの観測に使う |
| active_round_epoch | ⌊F÷G⌋+2。次に確定を進めるラウンドのEpochであり、FがEpochの最後の高なら次のEpochになる |
| height_epoch | Hの属するEpoch。1+⌈H÷G⌉（H≥2） |

- 「現在Epoch」はactive_round_epochとする。height_epochがこれより大きければ、間のEpochも現在の処理対象に加え、小さいEpochから処理する。
- 主ノードの報告した確定高がFと同じ場合は、last_finalized_epochを照合に使う。active_round_epochと等しいか、FがGの倍数でactive_round_epoch−1と等しい場合以外は、対象Epochを判定不能とし、理由 `epoch_inconsistent` を残す。報告した確定高がFと異なる場合は照合しない。
- E<3、GがIの倍数でない、G・I・Bの適用根拠がない場合は、重みを算出不能とする。

### 2.3 処理の順序

1回の実行では、運用設計2.1の区分と予算の範囲で次の順に行う。

| 順 | 処理 | 運用設計の区分 |
| --- | --- | --- |
| 1 | 採用済み区間の鍵操作を台帳へ反映、鍵期限の計算 | provisional / finalized |
| 2 | Proofの観測 | observe |
| 3 | 現在Epochの投票セット | voting_current |
| 4 | Proofの評価、成立評価、シナリオ | voting_current |
| 5 | 再計算待ちの消化 | repair |
| 6 | 過去Epochの投票セット・Proof | history |

外部取得を伴わない1・4・5は、保存済みの入力だけで完了できる。順3が予算内に終わらなければ、チャンク境界の状態を保存して次回に続ける。過去Epochの処理は、現在Epochの処理が残っている間、voting_currentの予算を使わない。

## 3. 台帳・鍵・投票セット

### 3.1 台帳

- アカウントはアドレスで識別する。追加の経路は、鍵操作の署名者、0x2143の宛先、Nodewatchの公開鍵から求めたアドレス、管理者の登録、3.4の追加候補とする。経路ごとに、初回・最終の観測と根拠を残す。
- 一度加えたアカウントは削除しない。鍵の期限切れ、資格の喪失、ノードの消失は、状態の観測として追記する。
- ノードとの対応は、確認できた公開鍵の一致だけを根拠とする。Nodewatchのmain公開鍵と一致すれば `main_key`、状態証明を得たアカウントのnode鍵と一致すれば `node_key` とする。名称や所在地からは対応付けない。一覧からの消失、到達不能、取得失敗は別の状態として記録し、投票能力の根拠にしない。

### 3.2 鍵操作と鍵の履歴

鍵操作は、ブロック、取引位置（トップレベルのindex、Embeddedのindex）、アドレス、鍵、start_epoch、end_epoch、link / unlinkで識別し、暫定と確定を分けて採用する。

投票鍵の集合は、(鍵, 開始Epoch, 終了Epoch) の集合とする。参照実装は、同じアカウントで有効期間が重なる鍵を認めない（`state/AccountPublicKeys.cpp`）。したがって、1アカウントで1つのEpochに有効な鍵は0個か1個である。重なりを検出したら矛盾 `voting_key_overlap` とする。

**逆適用**: 高さHの鍵集合から高さhの鍵集合を求めるときは、(h, H] の操作を、高さ、トップレベルのindex、Embeddedのindexの降順に戻す。

| 操作 | 戻し方 | 矛盾とする場合 |
| --- | --- | --- |
| link | 同じ (鍵, 開始, 終了) を取り除く | 集合にない |
| unlink | 同じ (鍵, 開始, 終了) を加える | 既にある、または期間が重なる |

操作の取得範囲は、取引の採用範囲と `key_links` のcoverageで確認する。操作が0件であることも、全高の取得完了を根拠とする。

### 3.3 鍵期限の評価

基準の鍵集合を明示して、Epochごとに評価する。基準は次の二つを分ける。

| 基準 | 内容 | 用途 |
| --- | --- | --- |
| voting_set | 対象Epochの参照高hの鍵集合 | 対象Epochの資格と適用鍵 |
| latest_registered | 最新の採用高での登録。証明の有無を示す | 将来の期限 |

| 項目 | 計算 |
| --- | --- |
| effective_key | 開始≦E≦終了 の鍵。なければなし |
| remaining_epochs | 終了−E+1。適用鍵がなければnull |
| contiguous_until_epoch | 適用鍵の終了から、開始が前の終了+1である鍵を順にたどった最後の終了 |
| first_gap_epoch | contiguous_until_epoch+1。Eに適用鍵がなければE |
| key_state | 下表 |

| key_state | 条件 |
| --- | --- |
| valid | Eに有効な鍵がある |
| expired | 有効な鍵がなく、終了<Eの鍵がある。E以後に始まる鍵はない |
| gap_before_next | 有効な鍵がなく、開始>Eの鍵がある |
| none_registered | 鍵が1件もないことを確認した |
| unknown | 鍵の情報が未取得、不正、矛盾 |

- 単一の鍵の期限切れは鍵ごとの状態、有効鍵の喪失はアカウントの状態とし、別に返す。
- 期限接近は、contiguous_until_epoch−E+1が、設定値 `expiry_notice_epochs`（初期14・60）以下になったこととする。後続鍵で連続する場合は接近としない。
- 鍵期限の評価は、重み・W・T・網羅性の確認を待たない。暦日への換算は返さない。

### 3.4 投票セットの作成

対象Epoch Eごとに、基本設計10.9.1の手順を次の状態で進める。状態は保存設計の作業範囲 `voting_scope` に対応する。

| 状態 | 条件・処理 | 次の状態 |
| --- | --- | --- |
| waiting_reference | 主ノードの最新高がh+Iに達していない | h+I以上になれば collecting |
| collecting | 候補を集め、一括取得の現在状態で絞る。絞り込みで除いたアカウントと理由を残す | anchoring |
| anchoring | 残った候補の状態証明を取得する（取得設計5.9）。起点高はh+I以上とする | 全候補の状態証明が揃えば awaiting_adoption |
| awaiting_adoption | 状態証明は最新高の付近でしか得られないため、起点高は取得時の境界Pより上になり得る。その間は保留し、起点として使わない。後の実行でPが起点高以上になり、証明のブロックhashが採用ブロックと一致すれば起点とする。一致しない候補は証明を取り直す | 全候補の起点が使えれば rewinding、取り直しがあれば anchoring |
| rewinding | 起点の最大高からhまで、1チャンクずつパッケージで抽出・逆算し、状態を保存する。対象高はh+Iとhとする | hに達すれば checking |
| checking | 3.5の網羅性を確認する | 一致なら adopted、不一致なら expanding |
| expanding | 候補の収集範囲を過去へ1区間（1回2000高さ）広げ、増えた候補だけをanchoringから処理する | 増えた候補がないまま有効化記録の収集下限に達すれば mismatched |
| adopted | 資格・重み・W・Tを採用する | 入力が変われば再計算待ち |
| mismatched | 件数と合計の差、調べた範囲を記録し、重み・W・Tを欠損とする | 新しい候補・明細・設定・管理者の指示で collecting |

- 保留中の起点は、次の実行の収集で境界が進むのを待つ。待つためだけの再取得や、境界の引上げをしない。
- 一部の候補の起点・明細が得られない場合も、他の候補の処理は進める。checkingでは不成立（`candidate_evidence_missing`）とし、Wを確定しない。
- rewindingで得た (h, h+I] の変動から、純変動が負のブロックを持つアカウントを求める。この区間で鍵を解除したアカウントと合わせ、候補になければ加えて起点を取得する。加えたアカウントが現在も過去も鍵を持たないと確認できれば除く。
- 新しい候補の逆算では、保存済みの変動を使い、同じ高さを再取得しない。
- 複数の候補の起点高が異なってよい。未確定の起点を使った結果は暫定とする。
- 過去Epoch E−1を続けて求めるときは、Eの再開用の状態を `new_origin` として渡し、hから過去へ続ける。候補には、E−1で必要になるアカウントを加える。

**パッケージへの変換**: 入力は、保存済みの採用データから次のとおり作る。欠けた項目を既定値で補わず、パッケージの `None` または取得失敗として渡す。

| パッケージの入力 | Reportの値 |
| --- | --- |
| ProtocolContext | 対象の高さに適用される設定版（取得設計6.3）と世代。根拠識別子は設定版と項目名 |
| BlockRecord | 採用ブロック、ヘッダの全項目、取引・Statement（取得設計5.8） |
| ContentAssurance.source = official_node_storage | source_registeredが成立 |
| 同 acquisition = complete_range_read | complete_readが成立 |
| 同 block_binding = merkle_and_parent_binding | block_boundが成立 |
| 同 field_completeness = typed_fields_and_embedded_sequence | fields_completeが成立 |
| FinalityEvidence | 採用境界Fの高さ・hash。finality_linksは採用済みのヘッダ |
| StateProofOrigin | 使用できる状態の状態証明 |
| ResumeState | voting_work_statesに保存した状態 |

四条件の一つでも成立しない高さでは、ContentAssuranceを作らない。`other_stated` とAssertedOriginはReportから使わない。

### 3.5 網羅性の確認

基本設計10.9.2の(a)・(b)を別々に記録する。

| 項目 | (a) | (b) |
| --- | --- | --- |
| 高さ | h | h+I |
| 鍵の有効性を見るEpoch | E−1 | E |
| 候補の集計 | 残高がB以上で有効な鍵を持つものの件数と合計。除外条件は適用しない | 同左 |
| 照合値 | その高さの採用ブロックのvoting_eligible_accounts_countとtotal_voting_balance | 同左 |

- 各結果は `unverified` / `matched` / `mismatched` とし、件数差・残高差・調べた候補の範囲を付ける。両方が `matched` の場合だけ、投票セットの網羅性を `matched` とする。どちらかが `mismatched` なら `mismatched`、それ以外は `unverified` とする。
- 照合値は、ヘッダ検査が成立した採用ブロックの値だけを使う。
- 件数だけ、または合計だけの一致は `mismatched` とする。集計がヘッダ値を超えた場合も `mismatched` とし、根拠の矛盾として候補別に調べる。

### 3.6 資格・重み・W・T

| 項目 | 規則 |
| --- | --- |
| 適用設定 | finalization設定（Size、Threshold、TreasuryReissuanceEpoch、除外アドレス）は、対象Epochを覆う登録済みの版を1つだけ使う。G・I・Bは高さh+Iに適用される設定版とし、hとh+Iで値が異なれば算出不能とする |
| 資格 | `eligible`、または次の理由: `balance_below_minimum`、`no_effective_key`、`excluded_by_setting`。根拠が不足すれば `undetermined` |
| 個別重み | eligibleならhの残高。それ以外の確定した理由なら重みを持たない（null）。undeterminedはnullと理由 |
| W | 網羅性がmatchedで、undeterminedが0件の場合だけ、eligibleの重みの合計 |
| T | Wと設定が揃う場合だけ、⌊W×Threshold÷Size⌋。整数で計算する |
| 共有鍵 | 複数のeligibleが同じ適用鍵を持つ場合、全員をWに加え、各員に `shared_key` を付ける |

W=0、設定の未登録、網羅性の未確認・不一致では、W・Tをnullとし、理由を付ける。前のEpochの値や推定値で埋めない。

### 3.7 確定状態と無効化

- 投票セットは、h、h+I、全起点、依存する全区間が確定チェーンに連続するとパッケージが判定した場合だけ確定とする。それ以外は暫定とする。
- 暫定の結果は、Fが進んだときにパッケージの確定状態の再判定だけを行う。hashが同じなら、値を計算し直さず、確定の新しい改訂を採用する。
- 依存するブロックのhashが変わった場合、矛盾の登録、取得元登録の失効、設定の訂正があった場合は、6.3の依存に従って再計算待ちにする。

## 4. Proof

### 4.1 取得の対象

| 対象 | 時期 |
| --- | --- |
| last_finalized_epoch | 最新確定ラウンドの (Epoch, Point, 高, hash) が、採用済みのProofと異なるとき |
| 完了したEpoch | last_finalized_epochが進んだとき、直前のEpochを再取得する |
| 欠損したEpoch | 有効化記録以後は repair、以前は history の予算で、新しい方から |

- 404は `source_unavailable`（取得元で利用不能）とする。ただし、対象Epochがlast_finalized_epochより後なら `confirmed_absent`（存在しないことを確認）、確定ラウンドの根拠がなければ `existence_unknown` とする。通信の失敗は `failed`、未試行は `not_acquired` とする。
- 途中で観測したPointのProofと、完了後のProofは、別の観測として両方を残す。観測しなかったPointは補わず、Pointの総数を収録数として示さない。

### 4.2 構造の検証

次をすべて満たせば `consistent`、一つでも反すれば `invalid`、照合に必要なブロックが未採用なら `unverified` とする。

1. 版が1で、Epochが要求と一致し、Pointが1以上である。
2. 高さがEpochの範囲 [(E−2)×G, (E−1)×G] にある。下端は、直前のEpochで確定した高さを繰り返すProofのために含める。
3. 全グループの段階が0（Prevote）または1（Precommit）で、hashと署名が1件以上ある。
4. Precommitの各グループのhashは1件で、高さがProofの高さ以上のものが1件以上ある。
5. Proofの (高さ, hash) が、採用済みの確定ブロックと一致する。Fより上なら `unverified` とし、採用後に再評価する。

- 5の不一致は、取得元と採用チェーンの矛盾として登録する。Proofのhashが採用チェーンと異なるだけでは、チェーン側の採用を取り消さない。
- 参照実装は、子孫への投票も含めた重みで確定ブロックを選ぶ（`extensions/finalization/src/chain/RoundContext.cpp`）。このため、Proofの (高さ, hash) を直接指すPrecommitがないことだけでは不正としない。この場合、標準の対象への直接の収録は0件になる（4.3）。
- Prevoteのグループに、採用チェーンと異なるhashがあっても不正としない。別の投票対象として残す。
- 同じグループの中で、同じroot公開鍵の署名が複数あれば1件に数え、重複の件数を残す。

### 4.3 評価単位と投票対象

評価単位は、ネットワーク・世代・Epoch・Point・段階・投票対象とする。投票対象は (高さ, hash) で表し、標準の対象をProofの (高さ, hash) とする。

- メッセージのi番目のhashの高さは、先頭の高さ+iとする。標準の対象の高さ・hashを直接含むメッセージの署名だけを、その対象への収録とする。
- 標準の対象を含まないメッセージは、グループごとに別の投票対象として保存する。標準の件数・重みに加えない。より高いブロックへの投票を、下位のブロックへの支持として数えない。このため、標準の値は「対象を直接含む収録」であり、参照実装が子孫の投票も含めて数える支持重みとは異なることを、指標の制約として示す。
- 同じ段階で、一つの鍵が複数のグループに現れても、評価単位ごとに1回だけ数える。段階・投票対象・Pointをまたいで合計しない。

### 4.4 収録・鍵対応・署名検証

署名ごとに、root側の `parentPublicKey` を、対象Epochの投票セット（参照高h、Epoch Eの適用鍵）と照合する。`bottom` の鍵は対応付けに使わない。参照実装が重みを引く鍵も、root側の鍵である（`extensions/finalization/src/model/FinalizationMessage.cpp`）。

| 鍵対応 | 条件 |
| --- | --- |
| confirmed | 適用鍵が一致する候補が1件だけで、その鍵集合が3.2の根拠を持つ |
| unknown | 一致なし（`no_matching_key`）、複数のeligibleが共有（`shared_key`）、一致したが資格がない（`matched_ineligible`） |
| unconfirmed | 投票セットの鍵が未取得・再計算待ち、またはProofの構造がconsistentでない |

- 網羅性がmatchedになる前でも、上の条件を満たす対応をconfirmedとする。ただし、未知のアカウントが同じ鍵を持つ可能性が残るため、指標の完全性を `unverified`、理由を `uniqueness_unverified` とする。後に共有が判明したら、unknownへ改訂する。
- 署名検証の状態は、初期版では常に `not_performed` とする。検証を実装するときのために、`succeeded`、`unavailable_insufficient`、`unavailable_unsupported`、`failed` を予約する。

アカウントごとの収録は、参照契約6.2の条件を次の順に判定する。

| 判定 | 条件 |
| --- | --- |
| undetermined | Proofが取得済み・consistentでない、対象アカウントの適用鍵を確認できない、または適用鍵を他のeligibleと共有している |
| recorded | 適用鍵の署名が、評価単位に収録されている |
| not_recorded | 上のどちらでもない |

適用鍵がないことを確認したアカウントは、収録の判定対象にしない（`not_applicable`）。

### 4.5 4つの固定指標

| ID | 値 |
| --- | --- |
| `voting.proof_recorded_key_matched_account_count` | 評価単位で、recordedかつconfirmedのアカウント数 |
| `voting.proof_recorded_key_matched_weight` | 同じ対象の個別重みの合計 |
| `voting.signature_verified_key_matched_account_count` | 初期版はnull、署名検証 `not_performed` |
| `voting.signature_verified_key_matched_weight` | 同上 |

- 件数と重みの品質は別に付ける。重みが不明な対象が1件でもあれば、重みの値をnullとし、不明の件数を示す。既知の部分の合計は、下限として根拠に示し、指標の値にしない。
- 鍵対応がunknownの署名があれば、件数と理由を付け、完全性を `partial` とする。対象の署名が1件もないことを確認できた場合だけ0とする。Proofが未取得・不正・未確認ならnullとする。
- 確定状態は `not_applicable` とし、観測であることと、取得元を信頼した値であることを付ける。

## 5. 成立評価とシナリオ

### 5.1 評価の単位

評価は、対象Epoch、評価対象時点、段階（段階を分けない場合はnull）、シナリオとその版、投票セットの改訂で識別する。評価対象時点（evaluated_for_ms）、評価の実行時刻、入力の観測時刻を別に保存する。現在Epochの評価対象時点は、その実行で採用した境界Hの観測時刻とする。

### 5.2 分類

1. 投票セットの網羅性・W・Tが揃わなければ、A・N・U、上下限、余力、不足をすべてnullとし、区分を `not_computable` とする。
2. eligibleのアカウントを、シナリオの明示した一覧、次に参加の仮定、の順に分類する。どれにも該当しなければUとする。1アカウントは一つの分類だけに入る。
3. `shared_key` のアカウントは、明示した一覧に含まれていてもUとする。
4. A・Nの各アカウントに、分類の根拠（`observation` / `assumption`）、根拠の観測時刻、有効な範囲を残す。
5. A+N+U=Wを検査する。成立しなければ内部異常とし、採用しない。

根拠となる観測がない場合の既定は、全員をUとする。到達不能、一覧からの消失、未収録、鍵期限の接近ではNにしない。有効な鍵、過去の収録、到達可能ではAにしない。対象Epochに適用鍵がないアカウントは母集団の外にあるので、Nにも入れない。

### 5.3 計算と区分

L=A、H=A+U、余力 [L−T, H−T]、不足 [max(0, T−H), max(0, T−L)] とし、すべて整数で保存する。余力は負の値を取る。

| 区分 | 条件 |
| --- | --- |
| satisfied_under_assumption | L≥T |
| unsatisfiable_under_assumption | H<T |
| depends_on_unknown | L<T≤H |
| not_computable | 5.2の1に該当 |

比率は、分子・分母の整数で返す。区分の判定に比率を使わない。

### 5.4 シナリオの仮定

シナリオは次の固定項目だけで表す。未知の項目、式、コードを受け付けない。

| 項目 | 値 | 意味 |
| --- | --- | --- |
| participation | `none` / `recent_recorded` | recent_recordedは、直近の収録・鍵対応確認済みアカウントが再び参加できると仮定してAに入れる |
| recent_epochs | 1〜10 | recent_recordedで見る、対象Epochの直前のEpoch数。対象Epoch自身の収録も含む |
| recent_stage | `prevote` / `precommit` / `both` | 収録を求める段階。bothは両方の収録を要する |
| assumed_available | アドレスの列 | 参加できると仮定してAに入れる |
| assumed_unavailable | アドレスと理由の列 | 参加できないと仮定してNに入れる |
| key_renewal | `registered_only` | 評価時点で登録済みの鍵だけを使い、今後の更新はないと仮定する |
| future_balance | `none` / `hold_latest` | hold_latestは、将来Epochの残高を最後に採用した値のまま据え置く |
| horizon_epochs | 0〜400の列 | 現在Epochからの差。0は現在Epoch |

- assumed_availableとassumed_unavailableの重複は、登録時に拒否する。明示した一覧は、participationより優先する。
- recent_recordedは、過去の重みを使わない。該当するアカウントについて、対象Epochの重みと適用鍵で評価し直す。対象Epochで資格がなければAに入れない。Proofの欠損で判定できないアカウントはUとする。
- 初期の登録は `evidence_only`（participation=none、horizon=0）と `no_renewal`（participation=none、key_renewal=registered_only、future_balance=hold_latest）の2つとし、定義とともに版1で導入する。recent_recordedを使うシナリオは、管理者が登録したときだけ評価する。

### 5.5 期限の影響（将来Epoch）

対象Epoch E'が現在Epochより後で、投票セットをまだ確定できない場合に行う。

| 入力 | future_balance=hold_latestのときの値 |
| --- | --- |
| 母集団 | 最後に網羅性がmatchedになった投票セットの作成で、残高と鍵の根拠を得た全候補 |
| 残高 | 同じ投票セットの、h+Iの残高。B以上のものだけを使う |
| 鍵 | 最新の採用高までの鍵操作を適用した登録鍵のうち、E'に有効なもの |
| 除外・Size・Threshold | E'を覆う登録済みのfinalization設定 |

- W・T・A・N・Uを上の入力から計算し直す。現在のWから期限切れの重みを引く方法は使わない。母集団から外れたアカウントをNに入れない。
- 結果は確定した投票セットと別の種類（`projected`）とし、`voting.total_weight` などの実績の系列に混ぜない。仮定、据え置いた高さ、母集団の範囲を付ける。
- 候補にないアカウントが、後から有資格になる可能性は排除できない。仮定 `population_held` として必ず示す。
- future_balance=none、設定がE'を覆わない、matchedの投票セットがない、のいずれかなら、重みの評価は `not_computable` とする。その場合も鍵期限は3.3で提供する。
- E'の投票セットが確定した後も、過去の試算は書き換えない。実績の評価とは別の系列として参照できる。

### 5.6 観測事実

統計設計7章の識別・改訂・取消の規則に従い、次を追加する。条件はすべて固定条件とし、Epochの閾値だけを設定から得る。

| event_type | 条件 | 安定キーに加える項目 |
| --- | --- | --- |
| voting_key_linked、voting_key_unlinked | 採用した鍵操作 | 取引位置、鍵、期間 |
| voting_key_expiry_approaching | 3.3の期限接近に初めて該当 | アドレス、閾値、contiguous_until_epoch |
| voting_key_gap | 有資格だったアカウントに、有効な鍵のないEpochが生じた | アドレス、最初の空白Epoch |
| voting_proof_inclusion_changed | 完了したEpochの最終Proofで、recordedとnot_recordedが前の完了Epochから変わった。undeterminedを挟む場合は作らない | アドレス、段階、両Epoch |
| voting_evaluation_changed | 同じシナリオ版で、評価区分が前の採用評価から変わった | シナリオ、Epoch、両評価の参照 |
| voting_data_unavailable | 必要な入力の取得不能・欠損が始まった、または解消した | 対象、Epoch、理由 |

評価・Proofに基づく事実は、値の根拠が観測・評価であることを示し、確定状態を `not_applicable` とする。意味の解釈と通知は利用側の責務とする。

## 6. 保存

型の略記、STRICT、外部キー、run_id、正準digestは保存設計に従う。列は契約上必要なものを示す。

### 6.1 取得根拠

採否にかかわらず残す。更新は、同じ観測の処置の追記だけとする。

| テーブル | 列・キー |
| --- | --- |
| voting_activations | generation_id B PK/FK, requested_at_ms I, run_id T, height I, finalized_height I, active_epoch I, settings_version I, first_success_run_id T nullable |
| voting_state_proofs | state_proof_id I PK, generation_id B, address B, height I, block_hash B, account_state_json J, merkle_path B, header_json J, subcache_roots_json J, node_id I, observed_at_ms I, run_id T, check_result T, check_code T nullable, use_state T (awaiting_adoption/usable/replaced), content_digest B, UQ(generation_id,address,height,content_digest) |
| voting_state_screenings | run_id T, generation_id B, epoch I, address B, has_voting_key I nullable, result T (kept/dropped/failed), reason T, observed_at_ms I, PK(run_id,epoch,address) |
| finalization_proof_fetches | fetch_id I PK, generation_id B, requested_epoch I, node_id I, run_id T, observed_at_ms I, acquisition T, reason T nullable, proof_id I FK nullable |
| finalization_proofs | proof_id I PK, generation_id B, epoch I, point I, version I, height I, block_hash B, content_digest B, first_seen_at_ms I, UQ(generation_id,epoch,content_digest) |
| finalization_proof_groups | proof_id I FK, group_index I, stage I, start_height I, hashes_json J, PK(proof_id,group_index) |
| finalization_proof_signatures | proof_id I FK, group_index I, signature_index I, root_public_key B, root_signature B, bottom_public_key B, bottom_signature B, PK(proof_id,group_index,signature_index) |
| balance_block_inputs | block_id I PK/FK, statements_json J, transactions_json J, assurance_json J, checks_json J, run_id T, converted I |

- 同じ内容のProofは、取得のたびにfetchesへ1行を加え、proofsを増やさない。
- balance_block_inputsは、取得設計5.8の明細を、パッケージへ渡す形で保持する。取引本文と、残高に関係しない項目は含めない。

### 6.2 採用データ

| テーブル | 列・キー |
| --- | --- |
| voting_accounts | generation_id B, address B, public_key B nullable, first_seen_at_ms I, last_seen_at_ms I, label T nullable, PK(generation_id,address) |
| voting_account_sources | generation_id B, address B, source_kind T (key_operation/harvest_receipt/nodewatch/admin/decrease_scan), first_evidence_json J, last_evidence_json J, PK(generation_id,address,source_kind) |
| voting_key_operations | operation_id I PK, block_id I FK, transaction_index I, embedded_index I nullable, address B, voting_public_key B, start_epoch I, end_epoch I, action T (link/unlink), operation_key B UQ |
| voting_node_links | link_id I PK, generation_id B, address B, node_public_key B, link_kind T (main_key/node_key), observed_at_ms I, state T (present/absent/unreachable/unknown), evidence_json J, link_key B UQ |
| balance_changes | block_id I FK, change_index I, event_id T, address B, mosaic_id T, amount T, position_json J, evidence_kind T, PK(block_id,change_index) |
| balance_change_blocks | block_id I PK/FK, mosaic_id T, package_version T, rules_version T, catalog_version T, impediments_json J, evidence_json J, content_digest B |
| finalization_settings | network_identifier I, generation_id B, version I, start_epoch I, end_epoch I nullable, size I, threshold I, treasury_reissuance_epoch I nullable, excluded_addresses_json J, evidence_json J, action_id T, registered_at_ms I, PK(generation_id,version) |
| voting_scenarios | scenario_id T, version I, assumptions_json J, valid_from_epoch I nullable, valid_to_epoch I nullable, enabled I, action_id T, registered_at_ms I, PK(scenario_id,version) |
| source_registrations | registration_id T PK, generation_id B, node_public_key B, node_version T, start_height I, end_height I nullable, state T (active/ended/revoked), revoked_ranges_json J, action_id T, registered_at_ms I |
| voting_work_states | generation_id B, epoch I, state T（3.4）, candidate_digest B, resume_state_json J nullable, scanned_from_height I nullable, reasons_json J, updated_run_id T, PK(generation_id,epoch) |

- 鍵操作の確定状態は、所属するブロックの採用状態から得る。別に持たない。
- balance_changesには、harvesting mosaicの全アカウントの変動を残す。後から加わる候補の逆算と再検証に使う。変換が終わり、内容のdigestを確認した後だけ、balance_block_inputsのconvertedを1にする。

### 6.3 派生結果と依存

投票セット、Proof評価、成立評価の改訂は、共通の表で管理する。

| テーブル | 列・キー |
| --- | --- |
| voting_results | result_id I PK, generation_id B, kind T (voting_set/projected_set/proof_evaluation/evaluation/key_status), subject_key B, subject_json J, UQ(kind,subject_key) |
| voting_result_revisions | revision_id I PK, result_id I FK, revision I, run_id T, adopted_at_ms I, state T (adopted/revoked), finality T, definition_version I, values_json J, quality_json J, evidence_json J, input_digest B, content_digest B, UQ(result_id,revision), UQ(result_id,revision_id) |
| voting_result_heads | result_id I PK/FK, revision_id I, FK(result_id,revision_id) |
| voting_result_inputs | revision_id I FK, input_index I, input_kind T, stable_key_json J, input_revision I nullable, input_digest B, PK(revision_id,input_index) |
| voting_set_members | revision_id I FK, address B, eligibility T, reason T nullable, effective_key B nullable, key_start_epoch I nullable, key_end_epoch I nullable, balance_reference T nullable, balance_importance T nullable, weight T nullable, shared_key I, restoration_json J, PK(revision_id,address) |
| proof_account_results | revision_id I FK, stage I, target_key B, address B, inclusion T, key_match T, signature_verification T, weight T nullable, reason T nullable, PK(revision_id,stage,target_key,address) |
| proof_signature_matches | revision_id I FK, proof_id I, group_index I, signature_index I, key_match T, address B nullable, reason T nullable, PK(revision_id,proof_id,group_index,signature_index) |
| evaluation_members | revision_id I FK, address B, class T (A/N/U), basis T, weight T, evidence_json J, PK(revision_id,address) |

subjectは次のとおりとする。

| kind | subject |
| --- | --- |
| voting_set | Epoch |
| projected_set | Epoch、シナリオと版、基準にした投票セットの改訂 |
| proof_evaluation | Epoch、Point、投票対象の種別 |
| evaluation | Epoch、段階、シナリオと版、評価対象時点 |
| key_status | Epoch、アドレス、鍵集合の基準 |

restoration_jsonは、起点の由来・高さ・hash、復元区間、確定状態、明細の根拠の種別、保証の識別子、パッケージの4つの版を持つ（参照契約6章）。

依存は次の向きだけとし、入力が変わったら、同じトランザクションで下流のすべてを再計算待ちにする。

| 変わった入力 | 再計算待ちにする対象 |
| --- | --- |
| ブロックのhash・改訂、Statement・取引の矛盾 | そのブロックの変動、その高さを依存区間に含む投票セット、以下の下流 |
| 状態証明の不採用、取得元登録の失効 | それを根拠とする投票セット、以下の下流 |
| 鍵操作の採用・取消 | 区間に含む投票セット、key_status、projected_set、以下の下流 |
| finalization設定・G・I・Bの訂正 | 適用範囲の投票セット、projected_set、以下の下流 |
| パッケージの採用版 | 管理者が指示した範囲だけ。旧改訂は旧版のまま残す |
| 投票セット | 同じEpochのProof評価、評価、そのセットを基準にしたprojected_set |
| Proof・構造の再判定 | そのProofの評価、recent_recordedで参照する評価 |
| シナリオの新しい版 | その版の評価だけ。旧版の評価は変えない |

評価の下流は観測事実だけである。M01〜M12の結果はこの依存に含めない。

### 6.4 原子性・再開

- 1チャンクの逆算では、balance_changes、balance_change_blocks、converted、voting_work_statesの再開用の状態を、同じトランザクションで更新する。途中で終了したら、旧状態か新状態のどちらかになる。
- 投票セットの採用では、改訂、メンバー、入力、head、下流の再計算待ち、作業状態を、同じトランザクションで更新する。採用の直前に、入力の改訂・設定・矛盾を読み直し、変わっていれば採用せずに計算し直す（保存設計6.2）。
- 再開用の状態は、パッケージの `to_plain` の結果を、書き換えずに保存する。読込みで例外になった場合、またはパッケージの版が変わった場合は、状態を捨てて、保存済みの起点と明細から計算し直す。
- 同じ入力の再実行では、content_digestが同じなら改訂を作らない。Epochや評価の重複を作らない。

### 6.5 保持

- 6.1〜6.3の全表を無期限で保持する。例外はbalance_block_inputsだけで、converted=1で、依存する矛盾と再計算待ちがなく、取引明細の保持期限を過ぎた行は、管理者の明示的なpurgeで削除できる。
- 再検証に必要なブロックヘッダ・hash・変動・状態証明・根拠は、取引明細と別に保持するため、120日の取引明細の削除によって失われない。変動への変換が終わっていない範囲の取引明細は削除しない。
- 削除した明細が必要な再計算（規則版の変更など）は、再取得できなければ算出不能とし、旧改訂を残す。
- 容量不足では削除で空けず、運用設計5章に従って停止する。

## 7. 異常の局所化

| 事象 | 影響 | 続けるもの |
| --- | --- | --- |
| 状態証明・明細・保証の不足 | そのアカウントの重み、網羅性、W・T、評価 | 鍵期限、Proofの保存、件数の指標、他のEpoch |
| パッケージの算出不能・非対応・例外 | 同上。例外は `package_error` とし、チャンクを採用しない | 同上 |
| finalization設定の未登録 | 資格の除外判定、T、評価 | 残高、網羅性、鍵期限、Proof |
| Proofの取得失敗・不正 | その評価単位、recent_recordedの該当アカウント（U） | 投票セット、evidence_onlyの評価 |
| 網羅性の不一致 | そのEpochの重み・W・T・評価 | 直前のEpochの採用値（対象Epochを明示） |
| Nodewatchの失敗 | ノード対応、候補の追加経路 | 他の経路 |
| ネットワーク・世代・確定チェーンの停止 | 運用設計5.1に従う | 保存済みの参照 |

M13の失敗を理由に、チェーン・観測の停止状態、M01〜M12のカーソル・採用・品質を変えない。M13の処理の例外は、M13の作業区分の境界で捕捉し、実行全体の失敗にしない。DBの破損・容量不足は共通の障害として扱う。

## 8. 指標カタログ

定義版はすべて1とする。対象の列は、値の識別に必要な項目を示す。重みと余力の単位はatomic_unitとし、harvesting mosaicのIDを付ける。

| 指標ID | 値 | 対象 |
| --- | --- | --- |
| voting.key_remaining_epochs | 3.3のremaining_epochs | Epoch、アドレス、基準 |
| voting.key_contiguous_until_epoch | 同contiguous_until_epoch | 同上 |
| voting.key_first_gap_epoch | 同first_gap_epoch | 同上 |
| voting.known_account_count | 台帳のアカウント数 | 観測時点 |
| voting.eligible_account_count | 有資格の件数 | Epoch |
| voting.account_weight | 個別重み | Epoch、アドレス |
| voting.total_weight | W | Epoch |
| voting.required_weight | T | Epoch |
| voting.proof_recorded_key_matched_account_count ほか3件 | 4.5 | Epoch、Point、段階、投票対象 |
| voting.available_weight | A | Epoch、段階、シナリオ、時点 |
| voting.unavailable_weight | N | 同上 |
| voting.unknown_weight | U | 同上 |
| voting.margin_lower、voting.margin_upper | L−T、H−T | 同上 |
| voting.shortfall_lower、voting.shortfall_upper | max(0,T−H)、max(0,T−L) | 同上 |

- voting.eligible_account_countは、網羅性がmatchedの場合だけ完全とする。それ以前は値をnullとする。
- 評価区分は数値の指標にせず、評価の項目として返す。
- 将来の試算は、同じIDに `basis=projected` を付け、実績（`basis=adopted`）と別の系列にする。既定の検索では実績だけを返す。
- 期間での合計・平均を提供しない。同じ指標・同じ対象の、Epoch別・時点別の系列だけを提供する。

M13で追加する理由コードは次のとおりとする。取得・照合の理由コードは取得設計7.3を使う。

| 分類 | コード |
| --- | --- |
| Epoch・設定 | epoch_inconsistent、epoch_not_supported、reference_not_reached、voting_settings_missing |
| 網羅性・重み | coverage_not_verified、coverage_mismatch、candidate_evidence_missing、balance_not_computable、zero_total_weight、package_error |
| 鍵 | voting_key_overlap、voting_key_history_mismatch、no_matching_key、shared_key、matched_ineligible、uniqueness_unverified |
| Proof | proof_not_acquired、proof_block_unverified、weight_unknown、signature_verification_not_performed |
| 評価 | population_held、future_input_missing、scenario_not_applicable |

## 9. 参照との接続

操作・応答の形式は[参照設計](04-reference.md) 9章を正本とする。保存側は、同じ読取りトランザクションで、結果のhead、入力の再計算待ち、矛盾、取得状態を返す。現行利用可否の判定は保存設計6.7と同じ順とする。

- 投票セットが再計算待ちの間、その値と、依存する重み・評価を現行値として返さない。旧改訂は、参照IDを指定した場合だけ返す。
- 直前のEpochの採用値を、対象Epochの値の代わりにしない。
- 最新の取得試行、最後の有効な観測、対象Epochの採用値を別の項目で返す。

## 10. 検証条件

| 受入条件 | 条件 | 期待結果 |
| --- | --- | --- |
| AC-09 | ノードの消失、資格の喪失、期限切れ、連続する後続鍵、空白のある後続鍵、鍵情報の未取得 | 記録が残り、3.3のkey_stateと各値が一致する。未取得はunknown |
| AC-09 | 有効化直後の取得失敗、無効化と再有効化 | 有効化記録が変わらず、失敗・無効の期間が欠損になる |
| AC-09 | 容量不足による停止と容量の追加 | 行を削除せず、参照でき、再開後に取得可能な欠損だけが補われる |
| AC-10 | 要件8.1の例（重み30・40、検証なし） | 件数2・重み70。署名検証の2指標はnullと `not_performed` |
| AC-10 | 段階・投票対象が異なるグループ、同じ署名の重複、同じ鍵が2グループにある | 評価単位ごとに1回だけ数え、混算しない |
| AC-10 | 対応なし、共有鍵、資格のない一致、投票セットの未取得 | 4.4の状態と理由になり、件数に入らない |
| AC-10 | 共有鍵のアカウント、Proof不正、鍵が未確認 | 収録はundeterminedで、not_recordedにならない |
| AC-10 | 全Precommitが、Proofのブロックの子孫を指す | 構造はconsistent、直接の収録は0件。制約を示し、支持なしと表示しない |
| AC-10 | 404、通信失敗、未来のEpoch、根拠なし | 4.1の4状態を区別する |
| AC-10 | 同じEpochの途中Proofと後続Proof、同じ内容の再取得 | 両方の観測が残り、同じ内容では増えない |
| AC-10 | Proofのブロックが未確定から確定になる、採用チェーンと異なる | unverifiedからconsistentへ改訂される。後者は矛盾として登録し、チェーンの採用は変わらない |
| AC-11 重み | Mainnet・Testnetの実データ | (a)・(b)がmatchedになり、W・Tが基本設計10.9.4と同じ方法の期待値に一致する |
| AC-11 重み | FがEpochの最後の高、その1つ前、その1つ後 | active_round_epochが2.2のとおりになる |
| AC-11 重み | h・h+Iのちょうどの高さ、残高がBちょうど・B−1、W×Threshold÷Sizeが割り切れない | 境界の内外と切捨てが正しい |
| AC-11 鍵操作 | (h, H] にlink・unlink（Embedded、同じブロックで両方） | 逆適用した集合が操作前と一致する。順序を変えた入力でも同じ |
| AC-11 異常 | 候補の漏れ3種（E−1だけの鍵、Eからの鍵、hの後に残高減） | 前の2つは(a)または(b)がmismatchedになり、3つ目は追加候補で補われる |
| AC-11 異常 | 件数だけ、合計だけの一致。集計がヘッダ値を超える | mismatched |
| AC-11 異常 | 除外アカウントあり、設定の未登録、h+I未到達、W=0 | 除外は(a)・(b)に含めWに含めない。他はW・T・評価がnull |
| AC-11 起点 | 起点高が取得時のPより上。次の実行で採用、または別のhashで採用 | 採用までは使わず、W・Tはnull。前者は取り直さずに使い、後者は取り直す |
| AC-11 保証 | 基本設計10.10の取引の保証の各条件 | 欠損となり、評価がnot_computable |
| AC-11 評価 | 要件8.1の7例 | 上下限・余力・不足・区分が一致する |
| AC-11 評価 | 過去の収録重みがある、全ノードが到達不能 | evidence_onlyでは全員がUのまま |
| AC-11 評価 | recent_recordedで、収録したアカウントの現在の重みが過去と異なる、資格を失った | 対象Epochの重みを使う。資格がなければAに入らない |
| AC-11 期限 | 期限切れで母集団が減る将来Epoch | W・Tを計算し直し、期限切れの重みがNに入らない |
| AC-11 期限 | 設定がE'を覆わない、matchedのセットがない | 重みはnot_computable。鍵期限は返す |
| 確定・改訂 | 暫定の起点で採用した後に、同じhashで確定、別のhashに変化 | 前者は値が同じ確定改訂。後者は下流がすべて再計算待ちになり、旧値を現行値として返さない |
| 再開 | 各チャンク・各採用の途中で強制終了 | 中断しない場合と同じ結果になり、改訂が増えない |
| 再計算 | 通信を禁止して、保存済みの入力から再計算 | 採用済みの内容と同じdigestになる |
| 保持 | 取引明細のpurge後に、評価の参照と再検証 | 根拠をたどれる。未変換の範囲はpurgeが拒否される |
| 非波及 | M13の全処理で例外を発生させる | M01〜M12の採用結果が、M13を無効にした場合と同じ |
| 優先 | 過去Epochの未処理が大量にある状態で、新しいEpochに進む | 現在Epochが先に処理され、過去Epochも運用設計2.3の機会を得る |

次は実装の受入時に確認する（未実施）。Report運用環境での状態証明・ブロック・Proofの取得、取得元の保証条件、実際に使うfinalization設定の値、Mainnet・Testnetで1 Epoch以上の正常系（基本設計10.4・10.10）。鍵操作の逆適用と、除外アカウントを含む母集団は、該当する実データが得られるまで仮想データでの確認にとどまる。成立しない場合は、完成とせずにユーザーへ示す。

## 11. 要件・基本設計との対応

| 要件・基本設計 | 本書 |
| --- | --- |
| VOT-01 / 02 / 03 | 3.1〜3.3、6.1、6.2、6.5 |
| VOT-04 | 4 |
| VOT-05 | 3.4〜3.7、4.5 |
| VOT-06 / 07 | 5 |
| VOT-08 | 8、9、参照設計9章 |
| 基本設計10.3 | 2、6 |
| 基本設計10.5 | 1、3.4、3.7、6.4 |
| 基本設計10.9 | 2.2、3.4〜3.6 |
| 基本設計10.10 | 10 |

## 12. 変更記録

| 日付 | 内容 |
| --- | --- |
| 2026-12-29 | 初稿 |
