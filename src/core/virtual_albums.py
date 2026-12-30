"""自建相册（虚拟相册）：用户挑照片组成一册，与磁盘文件夹无关。

与「文件夹册」的区别：文件夹册 = 一个目录；自建册 = **跨目录挑出来的一组照片**，
像手机相册那样。照片只记绝对路径，**不复制、不移动任何文件**。

- 落盘 JSON：Application Support/AI摄影管家/virtual_albums.json（沿用 photo_marks 的数据目录）
- 结构：[{name, paths, cover, pinned, created}]，列表顺序 = 相册簿里的显示顺序
- 无 PySide 依赖，线程锁保护，可在工作线程安全调用
"""
import json
import os
import threading
import time
from typing import Optional

from src.utils.logger import get_logger

logger = get_logger()

_APP = "AI摄影管家"
_STORE_NAME = "virtual_albums.json"
MAX_NAME = 60

_lock = threading.Lock()
_store: Optional[list] = None


def _store_path() -> str:
    if os.sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.path.expanduser("~/.local/share")
    d = os.path.join(base, _APP)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, _STORE_NAME)


def _load() -> list:
    global _store
    if _store is not None:
        return _store
    try:
        with open(_store_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        _store = _clean(data)
    except Exception:
        _store = []
    return _store


def _clean(data) -> list:
    """容错：坏数据当没有，字段缺失补默认值（别让一条脏记录毁掉整册）。"""
    if not isinstance(data, list):
        return []
    out = []
    for e in data:
        if not isinstance(e, dict):
            continue
        name = str(e.get("name") or "").strip()
        if not name:
            continue
        paths = e.get("paths")
        paths = [str(p) for p in paths if isinstance(p, str) and p] \
            if isinstance(paths, list) else []
        seen, uniq = set(), []
        for p in paths:
            if p not in seen:
                seen.add(p)
                uniq.append(p)
        try:
            created = float(e.get("created") or 0)
        except (TypeError, ValueError):
            created = 0.0
        out.append({"name": name,
                    "paths": uniq,
                    "cover": str(e.get("cover") or ""),
                    "pinned": bool(e.get("pinned")),
                    "created": created})
    return out


def _save() -> None:
    try:
        with open(_store_path(), "w", encoding="utf-8") as f:
            json.dump(_load(), f, ensure_ascii=False, indent=2)
    except Exception as exc:
        logger.warning("自建相册保存失败：%s", exc)


def _find(name: str) -> Optional[dict]:
    key = str(name or "").strip()
    for e in _load():
        if e["name"] == key:
            return e
    return None


def list_albums() -> list:
    """全部自建册副本（按相册簿显示顺序）。"""
    with _lock:
        return [dict(e, paths=list(e["paths"])) for e in _load()]


def names() -> list:
    with _lock:
        return [e["name"] for e in _load()]


def get(name: str) -> Optional[dict]:
    with _lock:
        e = _find(name)
        return dict(e, paths=list(e["paths"])) if e else None


def create(name: str) -> bool:
    """新建空册；重名或空名返回 False。"""
    key = str(name or "").strip()[:MAX_NAME]
    if not key:
        return False
    with _lock:
        if _find(key):
            return False
        _load().append({"name": key, "paths": [], "cover": "",
                        "pinned": False, "created": time.time()})
        _save()
        return True


def rename(old: str, new: str) -> bool:
    """改名；新名为空 / 与他人重名则不改，返回是否成功。"""
    key = str(new or "").strip()[:MAX_NAME]
    if not key:
        return False
    with _lock:
        e = _find(old)
        if e is None or key == e["name"]:
            return e is not None
        if _find(key):
            return False
        e["name"] = key
        _save()
        return True


def delete(name: str) -> bool:
    """删册（只删这份清单，磁盘上的照片一张都不动）。"""
    with _lock:
        e = _find(name)
        if e is None:
            return False
        _load().remove(e)
        _save()
        return True


def add_paths(name: str, paths) -> int:
    """把照片加进某册（去重），返回实际新增张数。"""
    with _lock:
        e = _find(name)
        if e is None:
            return 0
        known = set(e["paths"])
        fresh = []
        for p in (paths or []):
            if not p:
                continue
            ap = os.path.abspath(str(p))
            if ap in known:          # 已在册里（或本次传入重复）就跳过
                continue
            known.add(ap)
            fresh.append(ap)
        if not fresh:
            return 0
        e["paths"].extend(fresh)
        _save()
        return len(fresh)


def remove_paths(name: str, paths) -> int:
    """从某册移除照片（只出册，不删文件），返回移除张数。"""
    drop = {os.path.abspath(str(p)) for p in (paths or []) if p}
    with _lock:
        e = _find(name)
        if e is None or not drop:
            return 0
        before = len(e["paths"])
        e["paths"] = [p for p in e["paths"] if p not in drop]
        if e["cover"] in drop:
            e["cover"] = ""          # 封面被移出 → 回到自动挑
        moved = before - len(e["paths"])
        if moved:
            _save()
        return moved


def set_cover(name: str, path: str) -> bool:
    """指定封面（空串 = 恢复自动挑）。"""
    with _lock:
        e = _find(name)
        if e is None:
            return False
        e["cover"] = os.path.abspath(str(path)) if path else ""
        _save()
        return True


def set_pinned(name: str, on: bool) -> bool:
    with _lock:
        e = _find(name)
        if e is None:
            return False
        e["pinned"] = bool(on)
        _save()
        return True


def move(name: str, delta: int) -> bool:
    """在相册簿里上移/下移（delta=-1 上移，+1 下移）。到头则不动。"""
    with _lock:
        data = _load()
        e = _find(name)
        if e is None:
            return False
        i = data.index(e)
        j = max(0, min(len(data) - 1, i + delta))
        if i != j:
            data.insert(j, data.pop(i))
            _save()
        return True


def existing_paths(name: str) -> list:
    """该册当前**还存在于磁盘**的照片（盘没挂/文件删了就不列出来）。

    只影响显示，不修改存档——外接盘重新挂上后照片会自己回来。
    """
    with _lock:
        e = _find(name)
        return [p for p in e["paths"] if os.path.exists(p)] if e else []


def reset_cache_for_tests() -> None:
    global _store
    with _lock:
        _store = None
