"""智能检索的条件引擎（纯函数，不依赖 Qt / 不读盘）。

与 `ai.finder` 的分工：
- `finder` 负责「一句话 → 结构化查询」（需要模型），条件类型少；
- 本模块负责**把条件落到照片事实上**，支持多维度叠加（时间范围 / 评分 /
  星级 / 收藏 / 类别 / 多标签 / 关键词），是「智能检索」页的判定核心。

调用方（SearchPage）负责把每张照片的「事实」查好传进来 —— 这样本模块零 I/O、
可单测，也能让 UI 层自己决定缓存策略。
"""
from datetime import datetime
from typing import Dict, Iterable, List, Optional

# 事实字段（facts[path] 的键）：
#   score: float|None       AI 评分
#   stars: int              人工星级 0-5
#   fav:   bool             收藏
#   category: str           AI 类别（人像/风景…）
#   tags:  list[str]        AI 标签
#   shot:  str              'YYYY-MM-DD HH:MM:SS' 拍摄时间（可为空）
#   name:  str              文件名（关键词兜底匹配）
#   text:  str              其余可搜文本（图说/标题/描述/地点）

EMPTY_COND: Dict = {
    "date_from": "", "date_to": "", "min_score": None, "min_stars": 0,
    "fav_only": False, "category": "", "tags_any": [], "keywords": [],
}


def normalize_cond(cond: Optional[Dict]) -> Dict:
    """补齐缺省键，保证判定逻辑拿到的是完整结构。"""
    out = dict(EMPTY_COND)
    for k, v in (cond or {}).items():
        if k in out:
            out[k] = v
    return out


def is_empty(cond: Optional[Dict]) -> bool:
    """无任何有效条件（用于「未筛选＝全量」判断与按钮禁用）。"""
    c = normalize_cond(cond)
    return (not c["date_from"] and not c["date_to"] and c["min_score"] in (None, 0)
            and not c["min_stars"] and not c["fav_only"] and not c["category"]
            and not c["tags_any"] and not c["keywords"])


def _day(s: str) -> str:
    """取日期部分（拍摄时间可能是 '2026-09-15 10:30:00' 或空）。"""
    return (s or "")[:10]


def match(path: str, facts: Dict, cond: Dict) -> bool:
    """单张判定：所有已设条件必须同时满足（AND）。"""
    c = normalize_cond(cond)
    f = facts.get(path) or {}

    if c["date_from"]:
        d = _day(f.get("shot", ""))
        if not d or d < str(c["date_from"])[:10]:
            return False
    if c["date_to"]:
        d = _day(f.get("shot", ""))
        if not d or d > str(c["date_to"])[:10]:
            return False

    ms = c["min_score"]
    if ms:
        score = f.get("score")
        if score is None or float(score) < float(ms):
            return False

    if c["min_stars"] and int(f.get("stars") or 0) < int(c["min_stars"]):
        return False

    if c["fav_only"] and not f.get("fav"):
        return False

    if c["category"] and (f.get("category") or "") != c["category"]:
        return False

    tags_any = c["tags_any"] or []
    if tags_any:
        have = set(f.get("tags") or [])
        if not (have & set(tags_any)):
            return False

    kws = c["keywords"] or []
    if kws:
        hay = " ".join([str(f.get("name", "")), str(f.get("text", ""))]
                       + [str(t) for t in (f.get("tags") or [])])
        if not any(k and k in hay for k in kws):
            return False
    return True


def apply_filters(paths: Iterable[str], facts: Dict, cond: Optional[Dict]) -> List[str]:
    """按条件过滤路径列表，保持输入顺序。"""
    if is_empty(cond):
        return list(paths)
    return [p for p in paths if match(p, facts, cond)]


def cond_from_query(query: Dict) -> Dict:
    """把 `ai.finder` 解析出的查询映射成本模块的条件（供一句话检索使用）。"""
    q = query or {}
    return normalize_cond({
        "min_score": q.get("min_score"),
        "category": q.get("category") or "",
        "tags_any": list(q.get("tags_any") or []),
        "keywords": list(q.get("keywords") or []),
    })


def describe(cond: Optional[Dict]) -> str:
    """人类可读的条件摘要（界面提示 / 智能相册名）。"""
    c = normalize_cond(cond)
    bits: List[str] = []
    if c["date_from"] or c["date_to"]:
        bits.append(f"{c['date_from'] or '起'}~{c['date_to'] or '今'}")
    if c["min_score"]:
        bits.append(f"≥{c['min_score']:.0f}分")
    if c["min_stars"]:
        bits.append(f"≥{c['min_stars']}★")
    if c["fav_only"]:
        bits.append("收藏")
    if c["category"]:
        bits.append(str(c["category"]))
    if c["tags_any"]:
        bits.append("标签:" + "/".join(c["tags_any"][:3]))
    if c["keywords"]:
        bits.append("含「" + " ".join(str(k) for k in c["keywords"][:3]) + "」")
    return "、".join(bits) or "未设置条件"


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")
