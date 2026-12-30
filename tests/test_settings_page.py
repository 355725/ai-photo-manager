"""设置页（侧栏）测试：字段联动、保存生效、关于区版本、自检线程清理。"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from src.app.widgets.settings_page import SettingsPage
from src.config.settings import SettingsManager
from src.utils.app_info import app_version


@pytest.fixture
def page(qapp):
    pg = SettingsPage()
    yield pg
    pg.close()


def test_fields_prefill_from_settings(qapp, tmp_path):
    s = SettingsManager()
    s.set_api_key("sk-test-123")
    s.set_model_override("glm-4v-plus")
    pg = SettingsPage()
    try:
        assert pg._key.text() == "sk-test-123"
        assert pg._override.text() == "glm-4v-plus"
        assert pg._notify.isChecked() == s.get_notify_on_finish()
    finally:
        s.set_api_key("")
        s.set_model_override("")
        pg.close()


def test_save_persists_and_signals(qapp):
    s = SettingsManager()
    pg = SettingsPage()
    try:
        pg._key.setText("sk-new-key")
        pg._override.setText("glm-4v-flash")
        pg._base_url.setText("https://example.com/v1")
        pg._notify.setChecked(True)
        pg._shutdown.setChecked(False)
        fired = []
        pg.saved.connect(lambda: fired.append(1))
        pg._save()
        assert fired == [1]
        assert s.get_api_key() == "sk-new-key"
        assert s.get_model_override() == "glm-4v-flash"
        assert s.get_base_url() == "https://example.com/v1"
        assert s.get_notify_on_finish() is True
        assert s.get_auto_shutdown() is False
        assert "已保存" in pg._save_status.text()
        # Key 保存后存储位置提示要刷新（keychain/encrypted）
        assert pg._key_hint.text() != "视觉 API Key：尚未配置"
    finally:
        s.set_api_key("")
        s.set_base_url("")
        s.set_model_override("")
        s.set_notify_on_finish(False)
        s.set_auto_shutdown(False)
        pg.close()


def test_about_card_shows_version(qapp):
    pg = SettingsPage()
    try:
        v = app_version()
        assert v, "版本号不能为空"
        # 关于卡与侧栏 footer 都取 app_version；这里校验格式 x.y.z
        parts = v.split(".")
        assert len(parts) >= 2 and all(p.isdigit() for p in parts), v
    finally:
        pg.close()


def test_home_goto_settings_signal(qapp, monkeypatch, tmp_path):
    """首页「设置」按钮发 goto_settings 信号（不再弹对话框）。"""
    from src.app.widgets.home_page import HomePage
    hp = HomePage()
    fired = []
    hp.goto_settings.connect(lambda: fired.append(1))
    hp._open_settings()
    assert fired == [1]
    hp.deleteLater()


def test_gallery_and_export_fields_persist(qapp, tmp_path):
    """图库行为/导出参数保存后写入设置并被消费方读取。"""
    s = SettingsManager()
    pg = SettingsPage()
    try:
        pg._g_sort.setCurrentIndex(pg._g_sort.findData("name"))
        pg._g_auto_open.setChecked(False)
        pg._g_preload.setChecked(False)
        pg._e_mode.setCurrentIndex(pg._e_mode.findData("original"))
        pg._e_edge.setCurrentIndex(pg._e_edge.findData(3000))
        pg._save()
        assert s.get_gallery_sort() == "name"
        assert s.get_gallery_auto_open() is False
        assert s.get_viewer_preload() is False
        assert s.get_export_mode() == "original"
        assert s.get_export_long_edge() == 3000
        # 恢复默认，防止影响其他测试
        s.set_gallery_sort("shot")
        s.set_gallery_auto_open(True)
        s.set_viewer_preload(True)
        s.set_export_mode("phone")
        s.set_export_long_edge(4000)
    finally:
        pg.close()


def test_thumb_cache_stats_and_clear(qapp, monkeypatch, tmp_path):
    """缓存统计与清理：清掉的是缩略图缓存目录（可自动重建），不碰照片。"""
    from src.core.culling import thumb_cache
    fake = tmp_path / "thumbs"
    fake.mkdir()
    (fake / "a.jpg").write_bytes(b"x" * 1024)
    (fake / "b.jpg").write_bytes(b"y" * 2048)
    monkeypatch.setattr(thumb_cache, "_cache_root", lambda: fake)
    n, sz = thumb_cache.cache_stats()
    assert n == 2 and sz == 3072
    cleared = thumb_cache.clear_cache()
    assert cleared == 2
    assert thumb_cache.cache_stats() == (0, 0)


def test_autostart_toggle(tmp_path, monkeypatch):
    """开机启动开关：写/删用户 LaunchAgent（HOME 指向临时目录隔离）。"""
    import os
    from src.utils import autostart
    monkeypatch.setenv("HOME", str(tmp_path))
    # 不碰真实 launchd：launchctl 调用换成记录器
    calls = []
    monkeypatch.setattr(autostart.subprocess, "run",
                        lambda *a, **k: calls.append(a[0]))
    # 开发环境 bundle 取 dist/AI显影.app——测试里直接指定
    monkeypatch.setattr(autostart, "_app_bundle", lambda: tmp_path / "AI显影.app")
    (tmp_path / "AI显影.app").mkdir()
    assert autostart.is_enabled() is False
    autostart.set_enabled(True)
    plist = tmp_path / "Library" / "LaunchAgents" / autostart.PLIST_NAME
    assert plist.exists()
    text = plist.read_text(encoding="utf-8")
    assert "RunAtStart" in text
    assert f"<string>{tmp_path / 'AI显影.app'}</string>" in text, "plist 必须指向 .app 本体"
    assert autostart.is_enabled() is True
    autostart.set_enabled(False)
    assert autostart.is_enabled() is False
    assert calls and all(c[0] == "/bin/launchctl" for c in calls)


def test_preview_and_window_remember_persist(qapp):
    """预览清晰度与记住窗口大小保存后写入设置。"""
    s = SettingsManager()
    pg = SettingsPage()
    try:
        pg._g_preview.setCurrentIndex(pg._g_preview.findData(3600))
        pg._win_remember.setChecked(True)
        pg._save()
        assert s.get_preview_long() == 3600
        assert s.get_window_remember() is True
        s.set_preview_long(2600)
        s.set_window_remember(False)
    finally:
        pg.close()


def test_window_size_roundtrip(qapp):
    from src.config.settings import SettingsManager
    s = SettingsManager()
    s.set_window_size(1200, 760)
    assert s.get_window_size() == (1200, 760)
    s.set_window_size("", 0) if False else None


def test_version_fallback_matches_spec():
    """兜底版本号必须与 build_mac.spec 一致。

    frozen 下 Info.plist 读取失败时「关于」页会显示 `_FALLBACK`；它一旦漂移
    （曾长期停在 1.40.47）就会显示旧版本。发版时两处一起改。
    """
    import re
    from pathlib import Path

    from src.utils import app_info

    spec = Path(app_info.__file__).resolve().parents[2] / "build_mac.spec"
    m = re.search(r'"CFBundleShortVersionString":\s*"([\d.]+)"',
                  spec.read_text(encoding="utf-8"))
    assert m, "build_mac.spec 里找不到 CFBundleShortVersionString"
    assert m.group(1) == app_info._FALLBACK, (
        f"_FALLBACK={app_info._FALLBACK} 与 spec={m.group(1)} 不一致")


def test_autostart_bundle_path_in_frozen_mode(tmp_path, monkeypatch):
    """打包环境 sys.executable 在 .app/Contents/MacOS/ 下，必须上三级才得到 .app。

    只上两级会写成 Contents → `open -a` 报 "executable is missing"，
    开机自启静默失效（实测踩过）。
    """
    from src.utils import autostart

    app = tmp_path / "AI显影.app"
    exe = app / "Contents" / "MacOS" / "AI显影"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(autostart.sys, "frozen", True, raising=False)
    monkeypatch.setattr(autostart.sys, "executable", str(exe))
    assert autostart._app_bundle() == app


def test_autostart_rejects_non_app_bundle(tmp_path, monkeypatch):
    """解析结果不是 .app 时必须报错，而不是写出一条启动不了的 plist。"""
    from src.utils import autostart

    exe = tmp_path / "plain" / "Contents" / "MacOS" / "AI显影"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(autostart.sys, "frozen", True, raising=False)
    monkeypatch.setattr(autostart.sys, "executable", str(exe))
    with pytest.raises(FileNotFoundError):
        autostart._app_bundle()