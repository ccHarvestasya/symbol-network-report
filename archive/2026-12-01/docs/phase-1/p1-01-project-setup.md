# P1-01 — プロジェクト構成・実行環境・依存管理

- 日付: 2026-11-28
- 状態: 実機基盤合格（Ubuntu 24.04互換性は受入対象外）
- 根拠: [基本設計](../basic-design.md) 9、12、13、[P0-08](../phase-0/p0-08-integration-review.md) 2、5
- 変更対象: 開発基盤のみ。凍結済み方針を変更しない。

## 1. 決定事項

| 項目 | 採用 | 理由 |
|---|---|---|
| OS | Ubuntu 26.04（現行実機） | 24.04互換性は不要。OS付属Pythonと分離 |
| Python | 3.15.2（>=3.15,<3.16） | ユーザー指示により最新安定系列を選択。2031年10月まで保守予定 |
| mise / uv | miseでPythonとuv 0.13.10を固定 | OS/Python分離と再現可能な依存解決。mise自体は運用者導入済み版を記録 |
| ビルド | uv_build 0.13.10、src layout | uvと同版、追加のビルドフレームワークを避ける |
| 実行依存 | PyMongo 4.20.2、HTTPX 0.28.1、jsonschema 4.26.0 | 同期MongoDB/HTTP取得、外部境界の検証。PyMongoはMongoDB 7.0/Python 3.15対応表を参照 |
| 開発依存 | pytest 9.2.0、Ruff 0.17.6 | テスト、lint、整形。実行依存から分離 |
| 標準ライブラリ | argparse、dataclasses、sqlite3、tomllib、zoneinfo、int等 | 過剰な依存を避ける |
| バージョン | 0.1.0.dev0 | 開発中であることを明示。v0.1完成や正式リリースを意味しない |

直接依存は候補版を固定し、間接依存は実際にuvで解決したuv.lockで固定する。最新版追従を自動化せず、更新は明示操作・レビュー・検証を経て行う。Matplotlib/Jinja2等は必要になる後続工程まで導入しない。Python/ライブラリの公開情報はインストール・実機動作の証明ではない。

参照: [Python 3.15.2](https://www.python.org/downloads/release/python-3152/)、[Python保守計画](https://devguide.python.org/versions/)、[MongoDBドライバー互換性](https://www.mongodb.com/docs/drivers/compatibility/?driver-language=python&python-driver-framework=pymongo)、[PyMongo](https://pypi.org/project/pymongo/4.20.2/)、[HTTPX](https://pypi.org/project/httpx/0.28.1/)、[jsonschema](https://pypi.org/project/jsonschema/4.26.0/)、[uv_build](https://pypi.org/project/uv-build/0.13.10/)、[pytest](https://pypi.org/project/pytest/9.2.0/)、[Ruff](https://pypi.org/project/ruff/0.17.6/)。

## 2. 責務・構成

src/symbol_network_report/を本体とし、CLIのみ初期実装する。config、models、adapters、validation、aggregation、storageはP1-02以降、charts、reports、export、jobsは必要工程で追加する。未実装の空モジュールを量産しない。tests/は本体試験、tools/phase0/は既存の独立診断、docs/phase-1/は決定・検証記録、profiles/templates/examplesは必要になった段階で追加する。

CLIはhelp/versionのみ。無引数でhelpを表示し、未実装コマンドを拒否する。接続、DB初期化、取得、定期起動、環境変数の列挙・秘密出力を行わない。設定契約と実行情報（Python/依存/Git commit/スキーマ/プロファイル）は後続工程で実装する。実運用データはソース外に配置し、gitignoreは補助であって秘密管理の保証ではない。

## 3. 受入・実行手順

1. mise trust / mise install で固定Python・uvを用意する。mise exec -- python --version、mise exec -- uv --version、mise --version、OS版を記録する。
2. 初回のみ mise run lock で実生成したuv.lockをレビューしコミットする。手書き・疑似ロックは禁止。通常は mise run sync（--locked）を使用する。ロックなしでの通常起動を許可しない。
3. mise run check でlock整合性、Ruff lint/format、pytestを実行する。CLI help/version・不明コマンド拒否、標準ライブラリ、依存版とローカル契約を検証する。試験は本番DB・REST・NodeWatchへ接続しない。
4. Ubuntu 26.04実機でロック済み環境を検証する。既存ノードの設定・Python・Docker・サービスを変更しない。認証/配置確認は本体実機読取前の別ゲート。
5. 全結果を記録し、失敗/未実施は未完了扱いとする。

## 4. 現時点の検証状況（Python 3.15への変更後）

2026-11-28のユーザー指示により、Phase 0時点のPython 3.12基準候補から最新安定版3.15.2（通常のCPython）へ変更。基本設計9-1を更新する。uv/uv_build 0.13.10、pytest 9.2.0、Ruff 0.17.6は3.15対応のツールに更新する。実行依存の固定版は維持する。PyMongoは4.19以降で3.15正式対応。HTTPX/jsonschemaと間接依存の3.15環境での動作は未確認であり、ロック解決・インストール・ローカル試験を受入条件とする。互換性問題が発生した場合は依存更新等を検討し、Pythonを無断で旧系列に戻さない。

参照: [PyMongo 4.19変更履歴](https://pymongo.readthedocs.io/en/4.19.0/changelog.html)、[uvのPython対応](https://docs.astral.sh/uv/reference/policies/python/)、[Ruff target-version](https://docs.astral.sh/ruff/settings/#target-version)。

固定環境での検証結果は6節に追記する。前回の暫定試験は新環境の合格根拠としない。ロックは生成できたもののみコミットする。OS付属Python・既存ノードは変更しない。今後のPython更新は自動追従ではなく、明示的な版変更と依存再検証で行う。

## 5. 旧基準の検証履歴（参考・現行受入には使用しない）

作業環境はPython 3.13.5 / uv 0.10.0、mise未導入。外部レジストリへの接続不可、対象Pythonと依存キャッシュ不足のため、uv.lock生成・固定環境へのインストール・対象版テスト・OS互換性確認は未実施。ロックを捏造せずP1-01の完了を保留する。実機での初回ロック生成と検証結果が必要。ノード接続・本番変更は行っていない。

### 暫定スモーク試験（対象環境外）

コミット済みCLIとtest_cli.pyの内容を一時ディレクトリへ転記し、配布メタデータだけをテスト用に配置して、Python 3.13.5 / pytest 9.0.2で `PYTHONPATH=src PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q tests/test_cli.py` を実行。4 passed (0.02s)。help、version、無引数、未知コマンド拒否のロジックのみ確認した。正式なパッケージインストールやエントリーポイントの検証ではない。

`UV_PYTHON_DOWNLOADS=never uv python find 3.12.16` は対象インタープリター未導入のため失敗。正式なlock生成・Ruff・test_runtime.py・miseタスク・Ubuntu 24.04/26.04の確認は引き続き未完了。暫定スモーク試験をもってP1-01合格としない。

## 6. 実機基盤検証結果（2026-11-28）

運用者提供のsakia上の実行結果: Python 3.15.2、uv 0.13.10 (x86_64-unknown-linux-gnu)、lock check 21 packages / 1ms、Ruff lint合格、format 5 files already formatted、pytest 7/7合格（0.17秒、CLI 4件・runtime 3件）。git statusは未追跡uv.lockのみ。Phase 0で確認したホストはUbuntu 26.04だが今回OS版・mise版の再出力は未提供。実生成uv.lockのpushをGitHubで確認した（commit `c79ea46792b290da0f8bea38cd8bb7fbef3ab721`、blob `5fe54453a0a343277433355992d862e54de695fb`、21 packages、Python ==3.15.*）。依存版はpyprojectと一致。実機のローカル基盤試験として合格としP1-02へ進む。Ubuntu 24.04での同一lock環境確認、OS/mise版の再記録は未完了でPhase 1受入までに確認する。実ノード接続、正式な取得プロファイル登録、本番定期実行を許可するものではない。


## 受入環境の変更（2026-11-29）

ユーザー指示によりUbuntu 24.04互換性試験を受入条件から除外する。現行Ubuntu 26.04実機での基盤試験合格を維持する。過去記録にある24.04検証残は当時の条件であり、現行ゲートではない。OS/mise版の再記録、固定依存、実機接続前の確認は維持する。
