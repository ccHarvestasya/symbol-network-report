# Output Format

この Skill のレビュー結果は `../review-common/output-format.md` に従い、必要な事項を簡潔に報告する。以下の分類や確認観点は固定の章を要求しない。

重大度、必須修正、任意改善の分類は[共通プレイブックの文書レビュー規則](../review-common/review-playbook.md#文書レビューの共通規則)に従う。

## Skill-specific values

- Formal finding prefix: `SR`
- Review Result — `READY` / `REVISE` / `INDETERMINATE`（共通プレイブック Phase 3）
- Upstream Feedback: `Specification Review → Design` を通常とし、問題の発生源が Requirements の場合だけ `Specification Review → Requirements` とする。Specification 側の欠陥も確認できた場合は正式指摘を記録し、既存の Specification Gate / Severity policy を適用して feedback へ trace する。feedback から新しい Design Decision、Requirement、Specification contract を確定せず、同じ問題を二重計上しない
- Deferred Findings: 実装・検証、対象範囲外、または後続確認へ引き継ぐ未決定事項・確認事項。上流の正式資料への feedback は含めない
- 確認観点: 外部契約、入力検証、エラー、順序、データの意味、品質・欠損、版、非公開情報、検証可能性のうち適用したもの。
- 対象と追跡: 要件・設計と仕様箇所の対応
