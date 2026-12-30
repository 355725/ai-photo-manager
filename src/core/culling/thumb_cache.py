"""缩略图缓存：磁盘持久化 + 内存 LRU。

缩略图是唯一能从 RAW 里低成本拿到画面（内嵌 JPEG）的途径，
全幅解码只在需要大图预览时才做。本模块不含任何 Qt 依赖，便于单测。
"""
import hashlib
import os
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Optional

from src.core.image_io import make_thumbnail


def _cache_root() -> Path:
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Caches" / "com.aistudio.ai-photo-manager" / "thumbs"
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    else:
        base = home / ".cache"
    return base / "ai-photo-manager" / "thumbs"


def cache_stats() -> tuple:
    """缩略图缓存 (文件数, 总字节)；目录不存在时 (0, 0)。"""
    root = _cache_root()
    n, sz = 0, 0
    if root.exists():
        for f in root.rglob("*"):
            if f.is_file():
                n += 1
                sz += f.stat().st_size
    return n, sz


def clear_cache() -> int:
    """清空缩略图缓存目录，返回删除的文件数。磁盘缓存 miss 后自动重建，
    会话内内存缓存不受影响。"""
    import shutil
    root = _cache_root()
    n = 0
    if root.exists():
        for f in root.rglob("*"):
            if f.is_file():
                n += 1
        shutil.rmtree(root)
    return n


class ThumbCache:
    """按 (路径, mtime, 大小, 尺寸) 缓存缩略图 JPEG 字节。"""

    def __init__(self, size: int = 320, root: Optional[Path] = None, mem_max: int = 600):
        self.size = size
        self.root = Path(root) if root else _cache_root()
        self._mem: "OrderedDict[str, bytes]" = OrderedDict()
        self._mem_max = mem_max
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    def _key(self, path: str) -> str:
        try:
            st = os.stat(path)
            stamp = f"{st.st_mtime_ns}|{st.st_size}"
        except OSError:
            stamp = "?"
        raw = f"{os.path.abspath(path)}|{stamp}|{self.size}"
        return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()

    def _remember(self, key: str, data: bytes):
        self._mem[key] = data
        self._mem.move_to_end(key)
        while len(self._mem) > self._mem_max:
            self._mem.popitem(last=False)

    def get(self, path: str) -> Optional[bytes]:
        key = self._key(path)
        hit = self._mem.get(key)
        if hit is not None:
            self._mem.move_to_end(key)
            return hit
        fp = self.root / f"{key}.jpg"
        if fp.exists():
            try:
                data = fp.read_bytes()
            except OSError:
                data = None
            if data:
                self._remember(key, data)
                return data
        data = make_thumbnail(path, size=self.size)
        if not data:
            return None
        self._remember(key, data)
        try:
            fp.write_bytes(data)
        except OSError:
            pass
        return data
