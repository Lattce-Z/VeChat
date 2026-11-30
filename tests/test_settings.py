import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import settings as settings_mod


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "settings.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_roundtrip(self):
        self.assertTrue(settings_mod.save_settings({"nickname": "alice"}, path=self.path))
        self.assertEqual(settings_mod.load_settings(self.path), {"nickname": "alice"})

    def test_missing_file_returns_empty(self):
        self.assertEqual(settings_mod.load_settings(self.dir / "nope.json"), {})
        # 传目录不该抛异常
        self.assertEqual(settings_mod.load_settings(self.dir), {})

    def test_corrupt_json_returns_empty(self):
        self.path.write_text("{not valid json", encoding="utf-8")
        self.assertEqual(settings_mod.load_settings(self.path), {})

    def test_non_dict_json_returns_empty(self):
        self.path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
        self.assertEqual(settings_mod.load_settings(self.path), {})

    def test_save_keeps_existing_keys(self):
        self.assertTrue(settings_mod.save_settings({"nickname": "bob"}, path=self.path))
        self.assertTrue(settings_mod.save_settings({"theme": "dark"}, path=self.path))
        data = settings_mod.load_settings(self.path)
        self.assertEqual(data.get("nickname"), "bob")
        self.assertEqual(data.get("theme"), "dark")

    def test_save_overwrites_same_key(self):
        settings_mod.save_settings({"nickname": "bob"}, path=self.path)
        settings_mod.save_settings({"nickname": "carol"}, path=self.path)
        self.assertEqual(settings_mod.load_settings(self.path)["nickname"], "carol")

    def test_save_rejects_non_dict(self):
        self.assertFalse(settings_mod.save_settings(["nickname"], path=self.path))

    def test_atomic_write_leaves_no_temp_files(self):
        settings_mod.save_settings({"nickname": "dave"}, path=self.path)
        leftovers = [p.name for p in self.dir.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])


class TrustedIdentityTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self._patcher = mock.patch.object(settings_mod, "app_dir", lambda: self.dir)
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        self._tmp.cleanup()

    def test_unknown_node_has_none(self):
        self.assertIsNone(settings_mod.get_trusted_identity("nope"))

    def test_store_and_read_back(self):
        identity = "AAAA" + "A" * 40
        self.assertTrue(settings_mod.set_trusted_identity("node1", identity))
        self.assertEqual(settings_mod.get_trusted_identity("node1"), identity)
        self.assertIsNone(settings_mod.get_trusted_identity("node2"))

    def test_update_overwrites(self):
        settings_mod.set_trusted_identity("node1", "old")
        settings_mod.set_trusted_identity("node1", "new")
        self.assertEqual(settings_mod.get_trusted_identity("node1"), "new")

    def test_two_nodes_kept(self):
        settings_mod.set_trusted_identity("node1", "a")
        settings_mod.set_trusted_identity("node2", "b")
        self.assertEqual(settings_mod.get_trusted_identity("node1"), "a")
        self.assertEqual(settings_mod.get_trusted_identity("node2"), "b")

    def test_nickname_survives_trust_update(self):
        settings_mod.save_settings({"nickname": "alice"})
        settings_mod.set_trusted_identity("node1", "a")
        self.assertEqual(settings_mod.load_settings()["nickname"], "alice")

    def test_invalid_args_rejected(self):
        self.assertFalse(settings_mod.set_trusted_identity("", "a"))
        self.assertFalse(settings_mod.set_trusted_identity("node1", ""))
        self.assertFalse(settings_mod.set_trusted_identity(None, None))


if __name__ == "__main__":
    unittest.main()
