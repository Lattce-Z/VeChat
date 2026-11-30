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
        fp_ab = crypto.session_fingerprint(self.a_priv.public_key(),
                                           self.b_priv.public_key())
        fp_ba = crypto.session_fingerprint(self.b_priv.public_key(),
                                           self.a_priv.public_key())
        self.assertEqual(fp_ab, fp_ba)
        self.assertEqual(len(fp_ab), 16)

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
