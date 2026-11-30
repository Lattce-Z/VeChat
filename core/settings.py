"""本地配置持久化（目前只存昵称），JSON 单文件。

位置：优先应用目录下的 `settings.json`；应用目录不可写（例如装在
Program Files）时退回 `%APPDATA%/VeChat/settings.json`。
写入用「临时文件 + os.replace」保证原子性；任何失败都只返回 False，
绝不抛异常打断启动。
"""

import json
import os
import tempfile
from pathlib import Path

from config import SETTINGS_FILE, app_dir

DEFAULT_DATA = {"nickname": ""}


def _fallback_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "VeChat"


def _primary_path() -> Path:
    return app_dir() / SETTINGS_FILE


def _is_writable(directory: Path) -> bool:
    probe = directory / ".vechat_write_probe"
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


def settings_path() -> Path:
    """当前生效的配置文件路径（一定会返回一个路径，文件可能还不存在）。"""
    primary = _primary_path()
    if primary.exists():
        return primary
    if _is_writable(app_dir()):
        return primary
    try:
        fallback = _fallback_dir()
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback / SETTINGS_FILE
    except OSError:
        return primary


def _read(path: Path):
    """返回 (是否存在, 数据)。损坏或不合法时数据为 {}。"""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, {}
    except OSError:
        return False, {}
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return True, {}
    if not isinstance(data, dict):
        return True, {}
    return True, data


def load_settings(path=None) -> dict:
    """读取配置；不存在 / 损坏 / 类型不对都返回 {}，不抛异常。"""
    if path is not None:
        return _read(Path(path))[1]
    primary = _primary_path()
    existed, data = _read(primary)
    if existed:
        return data
    return _read(_fallback_dir() / SETTINGS_FILE)[1]


def _write_atomic(path: Path, data: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=str(path.parent))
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


def save_settings(data: dict, path=None) -> bool:
    """合并写入配置（先读旧值再更新），失败返回 False。"""
    if not isinstance(data, dict):
        return False
    target = Path(path) if path is not None else settings_path()
    merged = load_settings(target)
    merged.update(data)
    if _write_atomic(target, merged):
        return True
    if path is None and target != _fallback_dir() / SETTINGS_FILE:
        # 应用目录写不进去（只读安装目录）：退回用户目录再试一次
        try:
            fallback = _fallback_dir()
            fallback.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        return _write_atomic(fallback / SETTINGS_FILE, merged)
    return False


# ---------- 已信任的对方身份（TOFU） ----------

def get_trusted_identity(node_id: str):
    """返回之前记录的对方身份公钥（base64）；没有记录返回 None。"""
    if not isinstance(node_id, str) or not node_id:
        return None
    data = load_settings()
    table = data.get("trusted_fingerprints")
    if not isinstance(table, dict):
        return None
    value = table.get(node_id)
    if isinstance(value, str) and value:
        return value
    return None


def set_trusted_identity(node_id: str, identity_b64: str) -> bool:
    """记录 / 更新某个节点的对方身份公钥。"""
    if not isinstance(node_id, str) or not node_id:
        return False
    if not isinstance(identity_b64, str) or not identity_b64:
        return False
    data = load_settings()
    table = data.get("trusted_fingerprints")
    table = dict(table) if isinstance(table, dict) else {}
    table[node_id] = identity_b64
    return save_settings({"trusted_fingerprints": table})
