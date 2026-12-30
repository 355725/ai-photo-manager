"""AI 提示词修图：API 层与提示词库（回归保护）。

重点守护三条红线：
- **绝不覆盖原图**（结果写新文件，重名自动 _2/_3）；
- 未配置 Key / 模型名时**拒绝调用**（避免误发请求花钱）；
- 提示词库：预置可用、保存能读回、存档损坏退回预置、不允许存空库。
"""
import base64
import json

import pytest
from PIL import Image

from src.core.ai import image_edit
from src.core.ai.image_edit import edit_image, out_path_for
from src.core.retouch import prompt_library


@pytest.fixture
def photo(tmp_path):
    p = tmp_path / "shot.jpg"
    Image.new("RGB", (800, 600), (120, 90, 70)).save(p, quality=90)
    return str(p)


@pytest.fixture
def photo2(tmp_path):
    """第二张不同的图——路径去重后仍需要 2 张才能测「N 张 = N 次调用」。"""
    p = tmp_path / "shot2.jpg"
    Image.new("RGB", (640, 480), (70, 90, 120)).save(p, quality=90)
    return str(p)


class _FakeImages:
    def __init__(self, item, recorder):
        self._item, self.rec = item, recorder

    def edit(self, **kw):
        self.rec.update(kw)
        return type("R", (), {"data": [self._item]})()


def _patch_client(monkeypatch, item):
    rec = {}
    monkeypatch.setattr(image_edit, "_client",
                        lambda *a, **k: type("C", (), {"images": _FakeImages(item, rec)})())
    return rec


# ---------------- 输出命名：绝不覆盖原图 ----------------

def test_out_path_never_touches_original(photo):
    out = out_path_for(photo)
    assert out.endswith("AI显影_修图_shot.jpg")
    assert out != photo


def test_out_path_increments_when_exists(photo):
    open(out_path_for(photo), "wb").close()      # 已存在一个结果
    assert out_path_for(photo).endswith("AI显影_修图_shot_2.jpg")


# ---------------- edit_image ----------------

def test_edit_writes_new_file_and_keeps_original(photo, monkeypatch):
    item = type("I", (), {"b64_json": base64.b64encode(b"EDITED").decode(), "url": None})()
    rec = _patch_client(monkeypatch, item)
    out = edit_image(photo, "电影感", api_key="k", model="gpt-image-1")
    assert open(out, "rb").read() == b"EDITED"
    assert open(photo, "rb").read(2) == b"\xff\xd8", "原图必须原封不动"
    assert rec["prompt"] == "电影感" and rec["model"] == "gpt-image-1"
    assert rec["image"].name == "image.jpg"      # multipart 需要文件名


def test_edit_accepts_url_response(photo, monkeypatch):
    item = type("I", (), {"b64_json": None, "url": "https://x/y.jpg"})()
    _patch_client(monkeypatch, item)

    class _R:
        def read(self): return b"FROM_URL"
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(image_edit.urllib.request, "urlopen",
                        lambda url, timeout=None: _R())
    assert open(edit_image(photo, "p", api_key="k", model="m"), "rb").read() == b"FROM_URL"


def test_edit_refuses_without_key_or_model(photo, monkeypatch):
    """没配好就直接拒——绝不能白白发请求去烧钱。"""
    with pytest.raises(RuntimeError, match="API Key"):
        edit_image(photo, "p", api_key="", model="m")
    with pytest.raises(RuntimeError, match="模型名"):
        edit_image(photo, "p", api_key="k", model="")


def test_edit_raises_when_no_data(photo, monkeypatch):
    item = type("I", (), {"b64_json": None, "url": None})()
    _patch_client(monkeypatch, item)
    with pytest.raises(RuntimeError):
        edit_image(photo, "p", api_key="k", model="m")


# ---------------- 智谱 GLM 分支（JSON + image_url，非 OpenAI multipart）----------------

def test_is_glm_routing():
    from src.core.ai.image_edit import is_glm
    assert is_glm("glm-image") and is_glm("cogview-4")
    assert is_glm("gpt-image-2", "https://open.bigmodel.cn/api/paas/v4")
    assert not is_glm("gpt-image-2", "")


class _Resp:
    def __init__(self, data):
        self._d = data

    def read(self):
        return self._d

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_glm_edit_posts_json_and_downloads_url(photo, monkeypatch):
    """GLM 走 images/generations + image_url=base64 data URL，再下载返回的 URL。"""
    calls = {}

    def fake_post(url, payload, api_key, timeout=180):
        calls.update({"url": url, "payload": payload, "key": api_key})
        return {"data": [{"url": "https://cdn.example/out.jpg"}]}

    monkeypatch.setattr(image_edit, "_post_json", fake_post)
    monkeypatch.setattr(image_edit, "_download", lambda url, timeout=120: b"GLMOUT")
    out = edit_image(photo, "蓝调电影感", api_key="K", model="glm-image",
                     base_url="https://open.bigmodel.cn/api/paas/v4")
    assert open(out, "rb").read() == b"GLMOUT"
    assert calls["url"] == "https://open.bigmodel.cn/api/paas/v4/images/generations"
    assert calls["payload"]["image_url"].startswith("data:image/jpeg;base64,")
    assert calls["payload"]["prompt"] == "蓝调电影感"
    assert calls["key"] == "K"


def test_glm_surfaces_server_error(photo, monkeypatch):
    """服务端拒绝（比如不接受 data URL）时，把原文错误抛出来而不是静默失败。"""
    monkeypatch.setattr(image_edit, "_post_json",
                        lambda *a, **k: {"error": {"message": "image_url 不支持 data URL"}})
    with pytest.raises(RuntimeError, match="不支持"):
        edit_image(photo, "p", api_key="K", model="glm-image")


def test_glm_missing_url_raises(photo, monkeypatch):
    monkeypatch.setattr(image_edit, "_post_json", lambda *a, **k: {"data": []})
    with pytest.raises(RuntimeError, match="图片 URL"):
        edit_image(photo, "p", api_key="K", model="glm-image")


def test_glm_default_base_when_endpoint_blank(photo, monkeypatch):
    seen = {}

    def fake_post(url, payload, api_key, timeout=180):
        seen["url"] = url
        return {"data": [{"url": "https://x/y.jpg"}]}

    monkeypatch.setattr(image_edit, "_post_json", fake_post)
    monkeypatch.setattr(image_edit, "_download", lambda url, timeout=120: b"x")
    edit_image(photo, "p", api_key="K", model="glm-image", base_url="")
    assert seen["url"] == "https://open.bigmodel.cn/api/paas/v4/images/generations"


# ---------------- 硅基流动分支（images/generations + image 字段）----------------

def test_is_siliconflow_routing():
    from src.core.ai.image_edit import is_siliconflow
    assert is_siliconflow("Qwen/Qwen-Image-Edit")
    assert is_siliconflow("Kwai-Kolors")
    assert is_siliconflow("任意模型", "https://api.siliconflow.com/v1")
    assert not is_siliconflow("gpt-image-2", "")
    assert not is_siliconflow("glm-image", "")


def test_siliconflow_edit_posts_image_field_and_downloads(photo, monkeypatch):
    calls = {}

    def fake_post(url, payload, api_key, timeout=180):
        calls.update({"url": url, "payload": payload})
        return {"images": [{"url": "https://sf.example/out.png"}]}

    monkeypatch.setattr(image_edit, "_post_json", fake_post)
    monkeypatch.setattr(image_edit, "_download", lambda url, timeout=120: b"SFOUT")
    out = edit_image(photo, "电影感", api_key="K", model="Qwen/Qwen-Image-Edit",
                     base_url="https://api.siliconflow.com/v1")
    assert open(out, "rb").read() == b"SFOUT"
    assert calls["url"] == "https://api.siliconflow.com/v1/images/generations"
    assert calls["payload"]["image"].startswith("data:image/jpeg;base64,")
    assert calls["payload"]["model"] == "Qwen/Qwen-Image-Edit"


def test_siliconflow_handles_inline_data_url_result(photo, monkeypatch):
    """硅基流动可能直接返回 data: URL，urlopen 解不了，必须走 base64 解码。"""
    import base64 as _b64
    inline = "data:image/png;base64," + _b64.b64encode(b"INLINE").decode()
    monkeypatch.setattr(image_edit, "_post_json",
                        lambda *a, **k: {"images": [{"url": inline}]})
    monkeypatch.setattr(image_edit, "_download",
                        lambda *a, **k: pytest.fail("data URL 不该走网络下载"))
    out = edit_image(photo, "p", api_key="K", model="Qwen/Qwen-Image-Edit")
    assert open(out, "rb").read() == b"INLINE"


def test_siliconflow_surfaces_error_and_missing_image(photo, monkeypatch):
    monkeypatch.setattr(image_edit, "_post_json",
                        lambda *a, **k: {"error": {"message": "模型不可用"}})
    with pytest.raises(RuntimeError, match="模型不可用"):
        edit_image(photo, "p", api_key="K", model="Qwen/Qwen-Image-Edit")
    monkeypatch.setattr(image_edit, "_post_json", lambda *a, **k: {"images": []})
    with pytest.raises(RuntimeError, match="未返回图片"):
        edit_image(photo, "p", api_key="K", model="Qwen/Qwen-Image-Edit")


def test_siliconflow_default_base(photo, monkeypatch):
    seen = {}

    def fake_post(url, payload, api_key, timeout=180):
        seen["url"] = url
        return {"images": [{"url": "https://x/y.png"}]}

    monkeypatch.setattr(image_edit, "_post_json", fake_post)
    monkeypatch.setattr(image_edit, "_download", lambda url, timeout=120: b"x")
    edit_image(photo, "p", api_key="K", model="Qwen/Qwen-Image-Edit", base_url="")
    assert seen["url"] == "https://api.siliconflow.com/v1/images/generations"


def test_http_error_shows_server_message(photo, monkeypatch):
    """401 只显示「HTTP Error 401」看不出原因——必须把服务端 message 挖出来。

    实测踩过：SiliconFlow 返回 {"code":30014,"message":"Token is invalid."}，
    正是这句话直接定位到「Key 无效」，而不是欠费/模型下线。
    """
    import io as _io
    import urllib.error as _ue

    body = json.dumps({"code": 30014, "message": "Token is invalid."}).encode()
    monkeypatch.setattr(image_edit.urllib.request, "urlopen",
                        lambda *a, **k: (_ for _ in ()).throw(
                            _ue.HTTPError("u", 401, "Unauthorized", {},
                                          _io.BytesIO(body))))
    with pytest.raises(RuntimeError, match="401.*Token is invalid"):
        image_edit._post_json("https://x/v1/images/generations", {}, "BADKEY")


def test_http_error_without_json_body_still_readable(photo, monkeypatch):
    import io as _io
    import urllib.error as _ue

    monkeypatch.setattr(image_edit.urllib.request, "urlopen",
                        lambda *a, **k: (_ for _ in ()).throw(
                            _ue.HTTPError("u", 500, "Server Error", {},
                                          _io.BytesIO(b"<html>oops</html>"))))
    with pytest.raises(RuntimeError, match="500"):
        image_edit._post_json("https://x/v1/images/generations", {}, "K")


# ---------------- 提示词库 ----------------

class _S:
    def __init__(self):
        self.raw = ""

    def get_prompt_library(self):
        return self.raw

    def set_prompt_library(self, t):
        self.raw = t


def test_presets_exist_and_are_copies():
    a = prompt_library.preset_prompts()
    # 2026-10-09：预置从 6 条减到 2 条（他删掉了我编的那 4 条生成式）
    assert len(a) >= 2 and all(x["prompt"] for x in a)
    a[0]["name"] = "改坏了"
    assert prompt_library.preset_prompts()[0]["name"] != "改坏了", "不能改到常量"


def test_blue_hour_preset_ships_with_full_text():
    """「换成蓝调时刻」必须完整落库（用户逐字给的文案，不能截断）。

    2026-10-07：原来叫「蓝调电影感」、带本地滤镜参数；本地滤镜整体删除后
    改名保留——因为实测 pro 跑这条提示词效果很好（AI 擅长冷调重映射）。
    """
    hit = [p for p in prompt_library.preset_prompts() if p["name"] == "换成蓝调时刻"]
    assert hit, "缺少「换成蓝调时刻」提示词"
    t = hit[0]["prompt"]
    for key in ("blue hour", "琥珀橙", "冷暖对比", "爱在黎明破晓前", "自然颗粒"):
        assert key in t, f"提示词缺关键描述：{key}"
    assert len(t) > 150, "文案明显被截断了"


def test_save_then_load_roundtrip():
    s = _S()
    prompt_library.save_prompts(s, [{"name": "我的风格", "prompt": "加暖调"}])
    got = prompt_library.load_prompts(s)
    # 自己的条目在前，且不带预置标记
    assert (got[0]["name"], got[0]["prompt"]) == ("我的风格", "加暖调")
    # 2026-10-07：本地滤镜删除后不再有 local 字段，别让旧调用方以为还能用本地
    assert "local" not in got[0]
    assert not got[0].get("preset")
    # 2026-10-09：预置**始终可见**（原来一存新条目，整组预置就消失）
    names = [g["name"] for g in got]
    assert "诺兰电影调色" in names and "换成蓝调时刻" in names


def test_no_local_filter_code_remains():
    """本地滤镜已整体删除：模块不存在、预置里也没有风格类条目。"""
    import importlib
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("src.core.retouch.local_look")
    assert not hasattr(prompt_library, "LOCAL_LOOKS")
    for p in prompt_library.preset_prompts():
        assert "local" not in p
        assert "本地" not in p["name"]


def test_load_falls_back_on_broken_json():
    s = _S()
    s.raw = "{不是合法 JSON"
    assert len(prompt_library.load_prompts(s)) >= 2, "存档坏了要退回预置"


def test_empty_library_is_allowed_and_falls_back():
    """2026-10-09 行为变更：空库**合法**。

    以前 save 遇到空会抛「提示词库不能为空」，于是用户**删光自己条目后**
    （只剩预置）保存就弹「保存失败」。现在允许存空，load 回退到预置，行为自洽。
    """
    s = _S()
    prompt_library.save_prompts(s, [])                       # 不该抛
    assert prompt_library.load_prompts(s), "空库应回退到预置"
    prompt_library.save_prompts(s, [{"name": "空", "prompt": "   "}])   # 空白也不留
    assert json.loads(s.get_prompt_library()) == []


def test_settings_persist_prompt_library_and_model():
    """设置项经 QSettings 落盘（conftest 已重定向到临时文件）。"""
    from src.config.settings import SettingsManager
    st = SettingsManager()
    st.set_image_edit_model("  gpt-image-1  ")
    st.set_image_edit_endpoint(" https://example.com/v1 ")
    st.set_prompt_library(json.dumps([{"name": "n", "prompt": "p"}],
                                    ensure_ascii=False))
    assert st.get_image_edit_model() == "gpt-image-1"     # 自动去空格
    assert st.get_image_edit_endpoint() == "https://example.com/v1"
    assert prompt_library.load_prompts(st)[0]["name"] == "n"
    st.set_image_edit_model("")
    assert st.get_image_edit_model() == ""                # 清空即移除


# ---------------- 页面：提示词库 + 花钱闸门 ----------------

def test_page_lists_presets_and_states_call_count(qapp, photo, photo2):
    from src.app.widgets.prompt_edit_page import PromptEditPage
    from src.config.settings import SettingsManager
    pg = PromptEditPage(SettingsManager())
    try:
        pg.set_source([photo, photo2])
        assert pg._list.count() >= 2, "应列出预置提示词"
        info = pg._info.text()
        assert "2 次" in info, "必须写明调用次数（每次都计费）"
        assert "上传" in info, "必须告知照片会出网"
        # 2026-10-07：本地滤镜已删除，「处理方式」下拉整个去掉，只剩 AI API
        assert not hasattr(pg, "_mode"), "不该再有本地/AI 模式切换"
        labels = [pg._list.item(i).text() for i in range(pg._list.count())]
        assert not any("本地" in t for t in labels), f"列表不该再标「本地」：{labels}"
    finally:
        pg.stop_worker()


def test_page_never_calls_api_when_not_configured(qapp, photo, monkeypatch):
    """没配模型名时**必须**拦在调用之前——这是花钱闸门。"""
    from src.app.widgets import prompt_edit_page as mod
    from src.config.settings import SettingsManager
    st = SettingsManager()
    st.set_image_edit_model("")                      # 模拟「还没配」
    pg = mod.PromptEditPage(st)
    try:
        pg.set_source([photo])
        pg._prompt.setPlainText("电影感")
        warned = []
        monkeypatch.setattr(mod.QMessageBox, "warning",
                            staticmethod(lambda *a, **k: warned.append(a)))

        def boom(*a, **k):
            raise AssertionError("未配置就发起了 API 调用")

        monkeypatch.setattr(mod, "_EditWorker", boom)
        pg._on_run()
        assert warned, "应提示还没配置"
    finally:
        pg.stop_worker()


def test_page_takes_photos_from_gallery_selection(qapp, photo):
    """照片只能来自「图库当前选中」——没有整文件夹全选（那会一次烧掉几百次调用）。"""
    from src.app.widgets.prompt_edit_page import PromptEditPage
    from src.config.settings import SettingsManager

    class _Gallery:
        def _selected_paths(self):
            return [photo]

    pg = PromptEditPage(SettingsManager())
    try:
        pg.set_gallery(_Gallery())
        pg._take_from_gallery()
        assert pg._paths == [photo]
        assert "1 张" in pg._src_label.text()
    finally:
        pg.stop_worker()


def test_left_nav_has_prompt_edit_page():
    """入口在左侧菜单栏（第 7 个导航项），图库工具栏不再有那个按钮。"""
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    mw = open(os.path.join(root, "src/app/main_window.py"), encoding="utf-8").read()
    assert '("wand", "prompt", "提示词修图")' in mw and "PromptEditPage" in mw
    gp = open(os.path.join(root, "src/app/widgets/gallery_page.py"),
              encoding="utf-8").read()
    assert "_open_prompt_edit" not in gp, "入口应只保留左侧栏一处"
    assert not os.path.exists(os.path.join(root, "src/app/widgets/prompt_edit_dialog.py")), \
        "旧的对话框已被页面取代，不应残留"

def test_nolan_preset_is_complete():
    """抖音来的「诺兰电影调色」必须完整落库（逐字，不能截断）。

    代码**不支持 `negative_prompt` 字段**，所以原视频里的「负面提示词」被我
    改写成自然语言「避免出现：…」——负面词一个都不能漏。
    """
    hit = [p for p in prompt_library.preset_prompts()
           if p["name"] == "诺兰电影调色"]
    assert hit, "缺少「诺兰电影调色」"
    t = hit[0]["prompt"]
    for key in ("IMAX 65mm", "诺兰", "青蓝阴影", "暖棕受光面", "冷暖对冲",
                "胶片颗粒", "保留原图构图", "不改变原有场景结构",
                "避免出现", "假 HDR", "死黑阴影", "高光溢出",
                "过度锐化", "水彩", "二次元"):
        assert key in t, f"提示词缺关键描述：{key}"
    assert len(t) > 300, "文案明显被截断了"


def test_presets_stay_visible_after_saving_mine():
    """回归：保存自己的条目后，预置不能整组消失（他要的「预置始终可见」）。"""
    s = _S()
    prompt_library.save_prompts(s, [{"name": "我的", "prompt": "加暖调"}])
    names = [p["name"] for p in prompt_library.load_prompts(s)]
    assert names[0] == "我的"
    assert set(names) >= {"我的", "诺兰电影调色", "换成蓝调时刻"}


def test_presets_are_not_written_into_my_library():
    """预置不能被保存进用户库（否则固化后删不掉、以后改预置也不生效）。"""
    s = _S()
    got = prompt_library.load_prompts(s)
    prompt_library.save_prompts(s, got)        # 把「含预置」的整份存回去
    stored = json.loads(s.get_prompt_library())
    assert stored == [], f"预置不该入库，实际存了 {stored}"


def test_deleted_preset_stays_gone(qapp, monkeypatch):
    """删掉的预置不能下次启动又冒出来 → 记进隐藏名单。"""
    from PySide6.QtWidgets import QMessageBox

    from src.app.widgets.prompt_edit_page import PromptEditPage
    from src.config.settings import SettingsManager

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    pg = PromptEditPage(SettingsManager())
    try:
        names = [pg._items[i]["name"] for i in range(len(pg._items))]
        pg._list.setCurrentRow(names.index("诺兰电影调色"))
        pg._on_delete()
        assert "诺兰电影调色" in pg._settings.get_hidden_presets(), \
            "删了预置要记进隐藏名单"
        pg2 = PromptEditPage(SettingsManager())     # = 重启
        try:
            names2 = [pg2._items[i]["name"] for i in range(len(pg2._items))]
            assert "诺兰电影调色" not in names2, "删掉的预置不该再冒出来"
            assert "换成蓝调时刻" in names2, "另一条预置要还在"
        finally:
            pg2.stop_worker()
    finally:
        pg.stop_worker()


def test_original_enhance_preset_is_complete():
    """抖音来的「原片增强（保留原色）」必须完整落库。

    特点：**不刻意调色**，只解决发灰/发闷/画面平/畸变；负面词同样要一个不漏
    （代码无 negative_prompt 字段，已改写成「避免出现：」）。
    """
    hit = [p for p in prompt_library.preset_prompts()
           if p["name"] == "原片增强（保留原色）"]
    assert hit, "缺少「原片增强（保留原色）」"
    t = hit[0]["prompt"]
    for key in ("8K", "DSLR", "保持主体身份", "视觉主次关系", "明暗结构",
                "避免画面发平", "动态范围均衡", "奶油散景", "背景虚化",
                "不要刻意调色", "避免出现", "添加云层", "假 HDR",
                "塑料皮肤", "边缘光晕", "AI 感"):
        assert key in t, f"提示词缺关键描述：{key}"
    assert len(t) > 450, "文案明显被截断了"
    assert "**" not in t, "提示词里不该出现 Markdown 标记"


def test_dark_high_color_preset_is_complete():
    """「暗调高彩（街头扫街）」必须完整落库。

    2026-10-09：他给了两条几乎重复的暗色高彩，**确认用这条替换**旧版
    （新文案多了「构图保持不变/ 主体轮廓锐利 / 杜绝高光溢出 / 改动场景结构」）。
    这条原文没有独立负面段（禁止项写在正文里），无需改写成「避免出现：」。
    """
    hit = [p for p in prompt_library.preset_prompts()
           if p["name"] == "暗调高彩（街头扫街）"]
    assert hit, "缺少「暗调高彩（街头扫街）」"
    names = [p["name"] for p in prompt_library.preset_prompts()]
    assert "暗色高彩（街头扫街）" not in names, "旧版应已被替换掉"
    t = hit[0]["prompt"]
    for key in ("构图保持不变", "暗调高彩", "深灰", "低饱和冷色调",
                "小面积高饱和色彩", "红、橙、黄、紫", "禁止全局套统一色滤镜",
                "霓虹发光", "主体轮廓锐利清晰", "肤色还原自然真实",
                "暗部完整保留物体纹理细节", "高光收束克制", "杜绝高光溢出",
                "严禁额外添加光源、物件、人物", "改动原有场景结构"):
        assert key in t, f"提示词缺关键描述：{key}"
    assert "**" not in t, "提示词里不该出现 Markdown 标记"


def test_city_daylight_preset_is_complete():
    """「城市日光纪实（去闷增层次）」必须完整落库，**五个分段标题都要在**。

    这条最长（~970 字）、分段最密，靠 `【曝光控制】` 等标题组织；
    分段用**真换行**（不是字面 \n），模型才读得出结构。
    """
    hit = [p for p in prompt_library.preset_prompts()
           if p["name"] == "城市日光纪实（去闷增层次）"]
    assert hit, "缺少「城市日光纪实（去闷增层次）」"
    t = hit[0]["prompt"]
    for key in ("【固定约束】", "【曝光控制】", "【色彩控制】",
                "【光影与空间】", "【质感控制】", "【最终效果】",
                "消除灰蒙蒙雾感", "禁止死黑糊成一片", "拒绝 HDR 暴力提亮暗部",
                "禁止叠加全局蓝色、青色、棕色、黄色色罩",
                "禁止全图统一增加饱和度", "不依赖背景虚化",
                "禁止过度锐化产生白边", "禁止油画涂抹"):
        assert key in t, f"提示词缺关键段/关键描述：{key}"
    assert "\n" in t and "\\n" not in t, "分段要用真换行，不能是字面 \\n"
    assert "**" not in t, "提示词里不该出现 Markdown 标记"
    assert len(t) > 900, "文案明显被截断了"
