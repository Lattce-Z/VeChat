"""协议层：只负责「消息字典 ↔ 字节流」的编解码，不碰 socket / 加密 / UI。

线格式：每行一个 JSON 对象（UTF-8，`\\n` 结尾）。`ensure_ascii=True` 保证整行是
ASCII，中文昵称、中文文件名都安全；二进制一律 base64。

两类信封：
    明文  {"type": "hello", ...}         —— 只用于握手，交换 node_id / 公钥
    密文  {"type": "enc", "nonce", "data"} —— 握手之后的全部流量
`enc` 解密后的内部消息类型是 chat / file_begin / file_chunk / file_end / file_abort。
"""

import json

from config import ENCODING, PROTOCOL_VERSION

# 单行上限 256 KiB：文件块 64 KiB 给 base64 留足余量，同时挡住恶意超长行
MAX_LINE = 256 * 1024

ENVELOPE_HELLO = "hello"
ENVELOPE_ENC = "enc"

INNER_CHAT = "chat"
INNER_FILE_BEGIN = "file_begin"
INNER_FILE_CHUNK = "file_chunk"
INNER_FILE_END = "file_end"
INNER_FILE_ABORT = "file_abort"


class ProtocolError(Exception):
    """报文不符合协议（非法 JSON、缺 type、超长行等）。"""


def encode(env: dict) -> bytes:
    """把一个信封编码成一行字节。"""
    if not isinstance(env, dict):
        raise ProtocolError("envelope must be a dict")
    if not isinstance(env.get("type"), str) or not env["type"]:
        raise ProtocolError("envelope must have a string type")
    line = json.dumps(env, ensure_ascii=True, separators=(",", ":"))
    return (line + "\n").encode(ENCODING)


def decode_line(line: bytes) -> dict:
    """把一行字节解析成信封字典。"""
    if not isinstance(line, (bytes, bytearray)):
        raise ProtocolError("line must be bytes")
    if not line:
        raise ProtocolError("empty line")
    if len(line) > MAX_LINE:
        raise ProtocolError("line too long")
    try:
        data = json.loads(bytes(line).decode(ENCODING))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"invalid json: {exc}") from exc
    if not isinstance(data, dict):
        raise ProtocolError("envelope must be a JSON object")
    if not isinstance(data.get("type"), str) or not data["type"]:
        raise ProtocolError("envelope must have a string type")
    return data


# ---------- 信封构造 ----------

def make_hello(node_id: str, nickname: str, tcp_port: int, public_key_b64: str,
               identity_key_b64: str = "", signature_b64: str = "",
               version: int = PROTOCOL_VERSION) -> dict:
    return {
        "type": ENVELOPE_HELLO,
        "version": version,
        "node_id": node_id,
        "nickname": nickname,
        "tcp_port": int(tcp_port),
        "public_key": public_key_b64,        # 本次会话的临时 X25519 公钥
        "identity_key": identity_key_b64,    # 长期 Ed25519 身份公钥
        "signature": signature_b64,          # 身份私钥对 node_id + 会话公钥的签名
    }


def make_enc(nonce_b64: str, data_b64: str) -> dict:
    return {"type": ENVELOPE_ENC, "nonce": nonce_b64, "data": data_b64}


# ---------- 内部消息构造 ----------

def make_chat(text: str, ts: float) -> dict:
    return {"type": INNER_CHAT, "text": str(text), "ts": float(ts)}


def make_file_begin(file_id: str, name: str, size: int) -> dict:
    return {"type": INNER_FILE_BEGIN, "file_id": file_id, "name": name, "size": int(size)}


def make_file_chunk(file_id: str, seq: int, data_b64: str) -> dict:
    return {"type": INNER_FILE_CHUNK, "file_id": file_id, "seq": int(seq), "data": data_b64}


def make_file_end(file_id: str, sha256_hex: str) -> dict:
    return {"type": INNER_FILE_END, "file_id": file_id, "sha256": sha256_hex}


def make_file_abort(file_id: str, reason: str) -> dict:
    return {"type": INNER_FILE_ABORT, "file_id": file_id, "reason": str(reason)}
