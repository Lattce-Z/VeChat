import os
import tempfile
import unittest
from pathlib import Path

from config import MAX_FILENAME_LEN
from core.files import create_receive_file, sanitize_filename


class SanitizeTest(unittest.TestCase):
    def test_path_traversal_is_stripped(self):
        self.assertEqual(sanitize_filename("../../etc/passwd"), "passwd")
        self.assertEqual(sanitize_filename(r"..\..\windows\system32\cmd.exe"), "cmd.exe")
        self.assertEqual(sanitize_filename("/absolute/path/report.pdf"), "report.pdf")

    def test_windows_reserved_names(self):
        self.assertEqual(sanitize_filename("CON"), "_CON")
        self.assertEqual(sanitize_filename("con.txt"), "_con.txt")
        self.assertEqual(sanitize_filename("LPT9.log"), "_LPT9.log")

    def test_illegal_characters_removed(self):
        self.assertEqual(sanitize_filename('a<b>c:d"e|f?g*h.png'), "abcdefgh.png")

    def test_control_characters_removed(self):
        self.assertEqual(sanitize_filename("a\x00b\x1fc.txt"), "abc.txt")

    def test_trailing_dot_and_spaces(self):
        self.assertEqual(sanitize_filename("  name.  "), "name")
        self.assertEqual(sanitize_filename("name..."), "name")

    def test_empty_becomes_file(self):
        self.assertEqual(sanitize_filename(""), "file")
        self.assertEqual(sanitize_filename("   "), "file")
        self.assertEqual(sanitize_filename("..."), "file")
        self.assertEqual(sanitize_filename(None), "file")

    def test_long_name_keeps_extension(self):
        raw = "x" * 200 + ".tar.gz"
        safe = sanitize_filename(raw)
        self.assertLessEqual(len(safe), MAX_FILENAME_LEN)
        self.assertTrue(safe.endswith(".gz"))

    def test_chinese_name_kept(self):
        self.assertEqual(sanitize_filename("测试文件.txt"), "测试文件.txt")


class CreateReceiveFileTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_duplicate_names_get_numbered(self):
        names = []
        handles = []
        for _ in range(3):
            handle, final_path, part_path, name = create_receive_file(self.dir, "a.txt")
            handles.append(handle)
            names.append(name)
            self.assertEqual(part_path.name, name + ".part")
            self.assertTrue(part_path.exists())

        self.assertEqual(names, ["a.txt", "a (1).txt", "a (2).txt"])
        for handle in handles:
            handle.close()

    def test_part_file_is_unique_after_existing_final(self):
        handle, final_path, part_path, name = create_receive_file(self.dir, "b.txt")
        handle.write(b"hello")
        handle.close()
        os.replace(part_path, final_path)
        self.assertTrue(final_path.exists())

        handle2, final2, part2, name2 = create_receive_file(self.dir, "b.txt")
        try:
            self.assertNotEqual(final2, final_path)
            self.assertEqual(name2, "b (1).txt")
            self.assertTrue(part2.exists())
        finally:
            handle2.close()
            part2.unlink()

    def test_traversal_name_written_inside_directory(self):
        handle, final_path, part_path, name = create_receive_file(self.dir, "../../evil.txt")
        handle.close()
        self.assertEqual(name, "evil.txt")
        self.assertEqual(final_path.parent, self.dir)
        self.assertFalse(Path(self._tmp.name).parent.joinpath("evil.txt").exists())


if __name__ == "__main__":
    unittest.main()
