"""轻量地理编码：经纬度 ↔ 地名（OpenStreetMap Nominatim，免 API Key，best-effort）。

- forward(query)        -> [(lat, lon, display_name), ...]   地名/地址 → 坐标
- reverse(lat, lon)     -> str | None                         坐标 → 地名

约束与哲学：
- 纯标准库 urllib 实现，无第三方依赖，可随 app 直接冻结打包。
- **best-effort**：网络不可用 / 超时 / 解析失败一律返回空结果（None/[]），绝不抛异常——
  地图选点与「坐标回填地名」都依赖它，但都允许失败降级（用户可手动填地名）。
- Nominatim 使用政策要求携带 UA 并限频；仅个人单机使用足够。失败静默降级。
"""
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import List, Optional, Tuple

_ENDPOINT = "https://nominatim.openstreetmap.org"
_UA = "AI显影/1.22 (photo-manager; local-use)"
_TIMEOUT = 8


def _get_json(url: str) -> Optional[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", "replace")
        return json.loads(raw)
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError, OSError):
        return None


def forward(query: str, limit: int = 5) -> List[Tuple[float, float, str]]:
    """地名/地址正向地理编码。返回 [(lat, lon, display_name), ...]（最多 limit 条）。"""
    q = (query or "").strip()
    if not q:
        return []
    params = urllib.parse.urlencode({"q": q, "format": "json", "limit": limit,
                                     "addressdetails": 0})
    data = _get_json(f"{_ENDPOINT}/search?{params}")
    if not data or not isinstance(data, list):
        return []
    out: List[Tuple[float, float, str]] = []
    for item in data:
        try:
            lat = float(item["lat"])
            lon = float(item["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        name = str(item.get("display_name") or "")
        out.append((lat, lon, name))
        if len(out) >= limit:
            break
    return out


def reverse(lat: float, lon: float) -> Optional[str]:
    """坐标反向地理编码 → 人类可读地名；失败返回 None。"""
    try:
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return None
    except (TypeError, ValueError):
        return None
    params = urllib.parse.urlencode({"lat": f"{lat:.6f}", "lon": f"{lon:.6f}",
                                     "format": "json", "zoom": 16, "addressdetails": 0})
    data = _get_json(f"{_ENDPOINT}/reverse?{params}")
    if not isinstance(data, dict):
        return None
    name = data.get("display_name")
    return str(name) if name else None


def map_url(lat: float, lon: float) -> str:
    """在浏览器打开该坐标的 OpenStreetMap 页面（兜底查看用）。"""
    return f"https://www.openstreetmap.org/?mlat={lat:.6f}&mlon={lon:.6f}#map=16/{lat:.6f}/{lon:.6f}"
