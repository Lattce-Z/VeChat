"""会话加密：X25519 临时密钥 ECDH + HKDF-SHA256 + AES-256-GCM。

每次建链生成一对临时 X25519 密钥（不持久化），握手时与对方交换公钥，
用 HKDF 派生两条方向密钥（发送/接收各一条），聊天与文件块都在 AES-GCM 里传输。

安全边界：公钥本身没有身份认证，局域网里仍有 MITM 的可能；程序只提供
指纹（sha256 前 16 位）供双方人工比对。AEAD 保证机密性与完整性，不防重放。
"""

import base64
import binascii
import hashlib
import json
import os

from cryptography.exceptions import InvalidTag  # noqa: F401  (由上层捕获)
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey, X25519PublicKey)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core import protocol

KEY_LEN = 32
NONCE_LEN = 12
HKDF_INFO = b"vechat/session/v1"
AAD = b"VECHAT-ENC-V1"


class CryptoError(Exception):
    """公钥/密钥材料非法，或报文无法解密。"""


def generate_keypair() -> X25519PrivateKey:
    return X25519PrivateKey.generate()


def _raw_public(priv: X25519PrivateKey) -> bytes:
    return priv.public_key().public_bytes_raw()


def public_key_b64(priv: X25519PrivateKey) -> str:
    return base64.b64encode(_raw_public(priv)).decode("ascii")


def parse_public_key(b64: str) -> X25519PublicKey:
    """严格解析 base64 的 32 字节 X25519 公钥。"""
    if not isinstance(b64, str) or not b64:
        raise CryptoError("public key missing")
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise CryptoError("invalid base64 public key") from exc
    if len(raw) != 32:
        raise CryptoError(f"public key must be 32 bytes, got {len(raw)}")
    try:
        return X25519PublicKey.from_public_bytes(raw)
    except ValueError as exc:
        raise CryptoError(f"invalid public key: {exc}") from exc


def derive_keys(priv: X25519PrivateKey, peer_pub: X25519PublicKey,
                self_id: str, peer_id: str):
    """派生 (send_key, recv_key)。

    - salt 用双方 node_id 排序后拼接，保证两端得到相同 okm；
    - 再按 node_id 字典序分配方向：小的发 okm[:32]、收 okm[32:]，
      大的反过来，避免同一密钥在两个方向复用 nonce。
    """
    try:
        shared = priv.exchange(peer_pub)
    except ValueError as exc:
        raise CryptoError(f"key exchange failed: {exc}") from exc
    if not shared or not any(shared):
        raise CryptoError("invalid shared secret (low order point)")

    salt = "|".join(sorted([str(self_id), str(peer_id)]))
    okm = HKDF(algorithm=hashes.SHA256(), length=KEY_LEN * 2,
               salt=salt.encode("utf-8"), info=HKDF_INFO).derive(shared)
    first, second = okm[:KEY_LEN], okm[KEY_LEN:]
    if str(self_id) < str(peer_id):
        return first, second
    return second, first


def encrypt(key: bytes, inner: dict) -> dict:
    """把内部消息加密成 enc 信封。"""
    plaintext = json.dumps(inner, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    nonce = os.urandom(NONCE_LEN)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, AAD)
    return protocol.make_enc(
        base64.b64encode(nonce).decode("ascii"),
        base64.b64encode(ciphertext).decode("ascii"),
    )


def decrypt(key: bytes, env: dict) -> dict:
    """解密 enc 信封。密钥不对时抛 InvalidTag；报文格式问题抛 CryptoError。"""
    if not isinstance(env, dict) or env.get("type") != protocol.ENVELOPE_ENC:
        raise CryptoError("not an enc envelope")
    try:
        nonce = base64.b64decode(env.get("nonce", ""), validate=True)
        ciphertext = base64.b64decode(env.get("data", ""), validate=True)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise CryptoError("invalid base64 in enc envelope") from exc
    if len(nonce) != NONCE_LEN:
        raise CryptoError(f"nonce must be {NONCE_LEN} bytes, got {len(nonce)}")

    plaintext = AESGCM(key).decrypt(nonce, ciphertext, AAD)   # InvalidTag 交给上层
    try:
        inner = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CryptoError(f"invalid inner message: {exc}") from exc
    if not isinstance(inner, dict) or not isinstance(inner.get("type"), str):
        raise CryptoError("inner message must be a dict with type")
    return inner


def _raw_key(peer_pub) -> bytes:
    if isinstance(peer_pub, X25519PublicKey):
        return peer_pub.public_bytes_raw()
    if isinstance(peer_pub, (bytes, bytearray)):
        return bytes(peer_pub)
    if isinstance(peer_pub, str):
        return base64.b64decode(peer_pub, validate=True)
    raise CryptoError("unsupported public key type")


def fingerprint(peer_pub) -> str:
    """单个公钥的指纹，取 sha256 前 16 个 hex 字符。"""
    raw = _raw_key(peer_pub)
    return hashlib.sha256(raw).hexdigest()[:16]


def session_fingerprint(self_pub, peer_pub) -> str:
    """整条会话的指纹：两把公钥排序后一起哈希，双方算出来一定相同。"""
    keys = sorted([_raw_key(self_pub), _raw_key(peer_pub)])
    digest = hashlib.sha256(b"vechat-session-fingerprint:" + keys[0] + keys[1])
    return digest.hexdigest()[:16]

