"""会话加密与身份认证。

- 会话密钥：每次建链生成临时 X25519 密钥对，ECDH + HKDF-SHA256 派生双向
  AES-256-GCM 密钥（前向保密：历史会话密钥不会被长期身份密钥泄露）。
- 身份认证：每个昵称持久保存一对 Ed25519 身份密钥；hello 里用身份私钥对
  「node_id + 本次会话公钥」签名，对端验签通过才继续，防止公钥被中间人替换。
- 指纹：会话指纹 = 双方身份公钥排序后哈希，双方相同且跨重连稳定；
  身份指纹 = 对端身份公钥单独哈希，用于首次信任（TOFU）比对。

安全边界：首次接触时仍无法自动确认对方身份（TOFU 的固有限制），需要人工
核对指纹；身份文件被复制、昵称/身份被冒用等场景不在防护范围内。
"""

import base64
import binascii
import hashlib
import json
import os

from cryptography.exceptions import InvalidSignature, InvalidTag  # noqa: F401
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey, X25519PublicKey)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core import protocol

KEY_LEN = 32
NONCE_LEN = 12
HKDF_INFO = b"vechat/session/v1"
AAD = b"VECHAT-ENC-V1"
HELLO_SIGN_PREFIX = b"vechat/hello/v2|"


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
    if isinstance(peer_pub, (X25519PublicKey, Ed25519PublicKey)):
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
    """整条会话的指纹：两把身份公钥排序后一起哈希，双方算出来一定相同。"""
    keys = sorted([_raw_key(self_pub), _raw_key(peer_pub)])
    digest = hashlib.sha256(b"vechat-session-fingerprint:" + keys[0] + keys[1])
    return digest.hexdigest()[:16]


# ---------- 长期身份（Ed25519） ----------

def generate_identity_private() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def identity_public_b64(priv: Ed25519PrivateKey) -> str:
    return base64.b64encode(priv.public_key().public_bytes_raw()).decode("ascii")


def parse_identity_key(b64: str) -> Ed25519PublicKey:
    """严格解析 base64 的 32 字节 Ed25519 公钥。"""
    if not isinstance(b64, str) or not b64:
        raise CryptoError("identity key missing")
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise CryptoError("invalid base64 identity key") from exc
    if len(raw) != 32:
        raise CryptoError(f"identity key must be 32 bytes, got {len(raw)}")
    try:
        return Ed25519PublicKey.from_public_bytes(raw)
    except ValueError as exc:
        raise CryptoError(f"invalid identity key: {exc}") from exc


def identity_fingerprint(peer_pub) -> str:
    """对端身份公钥的指纹，用于首次信任与变更检测。"""
    return fingerprint(peer_pub)


def _hello_payload(node_id: str, session_pub_raw: bytes) -> bytes:
    return HELLO_SIGN_PREFIX + node_id.encode("utf-8") + b"|" + session_pub_raw


def sign_hello(identity_priv: Ed25519PrivateKey, node_id: str,
               session_pub_raw: bytes) -> str:
    """用身份私钥给「node_id + 本次会话公钥」签名。"""
    if not isinstance(session_pub_raw, (bytes, bytearray)) or len(session_pub_raw) != 32:
        raise CryptoError("session public key must be 32 bytes")
    sig = identity_priv.sign(_hello_payload(str(node_id), bytes(session_pub_raw)))
    return base64.b64encode(sig).decode("ascii")


def verify_hello(identity_pub: Ed25519PublicKey, node_id: str,
                 session_pub_raw: bytes, signature_b64: str) -> bool:
    """验证 hello 签名：身份公钥确实持有者，且绑定了 node_id 与本次会话公钥。"""
    if not isinstance(signature_b64, str) or not signature_b64:
        return False
    try:
        sig = base64.b64decode(signature_b64, validate=True)
    except (binascii.Error, ValueError, TypeError):
        return False
    if len(sig) != 64:
        return False
    try:
        identity_pub.verify(sig, _hello_payload(str(node_id), bytes(session_pub_raw)))
    except (InvalidSignature, ValueError):
        return False
    return True

