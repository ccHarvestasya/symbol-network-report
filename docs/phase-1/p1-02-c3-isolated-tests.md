# P1-02-C-3 隔離試験手順

通常チェックは引き続き `mise run check` のみで実行する。今回の追加pytestは固定projectionの契約比較3件。

## 実MongoDB隔離試験

既存Docker権限を持つ運用者が、できればSymbolノードと異なるホストで実行する。1GiB RAM/1 CPUの追加負荷を許容できることを確認する。同居ノードが同期中/高負荷の場合は延期する。Docker socketが /var/run/docker.sock にない環境ではこの手順を流用しない。既存コンテナや既存DBへ向けない。

```sh
docker --host unix:///var/run/docker.sock image inspect mongo:7.0.45 --format '{{.Id}}'
```

イメージがない場合は停止し、取得・実行ホストを別途判断する。スクリプトはpullしない。

```sh
mise exec -- uv run --locked --no-sync python tools/phase1/check_isolated_mongo.py
```

成功条件は終了コード0と `isolated MongoDB: PASS`。失敗時は再実行を繰り返さず、実機接続を有効にしない。秘密を含む詳細なDocker inspect結果を共有しない。異常終了の場合は `docker ps -a --filter name=snr-isolated-` で当該試験コンテナの残存のみ確認する。既存ノードのコンテナ、データ、索引は変更しない。

## 配布wheelの資源確認

依存ロックを変更せず、ビルド出力を一時ディレクトリに作る。uv buildはビルド依存の取得通信を伴う可能性があるため、オフラインの通常checkには入れない。

```sh
build_dir=$(mktemp -d)
mise exec -- uv build --wheel --out-dir "$build_dir"
mise exec -- python - "$build_dir" <<'PY'
from pathlib import Path
from zipfile import ZipFile
import sys

wheels = list(Path(sys.argv[1]).glob("*.whl"))
assert len(wheels) == 1
with ZipFile(wheels[0]) as wheel:
    expected = {
        "symbol_network_report/profile_data/" + name
        for name in ("schema.json", "mongodb.json", "symbol-rest.json", "nodewatch.json")
    }
    assert expected <= set(wheel.namelist())
print("wheel profile resources: PASS")
PY
```

wheel資源の存在確認はインストール環境全体の動作保証ではない。ビルド失敗時は未確認として扱う。一時ディレクトリは運用者が確認後に削除する。既存ノードや実行環境の変更は不要。

## 判定

通常check、隔離DB、wheel資源の結果を区別して記録する。実ノードの読取許可、本番運用、TLS実ソケット検証、チェーン世代/確定ゲートの証明は含めない。
