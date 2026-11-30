import base64
import unittest

from cryptography.exceptions import InvalidTag

from core import crypto, protocol


class _ZeroPriv:
    """共享密钥全零（低阶点）的桩。"""

    def exchange(self, peer_public_key):
        return b"\x00" * 32


class CryptoTest(unittest.TestCase):
    def setUp(self):
        self.a_priv = crypto.generate_keypair()
        self.b_priv = crypto.generate_keypair()
        self.a_id = "aaaaaaaaaaaa"
        self.b_id = "bbbbbbbbbbbb"

    def _keys(self):
        a_send, a_recv = crypto.derive_keys(
            self.a_priv, self.b_priv.public_key(), self.a_id, self.b_id)
        b_send, b_recv = crypto.derive_keys(
            self.b_priv, self.a_priv.public_key(), self.b_id, self.a_id)
        return a_send, a_recv, b_send, b_recv

    def test_direction_keys_are_mirrored(self):
        a_send, a_recv, b_send, b_recv = self._keys()
        self.assertEqual(a_send, b_recv)
        self.assertEqual(a_recv, b_send)
        self.assertNotEqual(a_send, a_recv)

    def test_encrypt_decrypt_across_peers(self):
        a_send, _, _, b_recv = self._keys()
        env = crypto.encrypt(a_send, protocol.make_chat("你好", 1.0))
        self.assertEqual(env["type"], "enc")
        inner = crypto.decrypt(b_recv, env)
        self.assertEqual(inner["text"], "你好")
        self.assertEqual(inner["ts"], 1.0)

    def test_decrypt_with_wrong_key_raises_invalid_tag(self):
        a_send, a_recv, _, _ = self._keys()
        env = crypto.encrypt(a_send, protocol.make_chat("x", 1.0))
        with self.assertRaises(InvalidTag):
            crypto.decrypt(a_recv, env)

    def test_public_key_roundtrip(self):
        b64 = crypto.public_key_b64(self.a_priv)
        parsed = crypto.parse_public_key(b64)
        self.assertEqual(parsed.public_bytes_raw(), self.a_priv.public_key().public_bytes_raw())

    def test_invalid_public_keys(self):
        bad_inputs = [
            "",
            None,
            "!!!notbase64!!!",
            base64.b64encode(b"\x01" * 31).decode(),   # 长度不对
            base64.b64encode(b"\x01" * 33).decode(),
        ]
        for value in bad_inputs:
            with self.assertRaises(crypto.CryptoError, msg=repr(value)):
                crypto.parse_public_key(value)

    def test_fingerprint_is_stable_and_differs(self):
        fp_a = crypto.fingerprint(self.a_priv.public_key())
        fp_a2 = crypto.fingerprint(crypto.public_key_b64(self.a_priv))
        fp_b = crypto.fingerprint(self.b_priv.public_key())
        self.assertEqual(fp_a, fp_a2)
        self.assertEqual(len(fp_a), 16)
        self.assertNotEqual(fp_a, fp_b)

    def test_session_fingerprint_matches_on_both_sides(self):
        id_a = crypto.generate_identity_private()
        id_b = crypto.generate_identity_private()
        fp_ab = crypto.session_fingerprint(id_a.public_key(), id_b.public_key())
        fp_ba = crypto.session_fingerprint(id_b.public_key(), id_a.public_key())
        self.assertEqual(fp_ab, fp_ba)
        self.assertEqual(len(fp_ab), 16)

    def test_identity_fingerprint_is_stable(self):
        id_a = crypto.generate_identity_private()
        fp = crypto.identity_fingerprint(id_a.public_key())
        fp2 = crypto.identity_fingerprint(crypto.identity_public_b64(id_a))
        self.assertEqual(fp, fp2)
        self.assertEqual(len(fp), 16)

    def test_hello_signature_roundtrip(self):
        id_a = crypto.generate_identity_private()
        session_pub = crypto.generate_keypair().public_key().public_bytes_raw()
        sig = crypto.sign_hello(id_a, "nodeA", session_pub)
        self.assertTrue(crypto.verify_hello(id_a.public_key(), "nodeA", session_pub, sig))

    def test_hello_signature_rejects_tampering(self):
        id_a = crypto.generate_identity_private()
        session_pub = crypto.generate_keypair().public_key().public_bytes_raw()
        sig = crypto.sign_hello(id_a, "nodeA", session_pub)
        other_pub = crypto.generate_keypair().public_key().public_bytes_raw()

        self.assertFalse(crypto.verify_hello(id_a.public_key(), "nodeB", session_pub, sig))
        self.assertFalse(crypto.verify_hello(id_a.public_key(), "nodeA", other_pub, sig))

        other_identity = crypto.generate_identity_private()
        self.assertFalse(crypto.verify_hello(other_identity.public_key(), "nodeA",
                                             session_pub, sig))

        raw = bytearray(base64.b64decode(sig, validate=True))
        raw[0] ^= 0xFF
        bad = base64.b64encode(bytes(raw)).decode()
        self.assertFalse(crypto.verify_hello(id_a.public_key(), "nodeA", session_pub, bad))
        self.assertFalse(crypto.verify_hello(id_a.public_key(), "nodeA", session_pub, ""))
        self.assertFalse(crypto.verify_hello(id_a.public_key(), "nodeA", session_pub, "!!"))

    def test_parse_identity_key(self):
        id_a = crypto.generate_identity_private()
        b64 = crypto.identity_public_b64(id_a)
        self.assertEqual(crypto.parse_identity_key(b64).public_bytes_raw(),
                         id_a.public_key().public_bytes_raw())
        for value in ("", None, "!!!!", base64.b64encode(b"\x01" * 31).decode()):
            with self.assertRaises(crypto.CryptoError, msg=repr(value)):
                crypto.parse_identity_key(value)

    def test_low_order_shared_secret_rejected(self):
        with self.assertRaises(crypto.CryptoError):
            crypto.derive_keys(_ZeroPriv(), self.b_priv.public_key(), self.a_id, self.b_id)

    def test_decrypt_rejects_malformed_envelope(self):
        a_send, _, _, _ = self._keys()
        with self.assertRaises(crypto.CryptoError):
            crypto.decrypt(a_send, {"type": "hello"})
        with self.assertRaises(crypto.CryptoError):
            crypto.decrypt(a_send, {"type": "enc", "nonce": "bad", "data": "bad"})
        with self.assertRaises(crypto.CryptoError):
            crypto.decrypt(a_send, {"type": "enc",
                                    "nonce": base64.b64encode(b"\x00" * 11).decode(),
                                    "data": "AAAA"})


if __name__ == "__main__":
    unittest.main()
