"""属性倒排索引单测：结果必须与逐张匹配一致，且能缩窄候选。"""
from src.core.photo_index import apply_filters, build_index, candidates
from src.core.search import apply_filters as brute_force


FACTS = {
    "a.jpg": {"category": "风景", "tags": ["山", "云海"], "shot": "2026-05-01 08:00:00",
              "score": 90, "stars": 5, "name": "a.jpg", "text": ""},
    "b.jpg": {"category": "风景", "tags": ["海"], "shot": "2026-06-02 09:00:00",
              "score": 70, "stars": 3, "name": "b.jpg", "text": ""},
    "c.jpg": {"category": "人像", "tags": ["山"], "shot": "2026-07-03 10:00:00",
              "score": 50, "stars": 0, "name": "c.jpg", "text": ""},
    "d.jpg": {"category": "人像", "tags": ["城市"], "shot": "2026-07-03 11:00:00",
              "score": 85, "stars": 4, "name": "d.jpg", "text": ""},
}
PATHS = list(FACTS)


def test_agrees_with_brute_force():
    conds = [
        {"category": "风景"},
        {"tags_any": ["山"]},
        {"category": "人像", "tags_any": ["山", "城市"]},
        {"date_from": "2026-06-01", "date_to": "2026-07-31"},
        {"category": "风景", "min_score": 80},
        {"tags_any": ["山"], "min_stars": 4},
        {"category": "不存在"},
        {},
    ]
    idx = build_index(FACTS)
    for c in conds:
        assert apply_filters(PATHS, FACTS, c, index=idx) == brute_force(PATHS, FACTS, c)


def test_candidates_narrows_pool():
    idx = build_index(FACTS)
    cand = candidates(idx, {"category": "人像"})
    assert cand == {"c.jpg", "d.jpg"}


def test_no_indexable_cond_returns_none():
    idx = build_index(FACTS)
    assert candidates(idx, {"min_score": 80}) is None
    assert candidates(idx, {}) is None


def test_missing_category_short_circuits():
    idx = build_index(FACTS)
    assert candidates(idx, {"category": "星空"}) == set()
    assert apply_filters(PATHS, FACTS, {"category": "星空"}, index=idx) == []


def test_without_index_still_correct():
    assert apply_filters(PATHS, FACTS, {"category": "风景"}) == ["a.jpg", "b.jpg"]


def test_order_preserved():
    idx = build_index(FACTS)
    assert apply_filters(PATHS, FACTS, {"category": "人像"}, index=idx) == ["c.jpg", "d.jpg"]
