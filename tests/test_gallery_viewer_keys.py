"""大图预览器快捷键/收藏的关键不变量（回归保护）。

对应本轮真实修过的 bug：
- Key_0 曾同时绑定「重置缩放」和「清除评分」，重置缩放分支先 return，
  导致 0 清除评分永远失效（1~5 评分后无法用键盘清掉）；
- 收藏（按钮 / F 键）末尾曾调用 _show_current()，把当前图清空显示
  「解码中…」并重新启动解码（RAW 秒级），造成明显闪烁卡顿。
"""
import time

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QKeyEvent, QPixmap

from src.app.widgets.gallery_page import _GalleryViewer

PATH = "/tmp/_viewer_key_fixture.jpg"


@pytest.fixture
def viewer(qapp):
    v = _GalleryViewer([PATH], PATH, {})
    pm = QPixmap(800, 600)
    pm.fill(QColor(120, 120, 120))
    v._pixmap = pm
    v._image.setPixmap(pm)
    yield v
    t0 = time.time()
    while v._loader is not None and time.time() - t0 < 3:
        qapp.processEvents()
        time.sleep(0.01)
    if v._loader is not None and v._loader.isRunning():
        v._loader.wait(2000)


def _key(viewer, key):
    viewer.keyPressEvent(QKeyEvent(
        QEvent.KeyPress, key, Qt.KeyboardModifier.NoModifier))


def _key_mod(viewer, key, mod=Qt.KeyboardModifier.NoModifier):
    viewer.keyPressEvent(QKeyEvent(QEvent.KeyPress, key, mod))


def test_digit_key_sets_rating(viewer):
    _key(viewer, Qt.Key_4)
    assert viewer._ratings.get(PATH) == 4


def test_key_0_clears_rating(viewer):
    """0 必须能清除评分（旧实现被「重置缩放」分支拦截，永远清不掉）。"""
    _key(viewer, Qt.Key_3)
    assert viewer._ratings.get(PATH) == 3
    _key(viewer, Qt.Key_0)
    assert PATH not in viewer._ratings


def test_favorite_button_keeps_image(viewer):
    """点收藏不得清空/重新解码当前图。"""
    pm = viewer._pixmap
    token = viewer._token
    viewer._toggle_favorite()
    assert viewer._pixmap is pm, "收藏后图片必须保留，不得清空重解码"
    assert viewer._token == token, "收藏不应触发重新加载（token 不变）"
    assert viewer._favorites.get(PATH) is True


def test_f_key_favorite_keeps_image(viewer):
    """F 键收藏同样不得重新加载图片。"""
    pm = viewer._pixmap
    token = viewer._token
    _key(viewer, Qt.Key_F)
    assert viewer._pixmap is pm
    assert viewer._token == token
    assert viewer._favorites.get(PATH) is True


def test_shift_digit_sets_color(viewer):
    """Shift+1..6 直接打色标（红/橙/黄/绿/蓝/紫），不与评星冲突。"""
    _key_mod(viewer, Qt.Key_1, Qt.ShiftModifier)
    assert viewer._colors.get(PATH) == "red"
    _key_mod(viewer, Qt.Key_3, Qt.ShiftModifier)
    assert viewer._colors.get(PATH) == "yellow"
    # 再按同色 → 切换清除
    _key_mod(viewer, Qt.Key_3, Qt.ShiftModifier)
    assert PATH not in viewer._colors


def test_shift_digit_does_not_rate(viewer):
    """Shift+2 只打色标，不应写入评分。"""
    _key_mod(viewer, Qt.Key_2, Qt.ShiftModifier)
    assert viewer._colors.get(PATH) == "orange"
    assert PATH not in viewer._ratings


def test_shift_digit_color_out_of_range_ignored(viewer):
    """Shift+数字超过色板范围（无第 7 色）时不应报错或误设。"""
    _key_mod(viewer, Qt.Key_1, Qt.ShiftModifier)
    assert viewer._colors.get(PATH) == "red"
    # Key_7 超出 6 色色板：静默忽略，不影响已有色标
    _key_mod(viewer, Qt.Key_7, Qt.ShiftModifier)
    assert viewer._colors.get(PATH) == "red"
