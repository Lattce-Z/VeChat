"""长期身份：每个昵称一份 Ed25519 身份密钥 + 稳定 node_id，保存在 identity.json。

为什么需要它：
- 会话密钥是每次连接临时生成的（前向保密），拿它算指纹每次重连都会变；
- 要让“指纹”跨重连稳定、并且能发现对方身份被替换，必须有一个长期身份密钥。

文件结构：

    {"profiles": {"alice": {"node_id": "<32 hex>", "seed": "<base64 32B>"}}}

位置与 `settings.json` 一致：优先应用目录，不可写时退回 `%APPDATA%/VeChat`。
读不到 / 损坏 / 单条记录不合法时自动重建该昵称的身份，不打断启动。
"""

import base64
import binascii
import json
import os
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from config import IDENTITY_FILE, app_dir


@dataclass
class Identity:
    profile: str
    node_id: str
    private_key: Ed25519PrivateKey


def _fallback_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "VeChat"


def _writable(directory: Path) -> bool:
    probe = directory / ".vechat_identity_probe"
    try:
        with open(probe, "a", encoding="utf-8"):
            pass
        return True
    except OSError:
        return False
    finally:
        try:
            probe.unlink()
        except OSError:
            pass


def identity_path() -> Path:
    primary = app_dir() / IDENTITY_FILE
    if primary.exists():
        return primary
    if _writable(app_dir()):
        return primary
    try:
        fallback = _fallback_dir()
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback / IDENTITY_FILE
    except OSError:
        return primary


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_atomic(path: Path, data: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".identity-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return True
    except OSError:
        return False


def _decode_entry(entry) -> Identity | None:
    if not isinstance(entry, dict):
        return None
    node_id = entry.get("node_id")
    seed_b64 = entry.get("seed")
    if not isinstance(node_id, str) or not node_id:
        return None
    try:
        seed = base64.b64decode(seed_b64, validate=True)
    except (binascii.Error, ValueError, TypeError):
        return None
    if len(seed) != 32:
        return None
    try:
        private_key = Ed25519PrivateKey.from_private_bytes(seed)
    except ValueError:
        return None
    return Identity(profile="", node_id=node_id, private_key=private_key)


def load_identity(profile: str, path=None) -> Identity:
    """读取（或首次生成）某个昵称的身份。任何 IO 失败都退化为内存身份。"""
    profile = str(profile or "user")
    target = Path(path) if path is not None else identity_path()
    data = _read(target)
    profiles = data.get("profiles")
    if not isinstance(profiles, dict):
        profiles = {}

    identity = _decode_entry(profiles.get(profile))
    if identity is not None:
        identity.profile = profile
        return identity

    node_id = uuid.uuid4().hex
    seed = os.urandom(32)
    private_key = Ed25519PrivateKey.from_private_bytes(seed)
    profiles[profile] = {
        "node_id": node_id,
        "seed": base64.b64encode(seed).decode("ascii"),
    }
    data["profiles"] = profiles
    _write_atomic(target, data)      # 写失败也不影响本次运行
    return Identity(profile=profile, node_id=node_id, private_key=private_key)
