"""ネットワーク・チェーン世代・固定長バイナリ・実行識別子（取得設計3.1/7.1、保存設計2.2/9）。"""

import hashlib
import re
import uuid
from dataclasses import dataclass
from enum import IntEnum

HASH_LENGTH = 32
PUBLIC_KEY_LENGTH = 32
GENERATION_ID_LENGTH = 32
ADDRESS_LENGTH = 24

_LOWER_HEX = re.compile(r"[0-9a-f]*")
_UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


class IdentifierError(ValueError):
    """識別子の型・長さ・形式の違反。メッセージに入力値を含めない。"""


class NetworkIdentifier(IntEnum):
    """Symbolのネットワーク識別子。値はプロトコル上の1バイト表現。"""

    MAINNET = 0x68
    TESTNET = 0x98

    @property
    def config_name(self) -> str:
        """設定ファイル・参照要求で用いる名前（`mainnet`/`testnet`）。"""
        return self.name.lower()

    @classmethod
    def from_name(cls, name: object) -> NetworkIdentifier:
        if type(name) is not str or name not in _NETWORK_NAMES:
            raise IdentifierError("unknown_network")
        return _NETWORK_NAMES[name]

    @classmethod
    def from_value(cls, value: object) -> NetworkIdentifier:
        if type(value) is not int:
            raise IdentifierError("unknown_network")
        try:
            return cls(value)
        except ValueError:
            raise IdentifierError("unknown_network") from None


_NETWORK_NAMES = {member.name.lower(): member for member in NetworkIdentifier}


def require_bytes(value: object, length: int) -> bytes:
    """厳密な `bytes` で指定長であることを確認する（`bytearray`・`memoryview` は拒否）。"""
    if type(value) is not bytes:
        raise IdentifierError("bytes_required")
    if len(value) != length:
        raise IdentifierError("invalid_length")
    return value


def require_hash(value: object) -> bytes:
    return require_bytes(value, HASH_LENGTH)


def require_address(value: object) -> bytes:
    return require_bytes(value, ADDRESS_LENGTH)


def encode_hex(value: object, length: int) -> str:
    """固定長バイナリを小文字16進文字列へ変換する（参照設計3.3）。"""
    return require_bytes(value, length).hex()


def decode_hex(text: object, length: int) -> bytes:
    """固定長の小文字16進文字列をバイナリへ戻す。大文字・接頭辞・空白は拒否する。"""
    if type(text) is not str or len(text) != length * 2 or not _LOWER_HEX.fullmatch(text):
        raise IdentifierError("invalid_hex")
    return bytes.fromhex(text)


def compute_generation_id(network: NetworkIdentifier, nemesis_hash: bytes) -> bytes:
    """`SHA-256(network 1byte || nemesis_hash 32bytes)` の世代IDを求める（取得設計3.1）。

    seed・接続先・時刻・設定版は含めない。旧実装のseed込みchain_idとは別契約。
    """
    if type(network) is not NetworkIdentifier:
        raise IdentifierError("network_required")
    return hashlib.sha256(bytes([network.value]) + require_hash(nemesis_hash)).digest()


@dataclass(frozen=True, slots=True)
class ChainIdentity:
    """登録世代の識別情報。世代IDはnetworkとnemesis hashから導出し、seedは照合用に別管理する。"""

    network: NetworkIdentifier
    nemesis_hash: bytes
    generation_hash_seed: bytes
    generation_id: bytes

    def __post_init__(self) -> None:
        require_hash(self.generation_hash_seed)
        if self.generation_id != compute_generation_id(self.network, self.nemesis_hash):
            raise IdentifierError("generation_id_mismatch")

    @classmethod
    def create(
        cls, network: NetworkIdentifier, nemesis_hash: bytes, generation_hash_seed: bytes
    ) -> ChainIdentity:
        return cls(
            network,
            nemesis_hash,
            generation_hash_seed,
            compute_generation_id(network, nemesis_hash),
        )


def new_uuid() -> str:
    """run_id・action_id・incarnation用のUUID v4を小文字の正準文字列で生成する。"""
    return str(uuid.uuid4())


def require_uuid(text: object) -> str:
    """run_id・action_id等のUUID v4正準文字列（小文字、ハイフン区切り）を検証する。"""
    if type(text) is not str or not _UUID_TEXT.fullmatch(text):
        raise IdentifierError("invalid_uuid")
    return text
