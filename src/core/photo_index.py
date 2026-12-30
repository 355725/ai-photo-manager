"""照片属性倒排索引（仿 Lightroom 的 AgSearchablePhotoProperty）。

`search.match` 逐张比对事实，照片上万后每次调条件都是 O(n)。
本模块把「等值可枚举」的属性（类别 / 标签 / 拍摄日期）预先建成
{属性: {值: 照片集合}}，筛选时先取候选集交集，只对候选做精确判定。

用法：
    idx = build_index(facts)              # facts 不变时复用
    apply_filters(paths, facts, cond, index=idx)

索引不覆盖的条件（评分下限、星级、关键词子串）仍走逐张判定，但只在
候选集上进行——条件叠加越多，省得越多。
"""
from typing import Dict, Iterable, List, Optional, Set

from src.core.search import is_empty, match, normalize_cond

# 可索引属性：均为「等值 + 可枚举」，范围类（分数/星级）不适合倒排
INDEXED_PROPS = ("category", "tag", "day")


def build_index(facts: Dict) -> Dict[str, Dict[str, Set[str]]]:
    """构建倒排索引：{prop: {value: {path, ...}}}。"""
    idx: Dict[str, Dict[str, Set[str]]] = {p: {} for p in INDEXED_PROPS}
    for path, f in (facts or {}).items():
        if not isinstance(f, dict):
            continue
        cat = str(f.get("category") or "")
        if cat:
            idx["category"].setdefault(cat, set()).add(path)
        for t in (f.get("tags") or []):
            tag = str(t).strip()
            if tag:
                idx["tag"].setdefault(tag, set()).add(path)
        day = str(f.get("shot") or "")[:10]
        if day:
            idx["day"].setdefault(day, set()).add(path)
    return idx


def _lookup(idx: Dict, prop: str, value: str) -> Optional[Set[str]]:
    return idx.get(prop, {}).get(value)


def candidates(index: Dict, cond: Optional[Dict]) -> Optional[Set[str]]:
    """按可索引条件取候选集交集；没有可索引条件时返回 None（表示未缩小）。"""
    c = normalize_cond(cond)
    sets: List[Set[str]] = []

    cat = str(c["category"] or "")
    if cat:
        s = _lookup(index, "category", cat)
        if not s:
            return set()
        sets.append(s)

    tags = [str(t) for t in (c["tags_any"] or []) if str(t).strip()]
    if tags:
        # 多标签是 OR 语义（与 match 一致）：先并集再参与交集
        union: Set[str] = set()
        for t in tags:
            union |= _lookup(index, "tag", t) or set()
        if not union:
            return set()
        sets.append(union)

    date_from, date_to = str(c["date_from"] or "")[:10], str(c["date_to"] or "")[:10]
    if date_from or date_to:
        days = [d for d in index.get("day", {})
                if (not date_from or d >= date_from)
                and (not date_to or d <= date_to)]
        union = set()
        for d in days:
            union |= index["day"][d]
        if not union:
            return set()
        sets.append(union)

    if not sets:
        return None
    out = sets[0]
    for s in sets[1:]:
        out = out & s
    return out


def apply_filters(paths: Iterable[str], facts: Dict, cond: Optional[Dict],
                  index: Optional[Dict] = None) -> List[str]:
    """先用索引缩小候选，再逐张精确判定；保持输入顺序。

    index 为 None 时临时构建（单次调用仍正确，但享受不到复用收益）。
    """
    paths = list(paths)
    if is_empty(cond):
        return paths
    idx = index if index is not None else build_index(facts)
    cand = candidates(idx, cond)
    pool = [p for p in paths if p in cand] if cand is not None else paths
    return [p for p in pool if match(p, facts, cond)]
