"""Anthropic 适配器与 OpenAI 兼容适配器的超时/重试对齐测试。

背景：OpenAI 分支已设 timeout=60 + max_retries=0，防止单张视觉请求卡死
（SDK 默认 600s + 重试 2 次会占住评分线程、进度假死）。Anthropic 分支曾缺少
同款防御。这里锁定对齐，防止回归。
"""
import pytest

from src.core.ai import anthropic_model as am


@pytest.fixture
def capture(monkeypatch):
    captured = {}

    def _factory(**kw):
        captured.update(kw)

    monkeypatch.setattr(am, "Anthropic", _factory)
    return captured


def test_anthropic_client_sets_timeout_no_retries(capture):
    am.AnthropicModel(api_key="k", model="claude-x")
    assert capture.get("timeout") == 60
    assert capture.get("max_retries") == 0


def test_anthropic_client_keeps_api_and_base_url(capture):
    am.AnthropicModel(api_key="sk-test", model="claude-x",
                      base_url="https://example.com")
    assert capture.get("api_key") == "sk-test"
    assert capture.get("base_url") == "https://example.com"
    assert capture.get("timeout") == 60
    assert capture.get("max_retries") == 0
