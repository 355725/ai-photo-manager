"""视觉模型工厂：根据预设 + API Key 构造 VisionModel 实例。

新增模型只需在 models_config.MODEL_PRESETS 追加一项，并在本工厂分支中
对应 provider 即可，主流程无需改动。
"""
from typing import Any

from src.config.models_config import get_preset
from src.core.ai.anthropic_model import AnthropicModel
from src.core.ai.openai_compatible import OpenAICompatibleModel


_TEXT_ONLY_MODELS = {"glm-4.5", "glm-4.6", "glm-4.7", "glm-5", "glm-5-turbo",
                     "glm-5.1", "glm-5.2", "glm-5.3"}


def _validate_vision_model(model_id: str, model: str) -> None:
    """阻止把已知纯文本模型用于图片分析。

    该错误应在发送第一张照片前直接暴露；绝不能请求失败后把每张图静默记成 0 分。
    """
    if model_id == "glm-vision" and model.strip().lower() in _TEXT_ONLY_MODELS:
        raise ValueError(
            f"模型 {model!r} 不支持图片输入。请把模型名改为 glm-4v-flash，"
            "或清空“模型名(可覆盖)”使用预设视觉模型。"
        )


def build_model(
    model_id: str,
    api_key: str,
    base_url_override: str = "",
    model_override: str = "",
    max_tokens: int | None = None,
) -> Any:
    preset = get_preset(model_id)
    base = base_url_override or preset.get("base_url", "")
    model = model_override or preset.get("default_model", "")
    _validate_vision_model(model_id, model)
    # 部分厂商对 max_tokens 有硬上限（如智谱旧版 GLM 视觉模型上限 1024），自适应避免 400
    if max_tokens is None:
        max_tokens = 1024 if preset.get("id") == "glm-vision" else 2000
    if preset.get("provider") == "anthropic":
        return AnthropicModel(api_key=api_key, model=model, base_url=base or None)
    return OpenAICompatibleModel(base_url=base, api_key=api_key, model=model, max_tokens=max_tokens)


def build_text_model(
    model_id: str,
    api_key: str,
    base_url_override: str = "",
    model_override: str = "",
    max_tokens: int = 600,
) -> Any:
    """构造用于文案生成的纯文本模型（GLM/DeepSeek 文本端点）。

    不校验视觉能力，不注入图片字段；调用方使用 model.chat(text) 即可。
    """
    preset = get_preset(model_id)
    base = base_url_override or preset.get("base_url", "")
    model = model_override or preset.get("default_model", "")
    return OpenAICompatibleModel(base_url=base, api_key=api_key, model=model, max_tokens=max_tokens)
