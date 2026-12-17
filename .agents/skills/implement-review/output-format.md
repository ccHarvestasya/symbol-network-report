# Output Format

`../review-common/output-format.md` を適用する。正式報告はチャット内で完結し、固定の章や空欄、全チェックリストの転記を要求しない。

- Formal finding prefix: `IR`。再レビューでは既存 ID と状態を引き継ぐ。
- Severity: `CRITICAL` / `HIGH` / `MEDIUM` / `LOW`。
- Review Result: `READY` / `REVISE` / `INDETERMINATE`。Required Changes は未解決の CRITICAL / HIGH、Optional Improvements は MEDIUM / LOW。
- 各指摘はファイルと行、違反する正式契約または既存安全条件、具体的発生条件、検証・反例、影響、重大度の根拠、必要最小限の対応、完了条件を含める。根拠が不足する仮説は正式指摘にしない。
- 対象版・基準版・範囲、適用したゲートと確認根拠、実際の検証のコマンド・結果、適用外・未実施・失敗・未確認の理由、判定への影響を区別する。後続の正式検証は Deferred Findings として扱い、現工程の未確認をそこへ移さない。
- Upstream Feedback は問題の発生源に応じ、Detailed Design / Specification / Design / Requirements の実際の正本・工程へ返す。共通形式の不足・影響・解消条件を示し、それ自体に Severity を付けない。上流不足による現工程の欠陥が確認できる場合だけ正式指摘を関連付ける。新しい契約を確定せず二重計上しない。
- 人間の判断が必要な場合は、共通出力形式および `../human-common/decision-support.md` に従う。

秘密情報、認証情報、接続 URI、内部パスを報告に含めない。レビュアーは結果をファイルや外部サービスに保存しない。採用した指摘と対応の記録は [プロジェクト適用規則](../project-common/project-profile.md) に従い、進行役・作成者が行う。半自動化時の出力末尾の判定コードは `produce-and-review` の指定に従う。
