"""Symbolネットワーク統計の収集・集計・参照基盤。

依存方向は `core` ← `storage`・`acquisition`・`statistics` ← `reference`・`operations` とし、
`core` は上位の機能パッケージへ依存しない（実装計画 STEP 2）。
"""

__version__ = "0.1.0.dev0"
