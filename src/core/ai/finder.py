"""AI 找图助手：一句话找照片。

两级策略：
1. **AI 解析**（文本模型，1 次调用）：把「去年黄昏拍的海边」翻成结构化查询
   —— 标签、类别、年份、最低分、关键词；
2. **本地兜底**（零调用）：AI 不可用/失败时，直接拿查询词去匹配
   标签/图说/文件名/AI 点评，命中即返回。

结构化查询只在本地过滤，**不联网逐张比对**，所以毫秒级、零追加成本。
"""
import json
import re
from typing import Dict, Iterable, List, Optional

from src.utils.logger import get_logger

logger = get_logger()


def search_prompt(query: str, available_tags: List[str], categories: List[str],
                  years: List[str], places: Optional[List[str]] = None) -> str:
    return (
        "你是照片检索助手。把用户的一句话转成结构化查询条件。\n\n"
        f"用户的话：{query}\n"
        f"可用的照片标签：{'、'.join(available_tags) or '（暂无）'}\n"
        f"可用的 AI 类别：{'、'.join(categories) or '（暂无）'}\n"
        f"照片库中出现过的年份：{'、'.join(years) or '（未知）'}\n"
        f"照片库中出现过的拍摄地点：{'、'.join(places or []) or '（暂无）'}\n\n"
        "只输出一个 JSON 对象：\n"
        '{"tags_any": ["任一命中即可的标签"], "tags_all": ["须同时具备的标签"], '
        '"category": "AI 类别，没有就空串", "year": "如 2025，没有就空串", '
        '"place": "拍摄地点关键词（如 洱海、外滩），没有就空串", '
        '"min_score": 数字或 null, "keywords": ["用于匹配文件名/图说/点评/标题/描述/地点的词"], '
        '"reason": "一句话说明检索思路"}\n'
        "规则：标签尽量从「可用标签」里选（同义词按语义对应，如「雪景」→「雪」）；"
        "数组可为空；不要编造库里没有的年份或地点。除 JSON 外不要输出任何文字。"
    )


def parse_search_response(text: str) -> Dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("AI 没有返回 JSON 查询")
    data = json.loads(m.group(0))
    if not isinstance(data, dict):
        raise ValueError("AI 返回的 JSON 不是对象")

    def _strs(key, limit=12):
        v = data.get(key)
        if not isinstance(v, list):
            return []
        out = []
        for x in v:
            s = str(x).strip()
            if s and s not in out:
                out.append(s)
        return out[:limit]

    ms = data.get("min_score")
    try:
        ms = float(ms) if ms is not None and str(ms).strip() != "" else None
    except (TypeError, ValueError):
        ms = None
    return {
        "tags_any": _strs("tags_any"),
        "tags_all": _strs("tags_all"),
        "category": str(data.get("category", "") or "").strip(),
        "year": str(data.get("year", "") or "").strip(),
        "place": str(data.get("place", "") or "").strip(),
        "min_score": ms,
        "keywords": _strs("keywords"),
        "reason": str(data.get("reason", "") or "").strip()[:60],
    }


def local_query(query: str) -> Dict:
    """零成本兜底：把查询词切碎当关键词，其余条件留空。"""
    words = [w for w in re.split(r"[\s,，、。的]+", query or "") if len(w) >= 1]
    return {"tags_any": [], "tags_all": [], "category": "", "year": "",
            "min_score": None, "keywords": words, "reason": "本地关键词匹配"}


def _haystack(item: Dict) -> str:
    bits = [item.get("name", ""), item.get("caption", ""), item.get("scene", ""),
            item.get("mood", ""), item.get("review", ""), item.get("category", ""),
            item.get("title", ""), item.get("description", ""), item.get("place", "")]
    bits += list(item.get("tags") or [])
    return " ".join(str(b) for b in bits)


def apply_query(q: Dict, items: Iterable[Dict]) -> List[Dict]:
    """按结构化查询过滤照片池。items 每项需含 path/tags/category/score/year/name 等。"""
    hits = []
    place_q = (q.get("place") or "").strip()
    for it in items:
        tags = set(it.get("tags") or [])
        if q.get("tags_any") and not (tags & set(q["tags_any"])):
            continue
        if q.get("tags_all") and not set(q["tags_all"]).issubset(tags):
            continue
        if q.get("category") and it.get("category") != q["category"]:
            continue
        if q.get("year") and str(it.get("year") or "") != str(q["year"]):
            continue
        if place_q and place_q not in (it.get("place", "") or ""):
            continue
        ms = q.get("min_score")
        if ms is not None and float(it.get("score") or 0.0) < float(ms):
            continue
        kws = q.get("keywords") or []
        if kws:
            hay = _haystack(it)
            if not any(k in hay for k in kws):
                continue
        hits.append(it)
    return hits


def search(query: str, items: List[Dict], text_model=None,
           available_tags: Optional[List[str]] = None,
           categories: Optional[List[str]] = None,
           years: Optional[List[str]] = None,
           places: Optional[List[str]] = None) -> Dict:
    """返回 {"hits": [...], "query": {...}, "reason": str, "used_ai": bool}。

    text_model 为 None 或调用失败 → 自动退化为本地关键词匹配。
    """
    q, used_ai = None, False
    if text_model is not None:
        try:
            prompt = search_prompt(query, list(available_tags or []),
                                   list(categories or []), list(years or []),
                                   list(places or []))
            q = parse_search_response(text_model.chat(prompt, max_tokens=600, temperature=0.0))
            used_ai = True
        except Exception as exc:
            logger.warning("AI 解析检索条件失败，改用本地匹配：%s", exc)
    if q is None:
        q = local_query(query)
    hits = apply_query(q, items)
    if not hits and used_ai:
        # AI 条件过严导致空结果 → 用本地关键词兜一次，避免「明明有却搜不到」
        fallback = local_query(query)
        alt = apply_query(fallback, items)
        if alt:
            return {"hits": alt, "query": fallback, "used_ai": False,
                    "reason": "AI 条件无命中，已改用本地关键词匹配"}
    return {"hits": hits, "query": q, "used_ai": used_ai,
            "reason": q.get("reason", "")}
