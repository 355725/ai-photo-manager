"""视觉模型选择的回归测试（不发起网络请求）。"""
import pytest

from src.config.models_config import get_preset
from src.core.ai.factory import build_model


def test_glm_default_is_vision_model():
    """默认模型必须能接收图片，不能回退到纯文本 GLM-5.x。"""
    assert get_preset("glm-vision")["default_model"] == "glm-4v-flash"


def test_text_only_glm_override_is_rejected_before_analysis():
    """误填纯文本 glm-5.3 时应明确报错，不能把每张图片静默记为 0 分。"""
    with pytest.raises(ValueError, match="不支持图片输入"):
        build_model("glm-vision", "fake-key", model_override="glm-5.3")


def test_glm_flash_override_is_accepted():
    """已实测可用的视觉模型应正常构造客户端（构造过程不发网络请求）。"""
    model = build_model("glm-vision", "fake-key", model_override="glm-4v-flash")
    assert model.model == "glm-4v-flash"
    assert model.max_tokens == 1024


def test_text_model_is_rejected_before_local_preprocess(monkeypatch, tmp_path):
    """无效模型必须在扫描/解码图片之前失败，不能浪费时间后再把图记成 0 分。"""
    from src.app.controllers import analysis_controller

    def should_not_run(*args, **kwargs):
        raise AssertionError("误填文本模型时不应进入图片预处理")

    monkeypatch.setattr(analysis_controller, "filter_photos", should_not_run)
    ctrl = analysis_controller.AnalysisController()
    with pytest.raises(ValueError, match="不支持图片输入"):
        ctrl.run(["placeholder.jpg"], "glm-vision", "fake-key", str(tmp_path),
                 model_override="glm-5.3")
