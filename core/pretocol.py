import json
from config import ENCODING

HELLO_PREFIX = "\x01VECHAT_HELLO "


def encode(msg: str) -> bytes:
    return (msg + "\n").encode(ENCODING)


def decode_line(line: str) -> str:
    return line.rstrip("\n")


def encode_hello(node_id: str, nickname: str, tcp_port: int) -> str:
    """建链后立即发送的身份行：把 node_id 绑到这条 TCP 连接上，不显示在聊天区。"""
    payload = {"node_id": node_id, "nickname": nickname, "tcp_port": tcp_port}
    return HELLO_PREFIX + json.dumps(payload, ensure_ascii=False)


def parse_hello(line: str):
    """是身份行就返回 dict，普通聊天行返回 None。"""
    if not line.startswith(HELLO_PREFIX):
        return None
    try:
        data = json.loads(line[len(HELLO_PREFIX):])
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not data.get("node_id"):
        return None
    return data
