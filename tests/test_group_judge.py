"""相似组 AI 裁决核心测试。"""
import pytest

from src.core.ai.group_judge import (
    compare_prompt, parse_judge_response, VISION_PROMPT,
)


def test_vision_prompt_mentions_no_scoring():
    assert "不要评价好坏" in VISION_PROMPT and "40 字" in VISION_PROMPT


def test_compare_prompt_contains_descriptions():
    p = compare_prompt([(0, "a.jpg", "雾中山"), (2, "c.jpg", "逆光人像")])
    assert "索引 0" in p and "a.jpg" in p and "雾中山" in p and "逆光人像" in p


def test_parse_judge_ok():
    w, r = parse_judge_response('{"winner": 2, "reason": "瞬间更完整"}', {0, 1, 2})
    assert w == 2 and "瞬间" in r


def test_parse_judge_tolerates_wrapping():
    w, _ = parse_judge_response('结果：\n```json\n{"winner": 0, "reason": "ok"}\n```', {0, 1})
    assert w == 0


def test_parse_judge_invalid_winner_raises():
    with pytest.raises(ValueError):
        parse_judge_response('{"winner": 9, "reason": "x"}', {0, 1})
    with pytest.raises(ValueError):
        parse_judge_response('{"winner": true, "reason": "x"}', {0, 1})
    with pytest.raises(ValueError):
        parse_judge_response("没有 json", {0, 1})
