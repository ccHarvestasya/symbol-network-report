# Output Format

`../review-common/output-format.md` に従い、必要な事項を回答内だけで簡潔に報告する。以下の観点は固定の章を要求しない。重大度・状態・判定は共通プレイブックに従う。

- Formal finding prefix: `DDR`。再確認した既存指摘は元の ID を維持する。
- Review Result: `READY` / `REVISE` / `INDETERMINATE`。
- 対象: 対象版・文書・承認済み上流・関連領域の文書と確認範囲。
- ゲートと証拠: 適用条件、全件照合の対象範囲、確認方法、結果、根拠、適用外・未確認の理由。確認件数は実際に確認したものだけ記載する。
- Upstream Feedback: 発生源に応じ `Detailed Design Review → Specification / Design / Requirements`。正式指摘と二重計上しない。
- Deferred Findings: 必要な実装・運用・後続検証への引継ぎ。未採用の懸念の移し替えに使わない。
- 人間の判断: 必要な判断・期限を正式指摘や任意改善と分け、Human Decision Support に従う。READY とユーザーの承認を区別する。

レビュアーは結果をファイルや外部サービスへ保存しない。採用した指摘と対応の記録は [プロジェクト適用規則](../project-common/project-profile.md) に従い、進行役・作成者が行う。
