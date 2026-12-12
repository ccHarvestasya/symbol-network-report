"""Symbolアドレスの導出・検証とAlias表現の識別（取得設計5.3/5.4/7.1）。

アドレス = networkバイト ‖ RIPEMD-160(SHA3-256(公開鍵)) ‖ SHA3-256(先頭21バイト)の先頭3バイト。
Address aliasは (networkバイト | 0x01) ‖ NamespaceId 8バイト（little-endian、最上位ビット1）‖ 0x00×15。
MosaicIdは最上位ビット0、最上位ビット1はNamespace（Mosaic alias）。
"""

import hashlib
import struct

from ..core.identifiers import ADDRESS_LENGTH, NetworkIdentifier

NAMESPACE_FLAG = 1 << 63


def _ripemd160_fallback(data: bytes) -> bytes:
    """OpenSSLがRIPEMD-160を提供しない環境向けの純Python実装。"""

    def rol(x: int, n: int) -> int:
        return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF

    r1 = [
        0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
        7, 4, 13, 1, 10, 6, 15, 3, 12, 0, 9, 5, 2, 14, 11, 8,
        3, 10, 14, 4, 9, 15, 8, 1, 2, 7, 0, 6, 13, 11, 5, 12,
        1, 9, 11, 10, 0, 8, 12, 4, 13, 3, 7, 15, 14, 5, 6, 2,
        4, 0, 5, 9, 7, 12, 2, 10, 14, 1, 3, 8, 11, 6, 15, 13,
    ]  # fmt: skip
    r2 = [
        5, 14, 7, 0, 9, 2, 11, 4, 13, 6, 15, 8, 1, 10, 3, 12,
        6, 11, 3, 7, 0, 13, 5, 10, 14, 15, 8, 12, 4, 9, 1, 2,
        15, 5, 1, 3, 7, 14, 6, 9, 11, 8, 12, 2, 10, 0, 4, 13,
        8, 6, 4, 1, 3, 11, 15, 0, 5, 12, 2, 13, 9, 7, 10, 14,
        12, 15, 10, 4, 1, 5, 8, 7, 6, 2, 13, 14, 0, 3, 9, 11,
    ]  # fmt: skip
    s1 = [
        11, 14, 15, 12, 5, 8, 7, 9, 11, 13, 14, 15, 6, 7, 9, 8,
        7, 6, 8, 13, 11, 9, 7, 15, 7, 12, 15, 9, 11, 7, 13, 12,
        11, 13, 6, 7, 14, 9, 13, 15, 14, 8, 13, 6, 5, 12, 7, 5,
        11, 12, 14, 15, 14, 15, 9, 8, 9, 14, 5, 6, 8, 6, 5, 12,
        9, 15, 5, 11, 6, 8, 13, 12, 5, 12, 13, 14, 11, 8, 5, 6,
    ]  # fmt: skip
    s2 = [
        8, 9, 9, 11, 13, 15, 15, 5, 7, 7, 8, 11, 14, 14, 12, 6,
        9, 13, 15, 7, 12, 8, 9, 11, 7, 7, 12, 7, 6, 15, 13, 11,
        9, 7, 15, 11, 8, 6, 6, 14, 12, 13, 5, 14, 13, 13, 7, 5,
        15, 5, 8, 11, 14, 14, 6, 14, 6, 9, 12, 9, 12, 5, 15, 8,
        8, 5, 12, 9, 12, 5, 14, 6, 8, 13, 6, 5, 15, 13, 11, 11,
    ]  # fmt: skip
    k1 = [0x00000000, 0x5A827999, 0x6ED9EBA1, 0x8F1BBCDC, 0xA953FD4E]
    k2 = [0x50A28BE6, 0x5C4DD124, 0x6D703EF3, 0x7A6D76E9, 0x00000000]

    def f(j: int, x: int, y: int, z: int) -> int:
        if j < 16:
            return x ^ y ^ z
        if j < 32:
            return (x & y) | (~x & z)
        if j < 48:
            return (x | ~y) ^ z
        if j < 64:
            return (x & z) | (y & ~z)
        return x ^ (y | ~z)

    message = bytearray(data)
    length = len(data) * 8
    message.append(0x80)
    while len(message) % 64 != 56:
        message.append(0)
    message += struct.pack("<Q", length)
    h = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0]
    for offset in range(0, len(message), 64):
        x = struct.unpack("<16I", message[offset : offset + 64])
        al, bl, cl, dl, el = h
        ar, br, cr, dr, er = h
        for j in range(80):
            t = (rol((al + (f(j, bl, cl, dl) & 0xFFFFFFFF) + x[r1[j]] + k1[j // 16]) & 0xFFFFFFFF,
                     s1[j]) + el) & 0xFFFFFFFF  # fmt: skip
            al, el, dl, cl, bl = el, dl, rol(cl, 10), bl, t
            t = (rol((ar + (f(79 - j, br, cr, dr) & 0xFFFFFFFF) + x[r2[j]] + k2[j // 16])
                     & 0xFFFFFFFF, s2[j]) + er) & 0xFFFFFFFF  # fmt: skip
            ar, er, dr, cr, br = er, dr, rol(cr, 10), br, t
        t = (h[1] + cl + dr) & 0xFFFFFFFF
        h[1] = (h[2] + dl + er) & 0xFFFFFFFF
        h[2] = (h[3] + el + ar) & 0xFFFFFFFF
        h[3] = (h[4] + al + br) & 0xFFFFFFFF
        h[4] = (h[0] + bl + cr) & 0xFFFFFFFF
        h[0] = t
    return struct.pack("<5I", *h)


def ripemd160(data: bytes) -> bytes:
    try:
        return hashlib.new("ripemd160", data).digest()
    except ValueError:
        return _ripemd160_fallback(data)


def _checksum(prefix: bytes) -> bytes:
    return hashlib.sha3_256(prefix).digest()[:3]


def derive_address(public_key: bytes, network: NetworkIdentifier) -> bytes:
    """署名公開鍵から実アドレス（24バイト）を導出する。"""
    if type(public_key) is not bytes or len(public_key) != 32:
        raise ValueError("public key required")
    prefix = bytes([network.value]) + ripemd160(hashlib.sha3_256(public_key).digest())
    return prefix + _checksum(prefix)


def is_valid_address(value: bytes, network: NetworkIdentifier) -> bool:
    """networkバイト・24バイト長・チェックサムが正しい実アドレスか。"""
    return (
        type(value) is bytes
        and len(value) == ADDRESS_LENGTH
        and value[0] == network.value
        and _checksum(value[:21]) == value[21:]
    )


def alias_namespace_id(value: bytes, network: NetworkIdentifier) -> int | None:
    """Address alias表現ならNamespaceIdを返す。該当しなければNone。"""
    if type(value) is not bytes or len(value) != ADDRESS_LENGTH:
        return None
    if value[0] != network.value | 0x01 or any(value[9:]):
        return None
    namespace_id = int.from_bytes(value[1:9], "little")
    if not namespace_id & NAMESPACE_FLAG:
        return None
    return namespace_id


def is_mosaic_alias(value: int) -> bool:
    return bool(value & NAMESPACE_FLAG)
