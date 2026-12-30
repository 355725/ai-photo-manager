"""大图缩放的关键不变量（回归保护）。

这些不变量都对应真实修过的 bug；改缩放代码前先看这里：
- v1.35.12：适配模式第一滚曾从 1.0×预览起步（大图上一步放大 4 倍）；
- v1.35.11：曾每次缩放都重渲染 2600→4096（RAW 之外的普通图也卡）；
- v1.35.10：显示尺寸一度被 pixmap 尺寸锁死，1.6× 之后画面冻住不再变大。
"""
import time

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, Qt
from PySide6.QtGui import QColor, QKeyEvent, QPixmap, QWheelEvent

from src.app.widgets.gallery_page import _GalleryViewer

PW, PH = 2600, 1733          # 与 PreviewLoader(longest=2600) 一致


@pytest.fixture
def viewer(qapp):
    v = _GalleryViewer(["/tmp/_zoom_fixture.jpg"], "/tmp/_zoom_fixture.jpg", {})
    pm = QPixmap(PW, PH)
    pm.fill(QColor(120, 120, 120))
    v._pixmap = pm
    v._image.setPixmap(pm)
    yield v
    # 收尾：把后台解码线程排干，避免退出时 QThread 仍在运行
    t0 = time.time()
    while v._loader is not None and time.time() - t0 < 3:
        qapp.processEvents()
        time.sleep(0.01)
    if v._loader is not None and v._loader.isRunning():
        v._loader.wait(2000)


def _ctrl_wheel(viewer, delta=120):
    viewer.wheelEvent(QWheelEvent(
        QPointF(100, 100), QPointF(100, 100), QPoint(0, 0), QPoint(0, delta),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
        Qt.ScrollPhase.NoScrollPhase, False))


def test_first_tick_from_fit_scale_not_from_100_percent(viewer):
    """适配模式（_zoom=0）第一滚必须从「当前适配倍率」起步，不是跳到 1.0×预览。"""
    fs = viewer._fit_scale()
    assert 0 < fs < 1, "测试前提：视口应小于预览"
    viewer._zoom = 0.0
    _ctrl_wheel(viewer)
    assert viewer._zoom == pytest.approx(fs * viewer._ZOOM_PER_NOTCH)


def test_plus_key_from_fit_also_uses_fit_scale(viewer):
    """键盘 + 有同一个 bug（曾从适配直接跳到 1.25×）。"""
    fs = viewer._fit_scale()
    viewer._zoom = 0.0
    viewer.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Plus,
                                   Qt.KeyboardModifier.NoModifier))
    assert viewer._zoom == pytest.approx(fs * 1.25)


@pytest.mark.parametrize("zoom", [0.5, 1.0, 2.0, 8.0, 32.0])
def test_display_tracks_zoom_without_rerendering(viewer, zoom):
    """显示尺寸跟随 zoom，而 pixmap 恒为原始预览（缩放零重渲染）。"""
    viewer._zoom = zoom
    viewer._anchor = None
    viewer._panning = False
    viewer._apply_zoom()
    size = viewer._image.size()
    assert (size.width(), size.height()) == (int(PW * zoom), int(PH * zoom)), \
        "显示尺寸必须跟随倍率（旧实现会在约 1.6× 冻住）"
    pix = viewer._image.pixmap().size()
    assert (pix.width(), pix.height()) == (PW, PH), \
        "画布里必须始终只有那张原始预览，调参不得重渲染"
