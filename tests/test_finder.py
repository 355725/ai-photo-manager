"""AI 找图（finder）核心逻辑测试：解析、过滤、兜底。"""
import pytest

from src.core.ai.finder import (
    apply_query, local_query, parse_search_response, search, search_prompt,
)


def _item(path, tags=(), category="", score=80.0, year="2026", **kw):
    d = {"path": path, "name": path.split("/")[-1], "tags": list(tags),
         "category": category, "score": score, "year": year,
         "caption": kw.get("caption", ""), "scene": kw.get("scene", ""),
         "mood": kw.get("mood", ""), "review": kw.get("review", "")}
    d.update({k: v for k, v in kw.items() if k in ("name",)})
    return d


POOL = [
    _item("/p/海1.jpg", tags=["海边", "日落", "人"], category="风景", score=88, year="2025",
          caption="夕阳下的海岸线"),
    _item("/p/山2.jpg", tags=["山", "雾"], category="风景", score=76, year="2026"),
    _item("/p/夜3.jpg", tags=["城市", "夜景"], category="建筑", score=91, year="2026"),
]


def test_parse_search_response_basic():
    raw = '{"tags_any": ["海边"], "tags_all": [], "category": "风景", "year": "2025", ' \
          '"min_score": 80, "keywords": ["夕阳"], "reason": "按标签找海"}'
    q = parse_search_response(raw)
    assert q["tags_any"] == ["海边"] and q["min_score"] == 80.0 and q["year"] == "2025"


def test_parse_search_response_garbage_min_score_is_none():
    q = parse_search_response('{"min_score": "很高", "keywords": ["x"]}')
    assert q["min_score"] is None


def test_local_query_splits_words():
    q = local_query("去年 黄昏，海边")
    assert "黄昏" in q["keywords"] and "海边" in q["keywords"]


def test_apply_query_tags_any_and_score():
    q = {"tags_any": ["海边"], "tags_all": [], "category": "", "year": "",
         "min_score": 80, "keywords": []}
    hits = apply_query(q, POOL)
    assert [h["path"] for h in hits] == ["/p/海1.jpg"]


def test_apply_query_keywords_fallback_hits_caption():
    q = {"tags_any": [], "tags_all": [], "category": "", "year": "",
         "min_score": None, "keywords": ["海岸线"]}
    assert [h["path"] for h in apply_query(q, POOL)] == ["/p/海1.jpg"]


def test_apply_query_tags_all_requires_subset():
    q = {"tags_any": [], "tags_all": ["海边", "日落"], "category": "", "year": "",
         "min_score": None, "keywords": []}
    assert [h["path"] for h in apply_query(q, POOL)] == ["/p/海1.jpg"]
    q["tags_all"] = ["海边", "雪"]
    assert apply_query(q, POOL) == []


def test_search_without_model_uses_local():
    out = search("雾", POOL, text_model=None)
    assert out["used_ai"] is False
    assert [h["path"] for h in out["hits"]] == ["/p/山2.jpg"]


def test_search_ai_empty_falls_back_to_local():
    class _M:
        def chat(self, prompt, **kw):
            return '{"tags_any": ["火星"], "tags_all": [], "category": "火星", ' \
                   '"year": "", "min_score": null, "keywords": [], "reason": "误解"}'
    out = search("雾", POOL, text_model=_M(), available_tags=["海边", "山", "雾"])
    assert out["used_ai"] is False
    assert out["hits"] and out["reason"].startswith("AI 条件无命中")


def test_search_ai_ok():
    class _M:
        def chat(self, prompt, **kw):
            return '{"tags_any": ["夜景"], "tags_all": [], "category": "", ' \
                   '"year": "", "min_score": null, "keywords": [], "reason": "标签命中"}'
    out = search("城市夜景", POOL, text_model=_M())
    assert out["used_ai"] is True
    assert [h["path"] for h in out["hits"]] == ["/p/夜3.jpg"]


def test_prompt_contains_pool_info():
    p = search_prompt("海边", ["海边", "山"], ["风景"], ["2025"])
    assert "海边" in p and "2025" in p and "结构化查询" in p
