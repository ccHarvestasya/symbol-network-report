# Review Output Format

レビュー結果はチャット内で、次の順に簡潔に報告する。固定の章名や空の項目は不要。判定は共通プレイブック Phase 3 の `READY` / `REVISE` / `INDETERMINATE` を使い、重大度とゲートには各 Skill の基準を適用する。

レビュー対象の作成者・修正担当者（レビュイー）に回答をそのまま渡せるよう、結果を一つの Markdown 報告にまとめる。レビュイーが元のチャットを参照せずに対象版と対応内容を特定できるようにする。

人間に判断・承認を求める場合は、冒頭に正式指摘と区別した確認事項を設け、[Human Decision Support](../human-common/decision-support.md) に従う。以下の正式報告は省略せず、判定や出力上の固定コードは維持する。

1. 指摘事項を重大度順に示す。各指摘に ID、重大度、対象箇所（ファイルパスと節・行番号など）、問題と影響、根拠、必要な対応と完了条件を含める。再レビューでは状態と既存 ID を示し、修正による解消と根拠による反証を区別して、確認した証拠を添える。指摘がなければその旨を明記する。
2. 判定とその理由を一度だけ示す。必須修正と任意改善を区別し、未確認のゲートが判定に与える影響と確認を再開できる条件を示す。
3. 実際に行ったレビュー種別、対象リポジトリ・対象パス・対象コミット（作業ツリーなら基準と対象版）、再レビューで参照した前回結果、確認範囲と主な根拠を示す。実行した検証と結果、実行できなかった検証と理由を示す。
4. 上流へのフィードバック、保留事項、解決済み指摘、残存リスクは、該当する場合だけ示す。

レビュー過程の討議、チェックリストの全項目、空欄の列挙は出力しない。秘密情報、接続URI、内部パスも記載しない。ユーザーが出力形式を指定した場合はそれに従う。

## Upstream Feedback と Deferred Findings

`Upstream Feedback` は、現在のレビュー対象より上流にある正式な Requirement / Design / Specification または既存の正式な decision の不足、曖昧さ、矛盾を返すための独立した記録 lane である。各 entry は次を含める。

- `送信元フェーズ`
- `受領すべき上流フェーズ`
- `対象となる正式資料 / decision`
- `不足・曖昧さ・矛盾`
- `下流への影響`
- `non-normative status`
- `解消条件`

`Upstream Feedback` 自体は formal finding ではなく、Severity を持たず、Required Change、Gate failure、Review Result を決めない。Requirement / Design / Specification の新しい normative source、Decision、contract でもない。正式資料が変更され、必要な承認を受けるまで、feedback 自体から新しい Requirement、Design Decision、Specification contract を生成してはならない。下流 Reviewer は上流の不足を推測で補完せず、不足・曖昧さ・矛盾、影響、解消条件だけを記録する。

上流の不足・曖昧さ・矛盾によって現在工程の欠陥を確認できた場合は、正式指摘を記録し、該当する `Upstream Feedback` へ結び付ける。例えば責任境界の欠落により、設計が既存の安全要求を満たせないことを確認できた場合が該当する。上流資料の不足で正否を判断できない場合は、影響を受けるゲートと判定に必要な資料を未確認事項として記録する。現工程を評価して完了できる場合は feedback のみを記録する。同じ根本問題を二重計上せず、Chair が状態を管理する。

通常の feedback direction は次のとおりとする。問題の発生源が本当に Requirements にある場合だけ Requirements へ返し、機械的に最上流まで遡らせない。

| 送信元レビュー        | 受領すべき上流フェーズ                              |
| --------------------- | --------------------------------------------------- |
| Requirements Review   | 通常なし                                            |
| Design Review         | Requirements                                        |
| Specification Review  | Design。必要な場合だけ Requirements                 |
| Detailed Design Review | Specification / Design。必要な場合だけ Requirements。対象プロジェクトの正本と工程に従う |
| Implementation Review | Specification。必要な場合だけ Design / Requirements |

`Deferred Findings` は、downstream、current scope outside、または later verification へ引き継ぐ事項を記録する。上流の正式資料の不足・曖昧さ・矛盾は `Deferred Findings` に混在させず、`Upstream Feedback` に記録する。
