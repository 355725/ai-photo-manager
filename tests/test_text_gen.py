"""文案生成 单元测试：JSON 容错 + 标签净化 + 正文末尾标签剥离（无需网络）。"""
import pytest

from src.core.ai.text_gen import _extract_json, _strip_trailing_tags, build_prompt, generate_copy


class _FakeModel:
    """只实现 chat() 的假文本模型，用来注入任意模型原始输出。"""

    def __init__(self, reply):
        self.reply = reply
        self.last_prompt = None

    def chat(self, prompt, **kw):
        self.last_prompt = prompt
        return self.reply


def _json_reply(**kw):
    import json
    return json.dumps(kw, ensure_ascii=False)


# ---------------- 解析容错 ----------------

@pytest.mark.parametrize("raw", [
    '{"title":"T"}',
    '```json\n{"title":"T"}\n```',
    '废话在前 {"title":"T"} 废话在后',
])
def test_extract_json_tolerates_wrappers(raw):
    assert _extract_json(raw) == {"title": "T"}


def test_extract_json_garbage_returns_empty():
    assert _extract_json("这不是 JSON") == {}
    assert _extract_json("") == {}
    assert _extract_json("[1,2]") == {}


# ---------------- 正文末尾标签剥离 ----------------

@pytest.mark.parametrize("body,expected", [
    ("这光影，这构图。#风景摄影 #光影美学", "这光影，这构图。"),
    ("好看 #a #b #c   ", "好看"),
    ("#只有标签", ""),
    ("决定性瞬间 #1 构图", "决定性瞬间 #1 构图"),      # 中间带 # 且后接文字 → 不误伤
    ("结尾带空格 #tag ", "结尾带空格"),
    ("没有任何标签", "没有任何标签"),
])
def test_strip_trailing_tags(body, expected):
    assert _strip_trailing_tags(body) == expected


def test_generate_copy_strips_body_tags_and_keeps_structured_tags():
    """真实观察到的模型行为：标签同时出现在正文与 hashtags → 正文里的要剥掉。"""
    reply = _json_reply(title="光影大师", body="这光影，这构图，仿佛置身画中。#风景摄影 #光影美学",
                        hashtags=["风景摄影", "光影美学"])
    out = generate_copy("风景", "点评", _FakeModel(reply))
    assert out["title"] == "光影大师"
    assert out["body"] == "这光影，这构图，仿佛置身画中。"
    assert out["hashtags"] == ["风景摄影", "光影美学"]


def test_generate_copy_body_only_tags_becomes_empty():
    out = generate_copy("风景", "点评", _FakeModel(_json_reply(title="T", body="#a #b", hashtags=["a"])))
    assert out["body"] == ""


def test_generate_copy_cleans_and_caps_tags():
    out = generate_copy("风景", "点评", _FakeModel(_json_reply(
        title="T", body="B", hashtags=["  # 旅行 ", "#", "旅行", "x", 1, None] + [f"t{i}" for i in range(10)])))
    assert out["hashtags"][:2] == ["旅行", "x"]      # 去掉空白/#、去重、非空
    assert 1 not in out["hashtags"] and None not in out["hashtags"]
    assert len(out["hashtags"]) <= 8                 # 上限 8


def test_generate_copy_missing_fields_safe():
    out = generate_copy("风景", "点评", _FakeModel("{}"))
    assert out == {"title": "", "body": "", "hashtags": []}


# ---------------- prompt 约束 ----------------

def test_build_prompt_mentions_fields_and_forbids_body_tags():
    p = build_prompt("风景", "光影好")
    assert "分类：风景" in p and "光影好" in p
    assert "hashtags" in p and "title" in p and "body" in p
    assert "正文里不要写任何 # 标签" in p


def test_build_prompt_handles_empty_review():
    p = build_prompt("", "")
    assert "（无点评）" in p and "分类：其他" in p
