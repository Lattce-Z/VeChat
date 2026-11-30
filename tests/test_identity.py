import json
import tempfile
import unittest
from pathlib import Path

from core import crypto
from core.identity import load_identity


class IdentityTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "identity.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_first_call_creates_and_persists(self):
        first = load_identity("alice", path=self.path)
        self.assertTrue(self.path.exists())
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertIn("alice", data["profiles"])
        self.assertEqual(len(first.node_id), 32)

        second = load_identity("alice", path=self.path)
        self.assertEqual(first.node_id, second.node_id)
        self.assertEqual(first.private_key.public_key().public_bytes_raw(),
                         second.private_key.public_key().public_bytes_raw())

    def test_profiles_are_independent(self):
        alice = load_identity("alice", path=self.path)
        bob = load_identity("bob", path=self.path)
        self.assertNotEqual(alice.node_id, bob.node_id)
        self.assertNotEqual(crypto.identity_public_b64(alice.private_key),
                            crypto.identity_public_b64(bob.private_key))
        # 两个 profile 共存于同一个文件
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(set(data["profiles"]), {"alice", "bob"})

    def test_unrelated_profile_unaffected_by_new_one(self):
        alice = load_identity("alice", path=self.path)
        load_identity("bob", path=self.path)
        alice2 = load_identity("alice", path=self.path)
        self.assertEqual(alice.node_id, alice2.node_id)

    def test_corrupt_file_regenerates(self):
        self.path.write_text("{not json", encoding="utf-8")
        identity = load_identity("alice", path=self.path)
        self.assertEqual(len(identity.node_id), 32)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertIn("alice", data["profiles"])

    def test_bad_seed_regenerates(self):
        import base64
        self.path.write_text(json.dumps({
            "profiles": {"alice": {"node_id": "deadbeef", "seed": base64.b64encode(b"x").decode()}}
        }), encoding="utf-8")
        identity = load_identity("alice", path=self.path)
        self.assertNotEqual(identity.node_id, "deadbeef")
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotEqual(data["profiles"]["alice"]["node_id"], "deadbeef")

    def test_missing_file_is_created(self):
        target = Path(self._tmp.name) / "nested" / "identity.json"
        identity = load_identity("carol", path=target)
        self.assertTrue(target.exists())
        self.assertEqual(len(identity.node_id), 32)


if __name__ == "__main__":
    unittest.main()
