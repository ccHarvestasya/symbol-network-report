# P1-03 — Chain ID・世代・期間・確定境界

- 状態: 着手、実行許可なし
- 正本: [基本設計](../basic-design.md) 1-4、3-5、3-8〜3-11、5-3、5-7、10-2
- 根拠: [P0-03](../phase-0/p0-03-rest-chain-identity.md)、[P0-05](../phase-0/p0-05-period-finalization.md)、[P0-08](../phase-0/p0-08-integration-review.md)、[P1-02](p1-02-models-and-profiles.md)

## 実装順

- A: 固定長Chain ID、Fingerprint、識別照合、確定アンカー型、旧確定履歴との照合。
- B: 世代登録/有効世代の承認境界と永続管理の最小契約。既存世代を自動上書きしない。
- C: UTC日時・Height・プリセット、半開期間境界、空期間、確定不足時延期。
- D: 版/設定/独立Seed/接続の照合と統合ゲート、異常系試験・受入レビュー。

初期は純粋関数と合成証拠で検証する。本番接続はまだ許可しない。Chain IDはSHA-256(network byte || seed 32 bytes || nemesis hash 32 bytes)、FingerprintはSHA-256(chain ID 32 bytes || height 8-byte unsigned BE || block hash 32 bytes)。世代番号は表示用。新規世代登録・切替は管理者明示承認のみ。現在のREST設定は歴史的適用を証明しない。Height減少だけでリセット認定しない。

確定不足・再同期・観測不足は延期候補、識別/保存済み確定Hash矛盾・未知版・不正型は停止候補。詳細は各実装時に定義する。P1-04のチャンク検証とP1-05の原子的保存を省略しない。
