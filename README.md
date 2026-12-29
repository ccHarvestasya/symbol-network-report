# Symbol Network Report

Symbolネットワークの統計情報を定期的に収集・集計し、利用側へ提供する独立した汎用基盤。最初の利用者はシノノメエンジンであり、人間向け記事・レポートはシノノメエンジン経由で作成する。

## 開発状況

2026-12-01: 旧基本設計・実装を凍結し、基本設計を再開した。要件定義（R1〜R6）は確定・凍結済み。基本設計は2026-12-02に確定・凍結済み。詳細設計は2026-12-02に確定・凍結した後、2026-12-29に再確定した基本設計に合わせて改訂中であり、その間は実装を進めない。実装計画は2026-12-03に全6 STEP、8 Phase、67タスクで確定・凍結した。2026-12-11: Phase 01（共通基盤）を `feat/phase-01` で実装し、独立レビュー待ち（[成果報告](docs/implementation-plan/phase-01-report.md)）。旧Phase 0/1の技術検証・実機検証・試験は中止する。設計に必要な情報が不足する場合だけ、対象を限定した確認を行う。

- [要件定義（確定・凍結）](docs/requirements.md)
- [新基本設計（確定・凍結）](docs/basic-design/basic-design.md)
- [統計指標設計（付属文書、確定・凍結）](docs/basic-design/metrics-design.md)
- [参照契約設計（付属文書、確定・凍結）](docs/basic-design/reference-contract.md)
- [詳細設計（改訂中）](docs/detailed-design/README.md)
- [実装計画（確定・凍結）](docs/implementation-plan/README.md)
- [Phase 01作業指示](docs/implementation-plan/phase-01.md)
- [開発・設計ルール](AGENTS.md)
- [旧設計・実装（凍結資料）](archive/2026-12-01/README.md)

旧実装は参考・再利用候補として保存するが、現行の実行・試験対象ではない。

## 開発環境

Python 3.14とuv 0.13.14を使用する（`pyproject.toml`・`uv.lock` で固定）。試験は一時ディレクトリ内のSQLiteを使い、稼働中のノードやDBへ接続しない。

```sh
uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run pytest
```
