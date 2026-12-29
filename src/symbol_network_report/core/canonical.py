"""正準符号化と領域分離digest（保存設計4.4、参照設計4.1）。

正準JSONは余分な空白なしのUTF-8、オブジェクトキーはUnicodeコードポイント順、整数は正準十進文字列、
bytesは小文字16進、bool/nullはJSON型とし、浮動小数を禁止する。文字列にUnicode正規化を行わない。
型の区別（整数と十進文字列等）は各領域の版付き固定スキーマで行う。集合は呼出側が決定的順序の
配列にして渡す。
"""

import hashlib
import json
import re
from dataclasses import dataclass
from fractions import Fraction

from .numeric import encode_rational

CANONICAL_CODEC_VERSION = 1

# digestの領域識別子。異なる種別のキーを同じdigest空間に置かないよう、ここで一元管理する。
# 後続Phaseは領域を追加する場合に本表へ登録し、既存領域の意味を変えない。
DIGEST_DOMAINS: frozenset[str] = frozenset(
    {
        "config",
        "schema",
        # Phase 03（保存設計4.4）
        "scope_key",
        "settings_content",
        "block_revision",
        "transaction_set",
        "metric_definition",
        "accumulator_definition",
        "aggregate_series",
        "aggregate_period",
        "aggregate_input",
        "aggregate_content",
        "pending_target",
    }
)

_DOMAIN = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_ENVELOPE_TAG = "snr-digest"
_MAX_DEPTH = 64


class CanonicalEncodingError(ValueError):
    """正準符号化できない値（浮動小数、非文字列キー、集合等）。"""


class DigestCollisionError(RuntimeError):
    """digestが一致したが正準内容が異なる。正常な同一性として扱わない。"""


def canonical_json(value: object) -> bytes:
    """値を正準JSONのUTF-8バイト列へ変換する。"""
    try:
        text = json.dumps(
            _normalize(value, 0),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        )
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise CanonicalEncodingError("invalid_unicode") from None


def _normalize(value: object, depth: int) -> object:
    if depth > _MAX_DEPTH:
        raise CanonicalEncodingError("too_deep")
    if value is None or type(value) is bool or type(value) is str:
        return value
    if type(value) is int:
        return str(value)
    if type(value) is bytes:
        return value.hex()
    if type(value) is Fraction:
        return encode_rational(value)
    if type(value) in (list, tuple):
        return [_normalize(item, depth + 1) for item in value]
    if type(value) is dict:
        result: dict[str, object] = {}
        for key, item in value.items():
            if type(key) is not str:
                raise CanonicalEncodingError("non_string_key")
            result[key] = _normalize(item, depth + 1)
        return result
    raise CanonicalEncodingError("unsupported_type")


def require_domain(domain: object) -> str:
    if type(domain) is not str or not _DOMAIN.fullmatch(domain) or domain not in DIGEST_DOMAINS:
        raise CanonicalEncodingError("unknown_digest_domain")
    return domain


@dataclass(frozen=True, slots=True)
class CanonicalContent:
    """領域・codec版・正準内容とSHA-256 digestの組。digest一致時は正準内容も照合する。"""

    domain: str
    codec_version: int
    canonical: bytes
    digest: bytes

    @classmethod
    def create(
        cls, domain: str, value: object, codec_version: int = CANONICAL_CODEC_VERSION
    ) -> CanonicalContent:
        require_domain(domain)
        if type(codec_version) is not int or codec_version < 1:
            raise CanonicalEncodingError("invalid_codec_version")
        canonical = canonical_json(value)
        # 領域とcodec版を入力に含め、同じ値でも別領域・別版では異なるdigestにする。
        envelope = canonical_json([_ENVELOPE_TAG, domain, codec_version]) + b"\n" + canonical
        return cls(domain, codec_version, canonical, hashlib.sha256(envelope).digest())

    def same_identity(self, other: CanonicalContent) -> bool:
        """同一性を判定する。digestが一致して内容が異なる場合は `DigestCollisionError`。"""
        if (self.domain, self.codec_version, self.digest) != (
            other.domain,
            other.codec_version,
            other.digest,
        ):
            return False
        if self.canonical != other.canonical:
            raise DigestCollisionError("digest_collision")
        return True


def domain_digest(
    domain: str, value: object, codec_version: int = CANONICAL_CODEC_VERSION
) -> bytes:
    return CanonicalContent.create(domain, value, codec_version).digest
