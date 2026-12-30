"""照片标注：星级 / 旗标 / 色标 / 收藏 / 已导出（用户主动标注，与 AI 结果分离）。

**唯一标注存储**：星级、旗标、色标、收藏（fav）、已导出（exported）全部只存这里；
界面读写一律走本模块。

专业图库里「算法产出的精选」和「用户自己的判断」是两套独立信息，互不覆盖：
标了 reject 的照片不再进精选，标了 pick 的会被优先保留。这也是将来做偏好
学习的标注数据基础。

- 按绝对路径索引（文件改名/重扫目录不丢）。
- JSON 落盘到 Application Support/AI摄影管家/photo_marks.json（沿用 work_meta 数据目录）。
- 无 PySide 依赖，线程锁保护，可在工作线程安全调用。
"""
import json
import os
import threading
from typing import List, Optional

from src.utils.logger import get_logger

logger = get_logger()

_APP = "AI摄影管家"
_STORE_NAME = "photo_marks.json"
FLAGS = ("", "pick", "reject")

_lock = threading.Lock()
_store: Optional[dict] = None      # {abspath: {"stars": int, "flag": str, "color": str, "fav": bool}}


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
        logger.warning("照片标注保存失败：%s", exc)


def _entry(path: str) -> dict:
    """取该路径条目（不存在则初始化）。调用方需持锁。"""
    abspath = os.path.abspath(path)
    e = _load().get(abspath)
    if e is None:
        e = {"stars": 0, "flag": "", "color": "", "fav": False, "exported": False}
        _load()[abspath] = e
    return e


def get(path: str) -> dict:
    """返回 {stars, flag, color, fav, exported} 副本。"""
    with _lock:
        e = _entry(path)
        return {"stars": int(e.get("stars") or 0),
                "flag": e.get("flag") or "",
                "color": e.get("color") or "",
                "fav": bool(e.get("fav")),
                "exported": bool(e.get("exported"))}


def peek(path: str) -> dict:
    """只读，**不创建条目**（缺省返回零值，绝不落盘空记录）。

    与 get() 的区别：get() 内部的 _entry 会给没标注过的照片插一条空记录。
    网格/瀑布流要给每张图都画一次角标，若用 get() 会把 photo_marks.json 撑成
    「全库照片各一条空记录」。批量只读场景一律用 peek()。
    """
    with _lock:
        e = _load().get(os.path.abspath(path))
        if not e:
            return {"stars": 0, "flag": "", "color": "", "fav": False,
                    "exported": False}
        return {"stars": int(e.get("stars") or 0),
                "flag": e.get("flag") or "",
                "color": e.get("color") or "",
                "fav": bool(e.get("fav")),
                "exported": bool(e.get("exported"))}


def set_stars(path: str, stars: int) -> None:
    with _lock:
        try:
            n = int(stars)
        except (TypeError, ValueError):
            n = 0
        _entry(path)["stars"] = max(0, min(5, n))
        _save()


def set_fav(path: str, on: bool) -> None:
    """收藏（♥）。与 pick 旗标相互独立：收藏只影响收藏筛选/角标，不改旗标。"""
    with _lock:
        _entry(path)["fav"] = bool(on)
        _save()


def set_flag(path: str, flag: str) -> None:
    with _lock:
        _entry(path)["flag"] = flag if flag in FLAGS else ""
        _save()


def set_color(path: str, color: str) -> None:
    with _lock:
        _entry(path)["color"] = str(color or "")
        _save()


def set_exported(path: str, on: bool = True) -> None:
    """标记「已导出」（导出收藏成功后调用；只记状态，不碰文件）。"""
    with _lock:
        _entry(path)["exported"] = bool(on)
        _save()


def export_many(paths: List[str], on: bool = True) -> int:
    """批量标记已导出，一次落盘。返回实际写入张数。"""
    with _lock:
        changed = 0
        for p in paths or []:
            e = _entry(p)
            if bool(e.get("exported")) != bool(on):
                e["exported"] = bool(on)
                changed += 1
        if changed:
            _save()
        return changed


def is_rejected(path: str) -> bool:
    with _lock:
        return _entry(path).get("flag") == "reject"


def favorite_paths() -> List[str]:
    """所有 ★ 收藏的照片绝对路径（跨文件夹；只读，不创建条目）。

    导出收藏时用：只给已收藏且文件仍存在的，过滤掉的失效路径不占导出名额。
    """
    with _lock:
        paths = sorted(
            (p for p, e in _load().items()
             if isinstance(e, dict) and bool(e.get("fav"))),
            key=lambda p: os.path.basename(p).lower())
    return [p for p in paths if os.path.isfile(p)]


def reset_cache_for_tests() -> None:
    global _store
    with _lock:
        _store = None
