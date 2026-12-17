# Output Format

`../review-common/output-format.md` と共通プレイブックに従い、チャット内で簡潔に報告する。

- 正式指摘の接頭辞：`DR`
- 判定：`READY` / `REVISE` / `INDETERMINATE`
- 適用ゲートの結果、根拠、必要な未確認事項を示す。検証設計の確認と実施済み試験を混同しない。
- Upstream Feedback：`Design Review → Requirements`。現在の設計欠陥を確認した場合だけ正式指摘と関連付け、二重計上しない。
- Deferred Findings：正式に必要な下流引継ぎ・後続検証に限定する。不採用の懸念や任意改善を移して列挙しない。
- 人間の判断が必要な場合は共通の Human Decision Support に従う。

全観点の正常結果やレビュー過程を機械的に列挙しない。レビュアーは結果をファイル等に保存しない。
