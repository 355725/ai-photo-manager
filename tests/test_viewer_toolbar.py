# -*- coding: utf-8 -*-
"""查看器底部工具条：自绘矢量图标 + 每个按钮底部的中文功能文字。

对应 2026-12-19 用户反馈「这些图标还是没变，改变成一眼就能认出来的，再在底部加
对应功能文字」：此前按钮用 ⟲ ⟳ ⓘ ⌫ ✓ ✕ 等字符当文字，macOS fallback 字体把它们
裁成乱码（看起来像「c 3 I 3」）；现全部改为 QPainter 自绘图标，并在按钮下加中文标签。
"""
import time

import pytest

from src.app.widgets.gallery_page import _COLOR_NAMES, _GalleryViewer, _tool_icon

PySide6 = pytest.importorskip("PySide6")


def _wait(qapp, v, timeout=3):
    t0 = time.time()
    while time.time() - t0 < timeout:
        qapp.processEvents()
        if v._loader is None and v._strip_loader is None:
            return
        time.sleep(0.01)


@pytest.fixture
def viewer(qapp, tmp_path):
    from PIL import Image
    p = str(tmp_path / "a.jpg")
    Image.new("RGB", (64, 48), (90, 90, 90)).save(p, quality=85)
    v = _GalleryViewer([p], p, {})
    yield v
    v.close()
    _wait(qapp, v)


@pytest.mark.parametrize("name", ["rot_ccw", "rot_cw", "info", "trash",
                                  "check", "cross", "heart", "heart_fill"])
def test_tool_icons_are_drawn_not_glyphs(qapp, name):
    ic = _tool_icon(name)
    assert not ic.isNull()
    img = ic.pixmap(24, 24).toImage()
    assert not img.isNull()
    # 自绘失败会是一张全透明空图：必须真的有可见像素
    assert any(img.pixelColor(x, y).alpha() > 0
               for x in range(img.width()) for y in range(img.height()))


def test_toolbar_buttons_have_icons_and_captions(viewer):
    from PySide6.QtWidgets import QLabel
    for btn in (viewer._fav_btn, viewer._rot_ccw_btn, viewer._rot_cw_btn,
                viewer._props_btn, viewer._del_btn, viewer._pick_btn, viewer._rej_btn):
        assert not btn.icon().isNull()
        assert btn.text() == "", "按钮不再用字符当文字（会被 fallback 字体裁成乱码）"
    caps = {w.text() for w in viewer._bot_bar.findChildren(QLabel)}
    assert {"收藏", "左转", "右转", "属性", "删除", "评分", "清除", "精选", "淘汰"} <= caps
    assert set(_COLOR_NAMES.values()) <= caps


def test_nav_and_favorite_are_adjacent_in_bottom_bar(viewer, qapp):
    """翻页键与收藏键必须并排：鼠标不用在大图两侧和底部来回跑。"""
    viewer.resize(900, 700)
    viewer.show()
    for _ in range(10):
        qapp.processEvents()
    bot = viewer._bot_bar
    prev = viewer._prev_btn
    fav = viewer._fav_btn
    nxt = viewer._next_btn
    # 三者都在底部条里（不再是大图两侧的独立按钮）
    assert prev in bot.findChildren(type(prev))
    assert fav in bot.findChildren(type(fav))
    assert nxt in bot.findChildren(type(nxt))
    # 映射到同一坐标系（按钮各自嵌在 _cell 里，x() 是相对父控件的）
    from PySide6.QtCore import QPoint
    def at(w):
        return w.mapToGlobal(QPoint(0, 0))
    pp, fp, np = at(prev), at(fav), at(nxt)
    # 纵向位置一致（同一行）
    assert pp.y() == fp.y() == np.y()
    # 顺序：上一张 → 收藏 → 下一张，且紧挨着（间距 < 80px）
    assert pp.x() < fp.x() < np.x()
    assert fp.x() - pp.x() < 80 and np.x() - fp.x() < 80
    # 只有一张时两端都禁用（_update_nav_buttons 的既有行为，布局改动不该破坏）
    assert prev.isEnabled() is False
    assert nxt.isEnabled() is False


def test_favorite_toggles_icon_not_text(viewer):
    path = viewer._current_path()
    off = viewer._fav_btn.icon().cacheKey()
    viewer._toggle_favorite()
    assert viewer._favorites.get(path) is True
    assert viewer._fav_btn.text() == ""
    assert viewer._fav_btn.icon().cacheKey() != off
    viewer._toggle_favorite()
    assert viewer._fav_btn.icon().cacheKey() == off
