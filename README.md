# Symbol Network Report

Symbol Mainnet / Testnetの確定済みオンチェーンデータを継続的に差分集計し、統計と定型レポートを提供する独立した有限バッチ基盤。現在はPhase 1（v0.1）の開発中で、本番集計は未実装。

- [基本設計（正本）](docs/basic-design.md)
- [Phase 0 統合評価](docs/phase-0/p0-08-integration-review.md)
- [Phase 1 実装計画](docs/phase-1/README.md)
- [P1-01 開発環境](docs/phase-1/p1-01-project-setup.md)

## 開発環境

Ubuntu 24.04を基準とし、miseでPython 3.15.2とuv 0.13.10を固定する。Ubuntu 26.04実機上でも同じPythonを利用し、OS付属Pythonは変更しない。miseは導入済みであることを前提とする。

初回ロック生成（メンテナンス操作。P1-01の未完了作業）:

```sh
mise trust
mise install
mise run lock
```

生成したuv.lockをレビューしてコミットする。通常のセットアップはロック済み環境のみを使用する:

```sh
mise trust
mise install
mise run sync
mise run check
mise exec -- uv run --locked --no-sync symbol-network-report --help
mise exec -- uv run --locked --no-sync symbol-network-report --version
```

uv.lockが未登録の間は通常セットアップを完了できない。ロック生成、インストール、テストはノード接続を行わない。依存取得のネットワーク通信は発生する。実データ・資格情報・実接続設定をリポジトリに配置しない。Phase 0の調査コードは本体から独立して保持する。
