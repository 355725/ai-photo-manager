"""图库智能相册的数据层：AI 类别 + GPS 定位。

类别（人像/风景/建筑…）来自 AI 评分缓存（`ai_scores.json`），零额外调用；
GPS 从照片 EXIF 读取，仿照 `shoot_time.py` 做两层缓存（内存 memo + JSON 落盘，
mtime 失效）。RAW 用 rawpy 读头信息代价高且多数不写 GPS——统一走 PIL，
打不开就记「无定位」，不再反复尝试。

无 PySide 依赖，可在工作线程安全调用。
"""
import json
import os
import sys
import threading
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from src.utils.logger import get_logger

logger = get_logger()

_APP = "AI摄影管家"          # 数据目录沿用旧名，避免分裂成两份缓存
_STORE_NAME = "gps_cache.json"

# AI 评分里已存在的类别（与 response_parser.CATEGORY_VALUES 对齐）
CATEGORY_KEYS = ("人像", "风景", "建筑", "星空", "美食", "旅行", "其他", "非照片")

_lock = threading.Lock()
_memo: Dict[tuple, object] = {}    # (abspath, mtime) -> (lat, lon) | ""（空串=确认无定位）
_store: Optional[dict] = None      # {abspath: {"mtime": float, "lat": float|None, "lon": float|None}}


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


# ---------------- GPS 读取 ----------------
def _dms_to_deg(value, ref: str) -> Optional[float]:
    """EXIF 的度分秒 → 十进制度。兼容 IFDRational、(分子,分母) 元组、纯数字。"""
    try:
        def _f(v):
            if isinstance(v, (list, tuple)):
                if len(v) == 2 and float(v[1]):
                    return float(v[0]) / float(v[1])
                return float(v[0])
            return float(v)

        if isinstance(value, (list, tuple)):
            parts = [_f(v) for v in value]
        else:
            parts = [_f(value)]
        while len(parts) < 3:
            parts.append(0.0)
        deg = parts[0] + parts[1] / 60.0 + parts[2] / 3600.0
    except Exception:
        return None
    if ref in ("S", "W"):
        deg = -deg
    return deg if -180.0 <= deg <= 180.0 else None


def _read_gps_direct(path: str) -> Optional[Tuple[float, float]]:
    """直接读盘（不经缓存）。PIL 打不开（RAW 等）→ None。任何异常吞掉。"""
    try:
        from PIL import Image
        with Image.open(path) as im:
            gps = im.getexif().get_ifd(0x8825)
        if not gps:
            return None

        def g(tag):
            v = gps.get(tag)
            if isinstance(v, (list, tuple)) and v:
                return v[0]
            return v

        lat = _dms_to_deg(gps.get(2), str(g(1) or "N"))
        lon = _dms_to_deg(gps.get(4), str(g(3) or "E"))
        if lat is None or lon is None or (lat == 0.0 and lon == 0.0):
            return None
        return (round(lat, 5), round(lon, 5))
    except Exception:
        return None


def cached(path: str, mtime: Optional[float] = None):
    """只查缓存：命中返回 (lat, lon) 或 ""（确认无定位）；未命中返回 None。"""
    abspath = os.path.abspath(path)
    mt = _mtime_of(path) if mtime is None else mtime
    hit = _memo.get((abspath, mt), None)
    if hit is not None:
        return hit
    entry = _load().get(abspath)
    if entry and abs(float(entry.get("mtime", 0)) - float(mt)) <= 1.0:
        lat, lon = entry.get("lat"), entry.get("lon")
        v = "" if lat is None or lon is None else (float(lat), float(lon))
        _memo[(abspath, mt)] = v
        return v
    return None


def get(path: str, mtime: Optional[float] = None):
    """取定位：缓存优先，未命中读盘并记住。无定位返回 ""。"""
    mt = _mtime_of(path) if mtime is None else mtime
    hit = cached(path, mt)
    if hit is not None:
        return hit
    v = _read_gps_direct(path) or ""
    with _lock:
        _memo[(os.path.abspath(path), mt)] = v
        if v:
            _load()[os.path.abspath(path)] = {"mtime": float(mt), "lat": v[0], "lon": v[1]}
        else:
            _load()[os.path.abspath(path)] = {"mtime": float(mt), "lat": None, "lon": None}
    return v


def cached_many(paths: Iterable[str]) -> Dict[str, object]:
    """批量取缓存命中项（不读盘）。"""
    out: Dict[str, object] = {}
    for p in paths:
        v = cached(p)
        if v is not None:
            out[p] = v
    return out


def warm(paths: List[str], progress_cb: Optional[Callable[[int, int], None]] = None,
         should_stop: Optional[Callable[[], bool]] = None) -> Dict[str, object]:
    """补齐缺失的定位并落盘。供工作线程调用。"""
    total = len(paths)
    out: Dict[str, object] = {}
    dirty = False
    for i, p in enumerate(paths):
        if should_stop and should_stop():
            break
        mt = _mtime_of(p)
        v = cached(p, mt)
        if v is None:
            v = get(p, mt)
            dirty = True
        out[p] = v
        if progress_cb:
            progress_cb(i + 1, total)
    if dirty:
        _save()
    return out


def has_gps_value(v) -> bool:
    return bool(v) and isinstance(v, tuple)


def coord_text(lat: float, lon: float) -> str:
    return f"{abs(lat):.4f}°{'N' if lat >= 0 else 'S'} {abs(lon):.4f}°{'E' if lon >= 0 else 'W'}"


def map_url(lat: float, lon: float) -> str:
    """高德地图逆定位页（浏览器直接打开）。"""
    return f"https://ditu.amap.com/regeo?lng={lon:.5f}&lat={lat:.5f}&src=aiphoto"


def category_of(data: Optional[dict]) -> str:
    """从评分缓存 data 里取类别；没有返回空串（未评分）。"""
    if not data:
        return ""
    return str(data.get("category", "") or "")


def reset_cache_for_tests() -> None:
    global _store
    with _lock:
        _memo.clear()
        _store = None
