"""文件接收的磁盘侧：文件名净化、重名避让、`.part` 临时文件。

这里只处理路径与文件名，不碰 socket，便于单独测试。
"""

import hashlib
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from config import MAX_FILENAME_LEN

# Windows 文件名非法字符（/ 和 \ 也一并禁止）
_INVALID_CHARS = set('<>:"/\\|?*')
# Windows 设备保留名，不能用作文件名（大小写不敏感，扩展名不影响）
_RESERVED_NAMES = (
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def sanitize_filename(name: str, max_len: int = MAX_FILENAME_LEN) -> str:
    """把对端传来的任意名字净化成一个安全的单层文件名。

    - 两种斜杠都当路径分隔符，只取最后一段（`../../etc/passwd` → `passwd`）
    - 去掉控制字符与 `<>:"/\\|?*`
    - 去首尾空格、去尾部点
    - Windows 保留名前面加 `_`（`CON.txt` → `_CON.txt`）
    - 超长时截断，但尽量保留扩展名
    """
    if not isinstance(name, str):
        return "file"
    name = name.replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name
                   if ord(ch) >= 32 and ord(ch) != 127 and ch not in _INVALID_CHARS)
    name = name.strip(" ").rstrip(".").strip(" ")
    if not name:
        return "file"

    stem = name.split(".")[0].strip().upper()
    if stem in _RESERVED_NAMES:
        name = "_" + name

    if len(name) > max_len:
        stem, ext = os.path.splitext(name)
        keep = max_len - len(ext)
        if keep >= 8:
            name = stem[:keep].rstrip(" .") + ext
        else:
            name = name[:max_len].rstrip(" .")
        if not name:
            name = "file"
    return name


def create_receive_file(directory, raw_name: str):
    """在 directory 下预留一个不冲突的最终名，并用 `xb` 打开 `.part` 文件。

    返回 (handle, final_path, part_path, final_name)。
    重名时依次尝试 `name (1).ext`、`name (2).ext`……
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    safe = sanitize_filename(raw_name)
    stem, ext = os.path.splitext(safe)

    for i in range(0, 1000):
        cand_name = safe if i == 0 else f"{stem} ({i}){ext}"
        final_path = directory / cand_name
        part_path = directory / (cand_name + ".part")
        if final_path.exists():
            continue
        try:
            handle = open(part_path, "xb")
        except FileExistsError:
            continue
        return handle, final_path, part_path, cand_name

    # 极端情况：1000 个同名文件，用随机后缀兜底
    cand_name = f"{stem} ({uuid.uuid4().hex[:8]}){ext}"
    final_path = directory / cand_name
    part_path = directory / (cand_name + ".part")
    handle = open(part_path, "xb")
    return handle, final_path, part_path, cand_name


@dataclass
class IncomingFile:
    file_id: str
    name: str
    size: int
    final_path: Path
    part_path: Path
    handle: object
    received: int = 0
    next_seq: int = 0
    hasher: object = field(default_factory=hashlib.sha256)
    last_progress: float = 0.0

    def abort(self) -> None:
        """关闭句柄并删掉半成品，任何失败都不抛出（断线清理路径）。"""
        try:
            if self.handle:
                self.handle.close()
        except OSError:
            pass
        self.handle = None
        try:
            self.part_path.unlink()
        except OSError:
            pass
