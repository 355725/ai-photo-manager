"""模型预设（OpenAI 兼容接口设计，便于扩展）。

每个预设带 kind 字段：
- "vision"：视觉模型（看图评分），用于 AI 选片主流程；
- "text"：纯文本模型（文案生成），用于社媒导出时的标题/正文/话题。

新增模型：在此列表追加一项 + 在 src/core/ai 下提供对应适配器即可，无需改动主流程。

注：智谱（GLM）模型通过 OpenAI 兼容端点接入，base_url 固定为
https://open.bigmodel.cn/api/paas/v4 。视觉默认使用 glm-4v-flash（免费视觉模型）。
2026-09 实测：glm-5.3 是纯文本模型，不支持 image_url；若在视觉预设中误填
该模型，接口会返回「messages.content.type 仅支持 text」，此前程序又把异常图片
静默记为 0 分，最终表现为「全部 0 分」。
"""
MODEL_PRESETS = [
    {
        "id": "glm-vision",
        "kind": "vision",
        "name": "GLM 视觉 (智谱)",
        "provider": "openai",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "default_model": "glm-4v-flash",
        "needs_api_key": True,
    },
    {
        "id": "gpt-vision",
        "kind": "vision",
        "name": "GPT Vision (OpenAI)",
        "provider": "openai",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o",
        "needs_api_key": True,
    },
    {
        "id": "gemini-vision",
        "kind": "vision",
        "name": "Gemini Vision",
        "provider": "openai",  # Gemini 提供 OpenAI 兼容端点
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "default_model": "gemini-2.0-flash",
        "needs_api_key": True,
    },
    {
        "id": "claude-vision",
        "kind": "vision",
        "name": "Claude Vision (Anthropic)",
        "provider": "anthropic",
        "base_url": "https://api.anthropic.com",
        "default_model": "claude-3-5-sonnet-latest",
        "needs_api_key": True,
    },
    {
        "id": "custom",
        "kind": "vision",
        "name": "自定义兼容模型",
        "provider": "openai",
        "base_url": "",
        "default_model": "",
        "needs_api_key": True,
    },
    # ---- 文本模型（社媒文案生成，纯文本，不看图）----
    {
        "id": "glm-text",
        "kind": "text",
        "name": "GLM 文本 (智谱)",
        "provider": "openai",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "default_model": "glm-4-flash",
        "needs_api_key": True,
    },
    {
        "id": "deepseek-text",
        "kind": "text",
        "name": "DeepSeek 文本 (深度求索)",
        "provider": "openai",
        "base_url": "https://api.deepseek.com",
        "default_model": "deepseek-chat",
        "needs_api_key": True,
    },
]


def get_preset(model_id: str):
    for p in MODEL_PRESETS:
        if p["id"] == model_id:
            return p
    return MODEL_PRESETS[0]


def list_presets(kind: str = None):
    """返回模型预设列表；kind 为 None 时返回全部，否则按 kind 过滤。"""
    if kind is None:
        return list(MODEL_PRESETS)
    return [p for p in MODEL_PRESETS if p.get("kind") == kind]
