# Symbol Network Report

Symbol Mainnet / Testnetの確定済みオンチェーンデータを継続的に差分集計し、統計と定型レポートを提供する独立した有限バッチ基盤。現在はPhase 1（v0.1）の開発中で、取得から保存までの最小構成を模擬環境で検証済み。限定的な実機試験の準備中で、本番集計は未開始。

- [基本設計（正本）](docs/basic-design.md)
- [Phase 0 統合評価](docs/phase-0/p0-08-integration-review.md)
- [Phase 1 実装計画](docs/phase-1/README.md)
- [P1-01 開発環境](docs/phase-1/p1-01-project-setup.md)

## 開発環境

Ubuntu 26.04（現行実機）を基準とし、miseでPython 3.15.2とuv 0.13.10を固定する。OS付属Pythonは変更しない。Ubuntu 24.04互換性は要求しない。miseは導入済みであることを前提とする。

実機で生成・検証済みのuv.lockを登録済み。依存更新時のみ mise run lock を実行し、差分をレビューしてコミットする。

通常のセットアップはロック済み環境のみを使用する:

```sh
mise trust
mise install
mise run sync
mise run check
mise exec -- uv run --locked --no-sync symbol-network-report --help
mise exec -- uv run --locked --no-sync symbol-network-report --version
```

ロック生成、インストール、テストはノード接続を行わない。依存取得のネットワーク通信は発生する。実データ・資格情報・実接続設定をリポジトリに配置しない。Phase 0の調査コードは本体から独立して保持する。
