"""拍摄时间（EXIF DateTimeOriginal）读取与缓存。

为什么单独做一层
----------------
按「拍摄时间」排序必须逐张读 EXIF，而不是用文件修改时间（复制/编辑/导出都会改
mtime，拍完再拷进电脑就会全乱）。但大目录逐张读盘很慢，RAW 还要开 rawpy 头信息，
因此这里仿照 `ai/score_cache` 的做法加一层缓存：

- 键为「绝对路径」，用 **mtime 失效**：照片被旋转/编辑后 mtime 变化，旧值自动作废；
- 内存 memo + 应用数据目录 JSON 两级，第二次浏览/第二次排序基本零开销；
- `warm()` 供工作线程批量补齐缺失项，末尾一次性落盘（避免边扫边写）；
- 纯标准库 + image_io，无 PySide 依赖，可在工作线程安全调用。

取不到拍摄时间的照片（截图、导出图、部分 RAW）返回空串，由调用方决定回退策略。
"""
import json
import os
import sys
import threading
from typing import Callable, Dict, Iterable, List, Optional

from src.core.image_io import extract_exif, normalize_exif_time

_APP = "AI摄影管家"
_STORE_NAME = "shoot_times.json"

_lock = threading.Lock()
_memo: Dict[tuple, str] = {}      # (abspath, mtime) -> 归一化时间串
_store: Optional[dict] = None     # {abspath: {"mtime": float, "t": str}}


def _store_path() -> str:
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.path.expanduser("~/.local/share")
    d = os.path.join(base, _APP)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, _STORE_NAME)


def _load() -> dict:
    global _store
    if _store is not None:
        return _store
    try:
        with open(_store_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        _store = data if isinstance(data, dict) else {}
    except Exception:
        _store = {}
    return _store


def _save() -> None:
    with _lock:
        try:
            with open(_store_path(), "w", encoding="utf-8") as f:
                json.dump(_load(), f, ensure_ascii=False)
        except Exception:
            pass


def _mtime_of(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def read_shoot_time(path: str) -> str:
    """直接读盘取拍摄时间（不经缓存）；取不到返回空串。任何异常都吞掉。"""
    try:
        meta = extract_exif(path)
    except Exception:
        return ""
    return normalize_exif_time((meta or {}).get("datetime_taken"))


def cached(path: str, mtime: Optional[float] = None) -> Optional[str]:
    """只查缓存：命中返回时间串（可能是空串=已确认无拍摄时间）；未命中返回 None。"""
    abspath = os.path.abspath(path)
    mt = _mtime_of(path) if mtime is None else mtime
    hit = _memo.get((abspath, mt))
    if hit is not None:
        return hit
    entry = _load().get(abspath)
    if entry and abs(float(entry.get("mtime", 0)) - float(mt)) <= 1.0:
        t = str(entry.get("t", ""))
        _memo[(abspath, mt)] = t
        return t
    return None


def get(path: str, mtime: Optional[float] = None) -> str:
    """取拍摄时间：缓存优先，未命中才读盘并记住。"""
    mt = _mtime_of(path) if mtime is None else mtime
    hit = cached(path, mt)
    if hit is not None:
        return hit
    t = read_shoot_time(path)
    with _lock:
        _memo[(os.path.abspath(path), mt)] = t
        _load()[os.path.abspath(path)] = {"mtime": float(mt), "t": t}
    return t


def cached_many(paths: Iterable[str]) -> Dict[str, str]:
    """批量取**缓存命中**的项（不读 EXIF），用于排序前先拿到已知值。"""
    out: Dict[str, str] = {}
    for p in paths:
        v = cached(p)
        if v is not None:
            out[p] = v
    return out


def warm(paths: List[str], progress_cb: Optional[Callable[[int, int], None]] = None,
         should_stop: Optional[Callable[[], bool]] = None) -> Dict[str, str]:
    """补齐缺失的拍摄时间并落盘。返回 {path: 时间串}（含已缓存项）。

    供工作线程调用；`should_stop()` 返回 True 时提前结束（切换目录/关窗）。
    """
    total = len(paths)
    out: Dict[str, str] = {}
    dirty = False
    for i, p in enumerate(paths):
        if should_stop and should_stop():
            break
        mt = _mtime_of(p)
        v = cached(p, mt)
        if v is None:
            v = read_shoot_time(p)
            with _lock:
                _memo[(os.path.abspath(p), mt)] = v
                _load()[os.path.abspath(p)] = {"mtime": float(mt), "t": v}
            dirty = True
        out[p] = v
        if progress_cb:
            progress_cb(i + 1, total)
    if dirty:
        _save()
    return out


def sort_key(time_str: str, fallback_mtime: float = 0.0):
    """排序键：有拍摄时间的排在前面并按时间倒序，无拍摄时间的按回退时间(文件 mtime)倒序。

    返回元组可直接用于 `sorted(..., key=..., reverse=True)`。
    """
    t = (time_str or "").strip()
    return (1 if t else 0, t, float(fallback_mtime or 0.0))


def reset_cache_for_tests() -> None:
    """仅测试用：清空内存缓存与磁盘缓存句柄。"""
    global _store
    with _lock:
        _memo.clear()
        _store = None
