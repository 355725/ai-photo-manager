"""作品元数据：用户可编辑的每张照片「作品信息」（标题 / 描述 / 拍摄位置）。

与 `gallery_meta`（只读 EXIF 类别 + GPS）不同，这里是用户**主动录入**、随照片长期
保存的「作品级」元数据——让照片从「文件」变成「作品」，并反喂 AI 找图与作品信息展示。

设计要点：
- 按绝对路径索引（用户录入数据，不随文件内容/mtime 变化而失效，重扫目录也不丢）。
- JSON 落盘到 Application Support/AI摄影管家/work_meta.json（沿用 gallery_meta 的数据目录）。
- 无 PySide 依赖，可在工作线程安全调用（线程锁保护读写）。
- 三件套全部可选：title / description 为字符串，location 为 {lat, lon, place} 或 None。
"""
import json
import os
import threading
from typing import Dict, List, Optional, Tuple

from src.utils.logger import get_logger

logger = get_logger()

_APP = "AI摄影管家"          # 数据目录沿用旧名，与 gallery_meta 共用，避免分裂成两份缓存
_STORE_NAME = "work_meta.json"

_lock = threading.Lock()
_store: Optional[dict] = None      # {abspath: {"title": str, "description": str, "location": {...}|None}}


def _store_path() -> str:
    if os.sys.platform == "darwin":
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
    try:
        with open(_store_path(), "w", encoding="utf-8") as f:
            json.dump(_load(), f, ensure_ascii=False, indent=2)
    except Exception as exc:
        logger.warning("作品元数据保存失败：%s", exc)


def _entry(path: str) -> dict:
    """取该路径的当前条目（不存在则初始化空条目）。调用方需持锁。"""
    abspath = os.path.abspath(path)
    e = _load().get(abspath)
    if e is None:
        e = {"title": "", "description": "", "location": None}
        _load()[abspath] = e
    return e


def _normalize_location(loc) -> Optional[dict]:
    """把各种输入归一化成 {"lat": float, "lon": float, "place": str} 或 None。"""
    if loc is None:
        return None
    if isinstance(loc, dict):
        try:
            lat = float(loc.get("lat"))
            lon = float(loc.get("lon"))
        except (TypeError, ValueError):
            return None
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return None
        return {"lat": round(lat, 6), "lon": round(lon, 6),
                "place": str(loc.get("place") or "")}
    return None


# ------------------------------ 读取 ------------------------------
def get(path: str) -> dict:
    """返回该照片的作品元数据副本：{title, description, location|None}。"""
    with _lock:
        e = _entry(path)
        return {
            "title": e.get("title") or "",
            "description": e.get("description") or "",
            "location": dict(e["location"]) if e.get("location") else None,
        }


def get_title(path: str) -> str:
    with _lock:
        return _entry(path).get("title") or ""


def get_description(path: str) -> str:
    with _lock:
        return _entry(path).get("description") or ""


def get_location(path: str) -> Optional[Tuple[float, float, str]]:
    """返回 (lat, lon, place) 或 None。"""
    with _lock:
        loc = _entry(path).get("location")
        if not loc:
            return None
        return (float(loc["lat"]), float(loc["lon"]), str(loc.get("place") or ""))


# ------------------------------ 写入 ------------------------------
def set_title(path: str, title: str) -> None:
    with _lock:
        _entry(path)["title"] = (title or "").strip()
        _save()


def set_description(path: str, description: str) -> None:
    with _lock:
        _entry(path)["description"] = description or ""
        _save()


def set_location(path: str, lat: float, lon: float, place: str = "") -> None:
    """设置拍摄位置。lat/lon 非法时抛 ValueError（调用方负责校验）。"""
    norm = _normalize_location({"lat": lat, "lon": lon, "place": place})
    if norm is None:
        raise ValueError("无效的经纬度")
    with _lock:
        _entry(path)["location"] = norm
        _save()


def clear_location(path: str) -> None:
    with _lock:
        _entry(path)["location"] = None
        _save()


def set_work(path: str, title: Optional[str] = None,
             description: Optional[str] = None,
             location: Optional[dict] = None) -> None:
    """批量更新（仅更新传了非 None 的字段）。"""
    with _lock:
        e = _entry(path)
        if title is not None:
            e["title"] = title.strip()
        if description is not None:
            e["description"] = description
        if location is not None:
            e["location"] = _normalize_location(location)
        _save()


def has_work(path: str) -> bool:
    """该照片是否录入过任意作品信息（供筛选/标记用）。"""
    with _lock:
        e = _entry(path)
        if (e.get("title") or "").strip():
            return True
        if (e.get("description") or "").strip():
            return True
        return bool(e.get("location"))


def all_with_location() -> List[Tuple[str, float, float, str]]:
    """返回所有录入了位置的照片：[(path, lat, lon, place), ...]。"""
    out = []
    with _lock:
        for p, e in _load().items():
            loc = e.get("location")
            if loc:
                try:
                    out.append((p, float(loc["lat"]), float(loc["lon"]),
                               str(loc.get("place") or "")))
                except (KeyError, TypeError, ValueError):
                    continue
    return out


def reset_cache_for_tests() -> None:
    global _store
    with _lock:
        _store = None
