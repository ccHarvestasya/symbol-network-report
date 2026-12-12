"""フィールド単位の型変換失敗の収集（取得設計7.1/7.3/7.5）。

BSON文書・JSONオブジェクトの両方に使う。失敗したフィールドは値を `None` とし、固定フィールドパスと
理由コードだけを `FieldIssue` として疎に記録する。生値は保持しない。
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..core.numeric import NumericCodecError
from ..core.quality import ISSUE_FIELD_PATHS, require_reason_code


class FieldError(ValueError):
    """フィールド値の型・範囲・構造の違反。`code` は理由コード。値を含めない。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = require_reason_code(code)


@dataclass(frozen=True, slots=True)
class FieldIssue:
    """レコード内の1フィールドの欠損・不正（取得設計7.5 `field_issues`）。"""

    field: str
    code: str

    def __post_init__(self) -> None:
        if self.field not in ISSUE_FIELD_PATHS:
            raise ValueError("unregistered field path")
        require_reason_code(self.code)


# ---- 文書の読み取り ---------------------------------------------------------------------------

_MISSING = object()


def lookup(document: object, path: str) -> Any:
    """ドット区切りのパスで値を返す。途中が文書でなければ `invalid_structure`、無ければ欠損標識。"""
    current: object = document
    for part in path.split("."):
        if type(current) is not dict:
            raise FieldError("invalid_structure")
        if part not in current:
            return _MISSING
        current = current[part]
    return current


class Fields:
    """1文書のフィールドを変換し、失敗したフィールドを `issues` に疎に記録する。"""

    def __init__(self, document: object, prefix: str = "") -> None:
        self.document = document
        self.prefix = prefix
        self.issues: list[FieldIssue] = []

    def present(self, path: str) -> bool:
        try:
            return lookup(self.document, path) is not _MISSING
        except FieldError:
            return False

    def raw(self, path: str) -> object:
        try:
            value = lookup(self.document, path)
        except FieldError:
            return None
        return None if value is _MISSING else value

    def get[T](
        self, path: str, convert: Callable[[object], T], *, label: str | None = None
    ) -> T | None:
        """必須フィールドを変換する。欠損・null・不正は `None` と理由。"""
        name = label or (self.prefix + path)
        try:
            value = lookup(self.document, path)
        except FieldError as error:
            self.issues.append(FieldIssue(name, error.code))
            return None
        if value is _MISSING:
            self.issues.append(FieldIssue(name, "field_missing"))
            return None
        if value is None:
            self.issues.append(FieldIssue(name, "field_null"))
            return None
        try:
            return convert(value)
        except FieldError as error:
            self.issues.append(FieldIssue(name, error.code))
        except NumericCodecError:
            self.issues.append(FieldIssue(name, "invalid_range"))
        return None

    def note(self, path: str, code: str) -> None:
        self.issues.append(FieldIssue(self.prefix + path, code))
