# -*- coding: utf-8 -*-
"""豆包（火山方舟 Ark / Seedream）图像编辑分支测试。

Ark 没有独立的 images/edits 端点——指令编辑也走 images/generations，
和另外四家都不一样，必须单独锁住。全部网络打桩：不花一分钱、不消耗额度。
"""
import base64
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


def _gen_body(item=None, raw=None):
    """raw 直接给 bytes（服务端原文），否则自己拼一个成功响应。"""
    if raw is not None:
        return raw
    item = item if item is not None else {"b64_json": base64.b64encode(PNG).decode()}
    return json.dumps({"data": [item]}).encode("utf-8")


def _make_urlopen(body, download=PNG, sink=None):
    """按请求 URL 分流：images/generations→返回生成结果，其余→下载结果图。"""
    def _open(req, timeout=None):
        url = req if isinstance(req, str) else getattr(req, "full_url", "")
        if "images/generations" in url:
            if sink is not None:
                sink.append(json.loads(req.data.decode("utf-8")))
            return _Resp(body)
        return _Resp(download)
    return _open


MODEL = "doubao-seedream-5-0-pro-260628"


# ---------------- 路由判定 ----------------

@pytest.mark.parametrize("model,base", [
    (MODEL, ""),
    (MODEL, "https://ark.cn-beijing.volces.com/api/v3"),
    ("doubao-seedream-4-5-251128", "ark.cn-beijing.volces.com/api/v3"),
    ("ep-202601011234-abcde", ""),
])
def test_route_detects_ark(model, base):
    assert mod.is_ark(model, base)


def test_route_not_ark_for_other_vendors():
    assert not mod.is_ark("gpt-image-1", "")
    assert not mod.is_ark("wanx2.1-imageedit", "")
    assert not mod.is_ark("Qwen/Qwen-Image-Edit", "")
    assert not mod.is_ark("doubao-pro-32k", "")   # 纯文本模型不该被拉进图像分支


# ---------------- base URL / size 归一化 ----------------

def test_base_url_from_host_only():
    """只填 host 也能用（拼 /api/v3）。"""
    assert mod._ark_base("ark.cn-beijing.volces.com") == \
        "https://ark.cn-beijing.volces.com/api/v3"


def test_base_url_full_prefix_kept():
    assert mod._ark_base("https://ark.cn-beijing.volces.com/api/v3") == \
        "https://ark.cn-beijing.volces.com/api/v3"
    assert mod._ark_base("") == mod.ARK_BASE


def test_size_whitelist():
    """认不准的格式一律不传，别拿 1024x1024 去撞服务端参数校验。"""
    assert mod._ark_size("2K") == "2K"
    assert mod._ark_size("4k") == "4K"
    assert mod._ark_size("1024x1024") is None
    assert mod._ark_size("") is None


# ---------------- 完整链路 ----------------

def test_edit_image_saves_new_file(qapp, photo, monkeypatch):
    """b64_json 直达 → 落盘成新文件，**原图一动不动**。"""
    before = open(photo, "rb").read()
    sink = []
    opener = _make_urlopen(_gen_body(), sink=sink)
    monkeypatch.setattr(urllib.request, "urlopen", opener)

    out = mod.edit_image(photo, "把窗外换成黄昏天空，其余不变", api_key="k", model=MODEL)

    assert out != photo and "AI显影_修图_" in out
    assert open(out, "rb").read() == PNG
    assert open(photo, "rb").read() == before, "原图被改了"


def test_payload_shape(qapp, photo, monkeypatch):
    """字段必须对得上：image / response_format / watermark，且 mime 小写。"""
    sink = []
    monkeypatch.setattr(urllib.request, "urlopen",
                        _make_urlopen(_gen_body(), sink=sink))
    mod.edit_image(photo, "把窗外换成黄昏天空", api_key="k", model=MODEL)

    payload = sink[0]
    assert payload["model"] == MODEL
    assert payload["prompt"] == "把窗外换成黄昏天空"
    assert payload["image"].startswith("data:image/jpeg;base64,")
    assert "JPEG" not in payload["image"][:30], "mime 必须小写，否则服务端会拒"
    assert payload["response_format"] == "b64_json"
    assert payload["watermark"] is False, "默认水印会盖「AI 生成」，必须关掉"
    assert "seed" not in payload and "guidance_scale" not in payload, \
        "Seedream 4.0/4.5/5.0 已废弃这两个字段"


def test_legit_size_is_forwarded(qapp, photo, monkeypatch):
    sink = []
    monkeypatch.setattr(urllib.request, "urlopen",
                        _make_urlopen(_gen_body(), sink=sink))
    mod.edit_image(photo, "换成胶片风格", api_key="k", model=MODEL, size="2K")
    assert sink[0]["size"] == "2K"


def test_url_result_falls_back_to_download(qapp, photo, monkeypatch):
    """服务端给 url 而不是 b64_json 时，要能下载回来。"""
    body = json.dumps({"data": [{"url": "http://cdn.example.com/r.png"}]}).encode("utf-8")
    monkeypatch.setattr(urllib.request, "urlopen", _make_urlopen(body))
    out = mod.edit_image(photo, "换个风格", api_key="k", model=MODEL)
    assert open(out, "rb").read() == PNG


def test_server_error_message_surfaced(qapp, photo, monkeypatch):
    raw = json.dumps({"error": {"code": "InvalidEndpointOrModel",
                                "message": "model not found"}}).encode("utf-8")
    monkeypatch.setattr(urllib.request, "urlopen", _make_urlopen(_gen_body(raw=raw)))
    try:
        mod.edit_image(photo, "换个风格", api_key="k", model=MODEL)
    except RuntimeError as e:
        assert "model not found" in str(e)
        return
    raise AssertionError("服务端 error 必须抛出来，不能假装成功")


def test_http_error_shows_server_message(qapp, photo, monkeypatch):
    def _open(req, timeout=None):
        raise urllib.error.HTTPError(
            "http://x", 401, "Unauthorized", {},
            _Resp(b'{"error":{"message":"invalid api key"}}')) from None
    monkeypatch.setattr(urllib.request, "urlopen", _open)
    try:
        mod.edit_image(photo, "换个风格", api_key="k", model=MODEL)
    except RuntimeError as e:
        assert "401" in str(e) and "invalid api key" in str(e)
        return
    raise AssertionError("HTTP 错误必须带服务端说明")


def test_empty_data_raises(qapp, photo, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen",
                        _make_urlopen(_gen_body(raw=b'{"data":[]}')))
    try:
        mod.edit_image(photo, "换个风格", api_key="k", model=MODEL)
    except RuntimeError as e:
        assert "未返回图片" in str(e)
        return
    raise AssertionError("data 为空必须报错")


def test_bad_result_item_raises(qapp, photo, monkeypatch):
    """既无 b64_json 也无 url（比如返回了字符串）→ 结构异常要报出来。"""
    monkeypatch.setattr(urllib.request, "urlopen",
                        _make_urlopen(_gen_body(raw=b'{"data":["oops"]}')))
    try:
        mod.edit_image(photo, "换个风格", api_key="k", model=MODEL)
    except RuntimeError as e:
        assert "结构异常" in str(e)
        return
    raise AssertionError("返回结构异常必须报错")
