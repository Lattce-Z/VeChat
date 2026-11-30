import unittest

from core import protocol


class ProtocolTest(unittest.TestCase):
    def test_hello_roundtrip(self):
        env = protocol.make_hello("abc123", "alice", 5000, "AA" * 32,
                                  "BB" * 32, "CC" * 64)
        decoded = protocol.decode_line(protocol.encode(env))
        self.assertEqual(decoded, env)
        self.assertEqual(decoded["type"], "hello")
        self.assertEqual(decoded["version"], protocol.PROTOCOL_VERSION)
        self.assertEqual(decoded["identity_key"], "BB" * 32)
        self.assertEqual(decoded["signature"], "CC" * 64)

    def test_chinese_nickname_is_ascii_on_the_wire(self):
        env = protocol.make_hello("abc", "小明", 5000, "AA" * 32)
        line = protocol.encode(env)
        line.decode("ascii")          # 不抛异常即说明整行 ASCII
        self.assertEqual(protocol.decode_line(line)["nickname"], "小明")

    def test_enc_roundtrip(self):
        env = protocol.make_enc("bm9uY2U=", "ZGF0YQ==")
        self.assertEqual(protocol.decode_line(protocol.encode(env)), env)

    def test_inner_message_builders(self):
        self.assertEqual(protocol.make_chat("hi", 1.5),
                         {"type": "chat", "text": "hi", "ts": 1.5})
        self.assertEqual(protocol.make_file_begin("f", "a.txt", 3),
                         {"type": "file_begin", "file_id": "f", "name": "a.txt", "size": 3})
        self.assertEqual(protocol.make_file_chunk("f", 2, "QUJD"),
                         {"type": "file_chunk", "file_id": "f", "seq": 2, "data": "QUJD"})
        self.assertEqual(protocol.make_file_end("f", "0" * 64),
                         {"type": "file_end", "file_id": "f", "sha256": "0" * 64})
        self.assertEqual(protocol.make_file_abort("f", "no"),
                         {"type": "file_abort", "file_id": "f", "reason": "no"})

    def test_oversized_line_rejected(self):
        line = b'{"type":"chat","text":"' + b"a" * protocol.MAX_LINE + b'"}'
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_line(line)

    def test_invalid_json_rejected(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_line(b"not json\n")

    def test_missing_type_rejected(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_line(b'{"text":"hi"}')

    def test_non_object_rejected(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_line(b"[1,2,3]")

    def test_encoding_rejects_bad_envelope(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.encode({"no_type": 1})
        with self.assertRaises(protocol.ProtocolError):
            protocol.encode("not a dict")


if __name__ == "__main__":
    unittest.main()
