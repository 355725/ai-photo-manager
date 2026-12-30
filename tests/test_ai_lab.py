"""AI 指挥官（nl_cull）与影像人格档案（dna_profile）核心逻辑测试。"""
import json

from src.core.ai.nl_cull import apply_plan, nl_cull_prompt, parse_nl_response, summarize_items
from src.core.ai.dna_profile import collect_profile, dna_prompt, parse_dna_response
from src.core.culling.session import CullItem, KEEP, PENDING, REJECT
from src.core.record import PhotoRecord


# --------------------------------------------------------------------------- #
# nl_cull
# --------------------------------------------------------------------------- #
def _item(path, score=80.0, blur=100.0, decision=PENDING, group=-1):
    rec = PhotoRecord(path=path, total_score=score, ai={"category": "风景"},
                      blur=blur, exposure={"verdict": ""})
    return CullItem(rec=rec, decision=decision, group=group)


def _session_like(items):
    """apply_plan 需要 session.set_decision / items —— 用简易桩。"""

    class _S:
        def __init__(self, items):
            self.items = items

        def set_decision(self, i, d):
            self.items[i].decision = d

    return _S(items)


def test_parse_nl_response_plain_json():
    out = parse_nl_response('{"keep": [0, 2], "reject": [1], "comment": "按清晰度"}', 3)
    assert out["keep"] == [0, 2] and out["reject"] == [1]


def test_parse_nl_response_tolerates_wrapping_text():
    raw = '好的，这是计划：\n```json\n{"keep": [1], "reject": [], "comment": "ok"}\n```'
    assert parse_nl_response(raw, 3)["keep"] == [1]


def test_parse_nl_response_drops_out_of_range_and_conflicts():
    raw = '{"keep": [0, 1, 9, true, "x"], "reject": [1, 2], "comment": ""}'
    out = parse_nl_response(raw, 3)
    # 冲突的 1 两边都去掉（保守：该照片不动）；9 越界、true/"x" 非法被丢弃
    assert out["keep"] == [0]
    assert out["reject"] == [2]


def test_parse_nl_response_no_json_raises():
    import pytest
    with pytest.raises(ValueError):
        parse_nl_response("我不知道", 3)


def test_summarize_items_fields():
    items = [_item("/p/a.jpg", score=77.5, blur=42.0)]
    s = summarize_items(items)[0]
    assert s["i"] == 0 and s["score"] == 77.5 and s["blur"] == 42.0
    assert s["category"] == "风景" and "name" in s


def test_prompt_contains_command_and_pool():
    p = nl_cull_prompt("把有雾的留下", [{"i": 0}])
    assert "把有雾的留下" in p and '"i": 0' in p


def test_apply_plan_marks_and_records_manual():
    items = [_item(f"/p/{i}.jpg") for i in range(3)]
    sess = _session_like(items)
    nk, nr = apply_plan(sess, {"keep": [0], "reject": [2]})
    assert (nk, nr) == (1, 1)
    assert items[0].decision == KEEP and items[2].decision == REJECT
    assert items[0].auto is False


# --------------------------------------------------------------------------- #
# dna_profile
# --------------------------------------------------------------------------- #
def _cache():
    def entry(total, cat, comp):
        return {"mtime": 1.0, "data": {
            "total": total, "category": cat,
            "scores": {"composition": comp, "lighting": 50, "color": 50, "sharpness": 50,
                       "subject": 50, "emotion": 50, "story": 50, "publish_value": 50},
            "review": "点评",
        }}
    return {
        "/p/1.jpg": entry(90, "人像", 95),
        "/p/2.jpg": entry(70, "风景", 60),
        "/p/3.png": entry(0, "非照片", 0),     # 截图必须被剔除
    }


def test_collect_profile_excludes_non_photo():
    prof = collect_profile(_cache())
    assert prof["n"] == 2 and prof["avg"] == 80.0
    assert "非照片" not in prof["cat_dist"]
    assert prof["best_dim"] == "composition"
    assert prof["top3"][0]["name"] == "1.jpg"


def test_collect_profile_empty_raises():
    import pytest
    with pytest.raises(ValueError):
        collect_profile({})


def test_prompt_embeds_profile():
    p = dna_prompt(collect_profile(_cache()))
    assert '"n": 2' in p and "codename" in p


def test_parse_dna_response_validates_fields():
    good = json.dumps({"codename": "雾川", "verdict": "v", "narrative": "n",
                       "traits": [], "strengths": [], "blind_spots": [], "training": []})
    assert parse_dna_response(good)["codename"] == "雾川"
    import pytest
    with pytest.raises(ValueError):
        parse_dna_response(json.dumps({"codename": "x"}))
