# -*- coding: utf-8 -*-
"""百炼万相 2.1 图像编辑（`wanx2.1-imageedit`）分支测试。

万相是**异步任务制**（提交 → task_id → 轮询 → 结果 URL 24h 过期），
和另外三家完全不同，必须单独锁住。全部网络打桩：不花一分钱、不消耗额度。
"""
import json
import urllib.error
import urllib.request

import pytest
from PIL import Image

from src.core.ai import image_edit as mod


@pytest.fixture
def photo(tmp_path):
    p = tmp_path / "shot.jpg"
    Image.new("RGB", (800, 600), (120, 90, 70)).save(p, quality=90)
    return str(p)

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class _Resp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def close(self):
        pass


def _task_body(status, url=None):
    out = {"task_status": status}
    if url:
        out["results"] = [{"url": url}]
    return json.dumps({"output": out}).encode("utf-8")


def _make_urlopen(poll_states, download=PNG, task_id="task-abc", sink=None):
    """按请求 URL 分流：image-synthesis→下发，tasks/→轮询，其余→下载结果图。"""
    state = {"poll": 0}

    def _open(req, timeout=None):
        url = req if isinstance(req, str) else getattr(req, "full_url", "")
        if "/tasks/" in url:
            state["poll"] += 1
            i = min(state["poll"] - 1, len(poll_states) - 1)
            return _Resp(poll_states[i])
        if "image-synthesis" in url:
            if sink is not None:
                sink.append(json.loads(req.data.decode("utf-8")))
            return _Resp(json.dumps({"output": {"task_id": task_id}}).encode("utf-8"))
        return _Resp(download)

    return _open, state


# ---------------- 路由判定 ----------------

@pytest.mark.parametrize("model,base", [
    ("wanx2.1-imageedit", ""),
    ("wanx2.1-imageedit", "https://dashscope.aliyuncs.com/api/v1"),
    ("WANX-anything", "https://x.cn-beijing.maas.aliyuncs.com/api/v1"),
])
def test_route_detects_wanx(model, base):
    assert mod.is_wanx(model, base)


def test_route_not_wanx_for_other_vendors():
    assert not mod.is_wanx("gpt-image-1", "")
    assert not mod.is_wanx("Qwen/Qwen-Image-Edit", "")
    assert not mod.is_wanx("glm-image", mod.GLM_BASE)


# ---------------- function 自动判定 ----------------

def test_style_prompt_uses_stylization_all():
    assert mod._wanx_function("转换成蓝调黄昏电影摄影风格") == "stylization_all"


def test_content_edit_prompt_uses_description_edit():
    assert mod._wanx_function("把画面里的路人都去掉") == "description_edit"


# ---------------- base URL 归一化 ----------------

def test_base_url_from_host_only():
    """业务空间只给 host 也能用（拼 /api/v1）。"""
    assert mod._wanx_base("x.cn-beijing.maas.aliyuncs.com") == \
        "https://x.cn-beijing.maas.aliyuncs.com/api/v1"


def test_base_url_full_prefix_kept():
    assert mod._wanx_base("https://dashscope.aliyuncs.com/api/v1") == \
        "https://dashscope.aliyuncs.com/api/v1"
    assert mod._wanx_base("") == mod.WANX_BASE


# ---------------- 完整链路 ----------------

def test_edit_image_polls_then_saves_new_file(qapp, photo, monkeypatch):
    """PENDING → SUCCEEDED → 下载 → 落盘成新文件，**原图一动不动**。"""
    before = open(photo, "rb").read()
    sink = []
    opener, state = _make_urlopen(
        [_task_body("PENDING"), _task_body("RUNNING"), _task_body("SUCCEEDED", "http://x/r.png")],
        sink=sink)
    monkeypatch.setattr(urllib.request, "urlopen", opener)

    out = mod.edit_image(photo, "转换成蓝调黄昏电影摄影风格", api_key="k",
                         model="wanx2.1-imageedit", strength=0.35)

    assert out != photo and "AI显影_修图_" in out
    assert open(out, "rb").read() == PNG
    assert open(photo, "rb").read() == before, "原图被改了"
    assert state["poll"] == 3, f"应轮询 3 次，实际 {state['poll']}"

    payload = sink[0]
    assert payload["model"] == "wanx2.1-imageedit"
    assert payload["input"]["function"] == "stylization_all"
    assert payload["input"]["base_image_url"].startswith("data:image/jpeg;base64,")
    assert payload["parameters"]["n"] == 1
    assert abs(payload["parameters"]["strength"] - 0.35) < 1e-6, "strength 必须透传"


def test_strength_clamped_to_0_1(qapp, photo, monkeypatch):
    sink = []
    opener, _ = _make_urlopen([_task_body("SUCCEEDED", "http://x/r.png")], sink=sink)
    monkeypatch.setattr(urllib.request, "urlopen", opener)
    mod.edit_image(photo, "换成胶片风格", api_key="k", model="wanx2.1-imageedit", strength=9)
    assert sink[0]["parameters"]["strength"] == 1.0
    mod.edit_image(photo, "换成胶片风格", api_key="k", model="wanx2.1-imageedit", strength=-3)
    assert sink[1]["parameters"]["strength"] == 0.0


def test_content_edit_sends_no_strength(qapp, photo, monkeypatch):
    """指令编辑（改内容）不该带 strength —— 官方 parameters 只写 n。"""
    sink = []
    opener, _ = _make_urlopen([_task_body("SUCCEEDED", "http://x/r.png")], sink=sink)
    monkeypatch.setattr(urllib.request, "urlopen", opener)
    mod.edit_image(photo, "把天空换成晚霞", api_key="k", model="wanx2.1-imageedit")
    assert sink[0]["input"]["function"] == "description_edit"
    assert "strength" not in sink[0]["parameters"]


def test_failed_task_raises_readable_error(qapp, photo, monkeypatch):
    opener, _ = _make_urlopen([_task_body("FAILED")])
    monkeypatch.setattr(urllib.request, "urlopen", opener)
    try:
        mod.edit_image(photo, "换个风格", api_key="k", model="wanx2.1-imageedit")
    except RuntimeError as e:
        assert "FAILED" in str(e)
        return
    raise AssertionError("服务端 FAILED 必须抛错，不能假装成功")


def test_timeout_raises(qapp, photo, monkeypatch):
    """一直 PENDING 时必须超时报错，而不是静默挂住。"""
    opener, _ = _make_urlopen([_task_body("PENDING"), _task_body("PENDING"), _task_body("PENDING")])
    monkeypatch.setattr(urllib.request, "urlopen", opener)
    try:
        mod.edit_image(photo, "换个风格", api_key="k", model="wanx2.1-imageedit", timeout=5)
    except RuntimeError as e:
        assert "超时" in str(e)
        return
    raise AssertionError("轮询超时必须抛错")


def test_submit_without_task_id_reports_raw(qapp, photo, monkeypatch):
    def _open(req, timeout=None):
        return _Resp(b'{"output":{},"request_id":"abc"}')
    monkeypatch.setattr(urllib.request, "urlopen", _open)
    try:
        mod.edit_image(photo, "换个风格", api_key="k", model="wanx2.1-imageedit")
    except RuntimeError as e:
        assert "task_id" in str(e)
        return
    raise AssertionError("没拿到 task_id 必须报出来")


def test_http_error_shows_server_message(qapp, photo, monkeypatch):
    """内容安全拒了（DataInspectionFailed）要能一眼看出来。"""
    def _open(req, timeout=None):
        raise urllib.error.HTTPError(
            "http://x", 400, "Bad Request", {},
            _Resp(b'{"message":"DataInspectionFailed"}')) from None
    monkeypatch.setattr(urllib.request, "urlopen", _open)
    try:
        mod.edit_image(photo, "换个风格", api_key="k", model="wanx2.1-imageedit")
    except RuntimeError as e:
        assert "DataInspectionFailed" in str(e), str(e)
        return
    raise AssertionError("HTTP 错误必须带服务端说明")
