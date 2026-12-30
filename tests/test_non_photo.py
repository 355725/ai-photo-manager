"""「非照片」过滤 测试（防截图/信息图靠高分挤掉真实照片）。

背景（实测）：用户的真实跑分里，**网页截图拿到 78.5、报告图片拿到 88.2**，而真实单反
照片只有 40.6 / 59.7 —— 排序是反的。根因是提示词把任何图片都当"照片"评。
修法：让模型先判断是否摄影作品；非照片 → category=「非照片」且 8 维全 0，
并在分层时**硬性排除出「精选」**（不依赖"分数为 0"的侥幸）。
"""
import pytest

from src.core.ai.prompt_templates import scoring_prompt
from src.core.ai.response_parser import (
    CATEGORY_VALUES, NON_PHOTO_CATEGORY, SCORE_KEYS, parse_analysis,
)
from src.core.record import PhotoRecord
from src.core.scoring.scorer import compute_total, grade


# --------------------------------------------------------------------------- #
# 解析器
# --------------------------------------------------------------------------- #
def test_non_photo_category_is_accepted():
    """「非照片」必须在白名单里，否则会被降级成「其他」，过滤就失效了。"""
    assert NON_PHOTO_CATEGORY in CATEGORY_VALUES
    out = parse_analysis('{"category": "非照片", "scores": {}, "review": "这是网页截图"}')
    assert out["category"] == "非照片"
    assert out["review"] == "这是网页截图"


def test_non_photo_gets_zero_scores_and_no_portrait():
    out = parse_analysis('{"category": "非照片"}')
    assert all(out["scores"][k] == 0 for k in SCORE_KEYS)
    assert out["portrait"] is None


def test_unknown_category_still_falls_back_to_other():
    """别把容错改坏：真正未知的类别仍需回退到「其他」。"""
    out = parse_analysis('{"category": "不存在的类别"}')
    assert out["category"] == "其他"


# --------------------------------------------------------------------------- #
# 提示词
# --------------------------------------------------------------------------- #
def test_prompt_instructs_non_photo_detection():
    p = scoring_prompt()
    assert "非照片" in p
    assert "先判断这张图是不是摄影作品" in p
    assert "全部填 0" in p
    # 枚举里也要带上，模型才会输出该值
    assert "人像|风景|建筑|星空|美食|旅行|其他|非照片" in p


# --------------------------------------------------------------------------- #
# 评分与分层
# --------------------------------------------------------------------------- #
def test_all_zero_scores_grade_d():
    assert compute_total({k: 0 for k in SCORE_KEYS}) == 0.0
    assert grade(0.0) == "D"


def _rec(path, score, category):
    return PhotoRecord(path=path, total_score=score, ai={"category": category})


def test_non_photo_never_enters_pick_tier_even_with_top_score():
    """核心回归：非照片即使拿到最高分，也不能进「精选」。"""
    from src.app.controllers.analysis_controller import _split_tiers

    shot = _rec("/p/screenshot.png", 95.0, NON_PHOTO_CATEGORY)   # 截图被误打高分
    a = _rec("/p/a.jpg", 80.0, "风景")
    b = _rec("/p/b.jpg", 70.0, "人像")
    tier1, tier2, tier3 = _split_tiers([shot, a, b], top_n=2)

    assert shot not in tier1, "非照片不该进精选"
    assert tier1 == [a, b] or tier1 == [a], tier1
    assert a in tier1


def test_non_photo_also_excluded_from_tier2():
    from src.app.controllers.analysis_controller import _split_tiers

    shot = _rec("/p/s.png", 90.0, NON_PHOTO_CATEGORY)     # 即使 >= 80 也不进 tier2
    good = _rec("/p/g.jpg", 85.0, "风景")
    tier1, tier2, tier3 = _split_tiers([shot, good], top_n=1)

    assert tier1 == [good]
    assert shot not in tier2
    assert shot in tier3


def test_split_tiers_is_a_partition():
    """每个记录必须恰好落在一档里（用 id 划分，不受 dataclass 相等性干扰）。"""
    from src.app.controllers.analysis_controller import _split_tiers

    recs = [
        _rec("/p/1.jpg", 95.0, "风景"),
        _rec("/p/2.jpg", 85.0, "人像"),
        _rec("/p/3.jpg", 50.0, "其他"),
        _rec("/p/s.png", 99.0, NON_PHOTO_CATEGORY),
    ]
    tier1, tier2, tier3 = _split_tiers(recs, top_n=1)
    ids = [id(r) for r in tier1 + tier2 + tier3]
    assert sorted(ids) == sorted(id(r) for r in recs)
    assert len(ids) == len(set(ids))


def test_two_identical_field_records_are_not_confused():
    """两条字段完全相同的记录必须被当成两张图（防 `in`/`==` 按字段比较的坑）。"""
    from src.app.controllers.analysis_controller import _split_tiers

    r1 = _rec("/p/same.jpg", 90.0, "风景")
    r2 = _rec("/p/same.jpg", 90.0, "风景")
    tier1, tier2, tier3 = _split_tiers([r1, r2], top_n=1)
    assert len(tier1) == 1 and len(tier1 + tier2 + tier3) == 2


def test_split_tiers_handles_empty():
    from src.app.controllers.analysis_controller import _split_tiers
    assert _split_tiers([], 5) == ([], [], [])


@pytest.mark.parametrize("top_n", [0, -3])
def test_split_tiers_zero_top_n_puts_all_in_rest(top_n):
    from src.app.controllers.analysis_controller import _split_tiers
    tier1, tier2, tier3 = _split_tiers([_rec("/p/a.jpg", 90.0, "风景")], top_n=top_n)
    assert tier1 == []
    assert len(tier2 + tier3) == 1
