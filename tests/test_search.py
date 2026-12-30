"""智能检索条件引擎的单元测试（纯逻辑，无 Qt / 无 I/O）。"""
from src.core.search import (
    apply_filters, cond_from_query, describe, is_empty, match, normalize_cond,
)

# 已知分布的样本：日期/评分/星级/收藏/类别/标签各不相同，便于断言命中数
FACTS = {
    "/a.jpg": {"score": 85.0, "stars": 5, "fav": True, "category": "风景",
               "tags": ["海边", "黄昏"], "shot": "2025-08-01 18:30:00",
               "name": "a.jpg", "text": "洱海的日落"},
    "/b.jpg": {"score": 60.0, "stars": 0, "fav": False, "category": "人像",
               "tags": ["人像"], "shot": "2026-01-15 10:00:00",
               "name": "b.jpg", "text": ""},
    "/c.jpg": {"score": None, "stars": 3, "fav": False, "category": "风景",
               "tags": ["山", "雾"], "shot": "2026-09-10 06:20:00",
               "name": "c.jpg", "text": "morning mist"},
    "/d.jpg": {"score": 92.0, "stars": 0, "fav": True, "category": "",
               "tags": [], "shot": "", "name": "d.jpg", "text": ""},
}
PATHS = list(FACTS)


def test_empty_condition_returns_all():
    assert is_empty(None)
    assert apply_filters(PATHS, FACTS, None) == PATHS
    assert apply_filters(PATHS, FACTS, {}) == PATHS


def test_normalize_fills_defaults():
    c = normalize_cond({"min_score": 80})
    assert c["min_score"] == 80 and c["min_stars"] == 0
    assert c["tags_any"] == [] and c["category"] == ""


def test_date_range_excludes_empty_shot():
    # 2026 全年：b、c 命中；a 是 2025；d 无拍摄时间（必须被排除）
    hits = apply_filters(PATHS, FACTS,
                         {"date_from": "2026-01-01", "date_to": "2026-12-31"})
    assert hits == ["/b.jpg", "/c.jpg"]


def test_date_from_only():
    hits = apply_filters(PATHS, FACTS, {"date_from": "2026-09-01"})
    assert hits == ["/c.jpg"]


def test_min_score_zero_means_no_limit():
    assert apply_filters(PATHS, FACTS, {"min_score": 0}) == PATHS
    assert apply_filters(PATHS, FACTS, {"min_score": 80}) == ["/a.jpg", "/d.jpg"]


def test_min_score_excludes_unscored():
    hits = apply_filters(PATHS, FACTS, {"min_score": 1})
    assert "/c.jpg" not in hits          # 未评分不满足「有分数」


def test_min_stars():
    assert apply_filters(PATHS, FACTS, {"min_stars": 3}) == ["/a.jpg", "/c.jpg"]


def test_fav_only():
    assert apply_filters(PATHS, FACTS, {"fav_only": True}) == ["/a.jpg", "/d.jpg"]


def test_category():
    assert apply_filters(PATHS, FACTS, {"category": "风景"}) == ["/a.jpg", "/c.jpg"]


def test_tags_any_hits_either():
    hits = apply_filters(PATHS, FACTS, {"tags_any": ["海边", "海"]})
    assert hits == ["/a.jpg"]


def test_keywords_match_name_text_and_tags():
    assert apply_filters(PATHS, FACTS, {"keywords": ["洱海"]}) == ["/a.jpg"]
    assert apply_filters(PATHS, FACTS, {"keywords": ["mist"]}) == ["/c.jpg"]
    assert apply_filters(PATHS, FACTS, {"keywords": ["雾"]}) == ["/c.jpg"]  # 命中标签


def test_and_semantics_across_dimensions():
    hits = apply_filters(PATHS, FACTS,
                         {"category": "风景", "min_score": 80})
    assert hits == ["/a.jpg"]            # c 是风景但未评分


def test_no_match_returns_empty():
    assert apply_filters(PATHS, FACTS, {"keywords": ["不存在的词"]}) == []


def test_match_tolerates_unknown_path():
    assert match("/nope.jpg", FACTS, {"fav_only": True}) is False


def test_cond_from_query_maps_finder_output():
    c = cond_from_query({"min_score": 70, "category": "人像",
                         "tags_any": ["雪"], "keywords": ["山"]})
    assert c["min_score"] == 70 and c["category"] == "人像"
    assert c["tags_any"] == ["雪"] and c["keywords"] == ["山"]
    assert c["min_stars"] == 0            # 未提供的维度取默认值


def test_describe_is_human_readable():
    assert describe(None) == "未设置条件"
    s = describe({"min_score": 80, "fav_only": True, "min_stars": 3})
    assert "≥80分" in s and "收藏" in s and "≥3★" in s
