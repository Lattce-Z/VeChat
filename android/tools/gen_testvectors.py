"""生成跨语言测试向量：Python 端算一遍，Android 端逐字节对齐。

固定种子 → 两端结果必须完全相同；任何一处实现偏差（salt 顺序、HKDF info、
方向分配、AAD、签名载荷）都会立刻暴露。
"""

import base64
import json
import sys
from pathlib import Path

# 仓库根目录（本文件位于 <repo>/android/tools/），桌面端 core/ 在根目录下
REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core import crypto

ALICE_SEED = bytes(range(1, 33))
BOB_SEED = bytes(range(33, 65))
ALICE_X = bytes(range(101, 133))
BOB_X = bytes(range(133, 165))
ALICE_ID = "a" * 32
BOB_ID = "b" * 32


def main():
    alice_id_priv = Ed25519PrivateKey.from_private_bytes(ALICE_SEED)
    bob_id_priv = Ed25519PrivateKey.from_private_bytes(BOB_SEED)
    alice_x = X25519PrivateKey.from_private_bytes(ALICE_X)
    bob_x = X25519PrivateKey.from_private_bytes(BOB_X)

    alice_session_pub = crypto.public_key_b64(alice_x)
    bob_session_pub = crypto.public_key_b64(bob_x)

    alice_id_pub = crypto.identity_public_b64(alice_id_priv)
    bob_id_pub = crypto.identity_public_b64(bob_id_priv)

    alice_sig = crypto.sign_hello(alice_id_priv, ALICE_ID, alice_x.public_key().public_bytes_raw())
    bob_sig = crypto.sign_hello(bob_id_priv, BOB_ID, bob_x.public_key().public_bytes_raw())

    a_send, a_recv = crypto.derive_keys(alice_x, bob_x.public_key(), ALICE_ID, BOB_ID)
    b_send, b_recv = crypto.derive_keys(bob_x, alice_x.public_key(), BOB_ID, ALICE_ID)

    # 一条固定 nonce 的密文，验证 AAD / 内部 JSON / base64 全链路
    fixed_nonce = bytes(range(200, 212))
    inner = {"type": "chat", "text": "中文测试 / test", "ts": 1700000000.5}
    plaintext = json.dumps(inner, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    ct = AESGCM(a_send).encrypt(fixed_nonce, plaintext, crypto.AAD)

    vector = {
        "alice": {
            "node_id": ALICE_ID,
            "identity_seed_b64": base64.b64encode(ALICE_SEED).decode(),
            "identity_pub_b64": alice_id_pub,
            "session_seed_b64": base64.b64encode(ALICE_X).decode(),
            "session_pub_b64": alice_session_pub,
            "hello_signature_b64": alice_sig,
        },
        "bob": {
            "node_id": BOB_ID,
            "identity_seed_b64": base64.b64encode(BOB_SEED).decode(),
            "identity_pub_b64": bob_id_pub,
            "session_seed_b64": base64.b64encode(BOB_X).decode(),
            "session_pub_b64": bob_session_pub,
            "hello_signature_b64": bob_sig,
        },
        "alice_keys": {
            "send_b64": base64.b64encode(a_send).decode(),
            "recv_b64": base64.b64encode(a_recv).decode(),
        },
        "bob_keys": {
            "send_b64": base64.b64encode(b_send).decode(),
            "recv_b64": base64.b64encode(b_recv).decode(),
        },
        "aead": {
            "nonce_b64": base64.b64encode(fixed_nonce).decode(),
            "ciphertext_b64": base64.b64encode(ct).decode(),
            "inner_json": plaintext.decode(),
        },
        "fingerprints": {
            "alice_identity": crypto.identity_fingerprint(alice_id_priv.public_key()),
            "session": crypto.session_fingerprint(alice_id_pub, bob_id_pub),
        },
    }

    # 自己先交叉验证：bob 收的必须等于 alice 发的
    assert a_send == b_recv and a_recv == b_send, "方向分配不对称"
    assert crypto.verify_hello(alice_id_priv.public_key(), ALICE_ID,
                              alice_x.public_key().public_bytes_raw(), alice_sig)

    out = REPO_ROOT / "android" / "app" / "src" / "test" / "resources" / "testvectors.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(vector, fh, ensure_ascii=False, indent=2)
    print("wrote", out)
    print("alice_send", vector["alice_keys"]["send_b64"])
    print("session fp", vector["fingerprints"]["session"])


if __name__ == "__main__":
    main()
