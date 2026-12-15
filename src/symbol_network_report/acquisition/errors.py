"""取得元操作の失敗（取得設計6.1/7.3）。

例外は固定の理由コード・取得元・操作名・再試行可否だけを持つ。接続先・資格情報・生応答・文書の値を
メッセージや属性に含めない。
"""

from ..core.quality import ISSUE_FIELD_PATHS, ISSUE_OPERATIONS, Source, require_reason_code


class SourceError(Exception):
    """固定取得操作の失敗。`code` は `core.quality` の理由コード。"""

    def __init__(
        self,
        code: str,
        source: Source,
        operation: str,
        *,
        retryable: bool = False,
        retry_after_seconds: float | None = None,
        field: str | None = None,
    ) -> None:
        require_reason_code(code)
        if type(source) is not Source or operation not in ISSUE_OPERATIONS:
            raise ValueError("invalid source error label")
        if field is not None and field not in ISSUE_FIELD_PATHS:
            raise ValueError("invalid source error field")
        super().__init__(code)
        self.code = code
        self.source = source
        self.operation = operation
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        self.field = field

    def __repr__(self) -> str:
        return f"SourceError({self.code!r}, {self.source.value!r}, {self.operation!r})"
