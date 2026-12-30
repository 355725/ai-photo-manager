# -*- coding: utf-8 -*-
"""2026-12-23 UI 统一与稳定性回归测试。

覆盖本轮真实发生过的问题：
- 侧栏导航 key 与页面 key 混用导致「AI 精评/分析/提示词修图」点了没反应
- 收起态图标不居中、胶囊右侧被裁
- 无选择器 background:transparent 级联抹掉卡片内输入框/按钮填充
- FlowLayout 换行拆开「标签 + 控件」
- QComboBox 弹窗直角 / 裁字 / 撑满全屏 / 透明无背景 / 覆盖原控件
- MapPickDialog 先连按钮后建 _map 导致打开必抛 AttributeError
"""
import os
import time

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QComboBox, QWidget

from src.app.styles.theme import apply_palette, load_stylesheet
from src.app.widgets.map_picker import MapPickDialog


@pytest.fixture
def main_win(qapp):
    old_qss = qapp.styleSheet()
    apply_palette(qapp)
    qapp.setStyleSheet(load_stylesheet())
    from src.app.main_window import MainWindow
    w = MainWindow()
    w.resize(1200, 780)
    w.show()
    qapp.processEvents()
    yield w
    w.close()
    qapp.processEvents()
    qapp.setStyleSheet(old_qss)


def test_left_nav_all_rows_switch_to_correct_page(main_win):
    """每个导航项都切到对应 stack 页，且只有一个项高亮。"""
    w = main_win
    for row in (1, 2, 3, 5, 6, 7, 8):
        w._nav.setCurrentRow(row)
        qapp = QApplication.instance()
        qapp.processEvents()
        key = w._nav_rows[row]
        assert key in w._PAGE_KEYS, f"row {row} 的页面 key {key!r} 不在 _PAGE_KEYS"
        assert w._stack.currentIndex() == w._PAGE_KEYS.index(key)
        selected = [it._page_key for it in w._nav_items if it._sel]
        assert selected == [key], f"row {row} 高亮异常：{selected}"


def test_menu_goto_page_and_settings(main_win):
    """⌘1-8 对应的 _goto_page 全部可达正确页面。"""
    w = main_win
    for k, title in enumerate(w._NAV_TITLES):
        w._goto_page(k)
        QApplication.instance().processEvents()
        assert w._stack.currentIndex() == k, f"{title} 跳页错误"
        assert w._PAGE_KEYS[k] == w._current_nav_key


def test_collapsed_sidebar_centered_and_capsule_not_clipped(main_win):
    """收起态：图标在胶囊内水平居中，胶囊完全落在视口内，底部项同宽对齐。"""
    w = main_win
    if getattr(w, '_sidebar_collapsed', False):
        w._toggle_collapse()
    w._toggle_collapse()          # → 收起
    QApplication.instance().processEvents()
    viewport_w = w._nav.viewport().width()
    for it in (w._nav.item(i) for i in range(w._nav.count())):
        wd = w._nav.itemWidget(it)
        if wd is None:
            continue
        assert wd.width() <= viewport_w, "胶囊宽超出视口（右侧圆角会被裁）"
        ic = wd._icon.geometry()
        assert abs(ic.x() + ic.width() / 2 - wd.width() / 2) <= 2, "图标未居中"
    for bottom in (w._settings_item, w._collapse_item):
        assert bottom.width() == w._nav.itemWidget(w._nav.item(1)).width()
    w._toggle_collapse()          # → 展开，恢复双向几何
    QApplication.instance().processEvents()
    assert w._nav.viewport().width() > viewport_w


def test_settings_containers_use_selector_scoped_transparency(main_win):
    """透明背景必须用带选择器的 QSS，否则级联到后代会抹掉输入框/按钮填充。"""
    from src.app.widgets import settings_page as sp_mod
    src = open(sp_mod.__file__, encoding="utf-8").read()
    assert '"background:transparent;"' not in src.replace(
        'w.setStyleSheet("QWidget#settingsClear{background:transparent;}")', "")
    assert "QWidget#settingsClear{background:transparent;}" in src
    qss = load_stylesheet()
    assert "QWidget#settingsCard QLineEdit" in qss
    assert "background-color: #1C1C1E;" in qss


def test_flow_pair_bundles_label_and_control(main_win):
    """图库筛选行与检索条件行：标签和控件在同一个不可拆分的单元里。"""
    w = main_win
    from src.app.widgets.flow_layout import flow_pair
    for combo in (w._gallery._filter, w._gallery._sort, w._gallery._layout_combo,
                  w._search._min_stars, w._search._cat, w._search._tag):
        parent = combo.parentWidget()
        assert parent is not None and parent.objectName() == "flowPair", (
            f"{combo.objectName()} 未打包进 flow_pair")
        assert any(isinstance(c, QWidget) and c.text() for c in parent.findChildren(QWidget)
                   if hasattr(c, "text")), "flow_pair 内缺少标签"


def test_combo_popup_position_size_and_background(main_win):
    """下拉菜单：左对齐控件、下沿 +6px、限高、不透明背景、圆角 mask。"""
    qapp = QApplication.instance()
    combo = main_win._gallery._filter
    combo.showPopup()
    t0 = time.time()
    popup = None
    while time.time() - t0 < 2:
        qapp.processEvents()
        popup = QApplication.activePopupWidget()
        if popup is not None:
            break
        time.sleep(0.01)
    assert popup is not None, "下拉菜单未弹出"
    # 等一次 0 定时器的几何修整
    t0 = time.time()
    while time.time() - t0 < 1:
        qapp.processEvents()
        if popup.height() <= 340:
            break
        time.sleep(0.01)
    tl = combo.mapToGlobal(combo.rect().topLeft())
    assert abs(popup.x() - tl.x()) <= 2, "弹窗左边缘未与控件对齐"
    assert popup.y() >= tl.y() + combo.height(), "弹窗覆盖了原控件"
    assert popup.height() <= 340, f"弹窗过高：{popup.height()}"
    assert popup.width() >= 180, f"弹窗过窄会裁字：{popup.width()}"
    assert not popup.mask().isNull(), "弹窗缺少圆角 mask"
    assert "background-color: transparent" not in load_stylesheet().split(
        "QComboBox QAbstractItemView {")[1].split("}")[0], "弹窗列表背景透明"
    combo.hidePopup()
    qapp.processEvents()


def test_analysis_and_report_empty_state_cards(main_win):
    """分析/报告页空状态是居中卡片，不露 0% 空进度条或空列表。"""
    w = main_win
    w._nav.setCurrentRow(6)
    assert w._analysis._empty_wrap.isVisible()
    assert not w._analysis._prog_wrap.isVisible()
    assert not w._analysis._tabs.isVisible()
    w._nav.setCurrentRow(7)
    assert w._report._empty_card.isVisible()
    assert not w._report._stats_host.isVisible()
    assert not w._report._history.isVisible()


def test_map_pick_dialog_opens_without_attribute_error(qapp):
    """地图选点对话框：放大/缩小按钮连槽时 _map 已创建，点击可用。"""
    dlg = MapPickDialog()
    dlg.show()
    qapp.processEvents()
    assert dlg._map is not None
    z0 = dlg._map._z
    from PySide6.QtWidgets import QAbstractButton, QPushButton
    push = [b for b in dlg.findChildren(QAbstractButton) if isinstance(b, QPushButton)]
    btn_in = next(b for b in push if b.text() == "＋")
    btn_out = next(b for b in push if b.text() == "－")
    btn_in.click()
    assert dlg._map._z == z0 + 1
    btn_out.click()
    assert dlg._map._z == z0
    qapp.processEvents()
    dlg.close()


def test_viewer_close_button_uses_drawn_icon(qapp, tmp_path):
    """查看器关闭按钮用自绘 X 图标，不再依赖 macOS 易裁切的 ✕ 字符。"""
    from PIL import Image
    from src.app.widgets.gallery_page import _GalleryViewer
    p = str(tmp_path / "a.jpg")
    Image.new("RGB", (800, 600), (40, 60, 80)).save(p, quality=85)
    v = _GalleryViewer([p], p, {})
    v.resize(900, 700)
    v.show()
    qapp.processEvents()
    btns = [b for b in v._top_bar.findChildren(type(v._fav_btn)) if b.objectName() == ""]
    close_btn = next((b for b in btns if not b.icon().isNull()), None)
    assert close_btn is not None, "关闭按钮缺少自绘图标"
    assert "✕" not in close_btn.text()
    v.close()
    qapp.processEvents()


def test_culling_is_running_includes_nl_worker(main_win):
    """AI 指挥官线程运行时，关窗必须判定为忙，避免跳过 wait_workers 崩溃。"""
    from PySide6.QtCore import QThread
    w = main_win._culling
    worker = QThread()
    w._nl_worker = worker
    worker.start()
    qapp = QApplication.instance()
    qapp.processEvents()
    try:
        assert w.is_running(), "AI 指挥官线程在跑，is_running 却返回 False"
    finally:
        worker.quit()
        worker.wait(2000)


def test_map_picker_geo_at_and_zoom_keep_lat_lon_order(qapp):
    """地图选点：坐标换算都带 z，缩放后 _clat/_clon 不颠倒。"""
    from src.app.widgets.map_picker import MapPicker, deg2num, num2deg
    m = MapPicker()
    m.resize(400, 300)
    m._clat, m._clon, m._z = 29.71, 115.99, 6
    lat, lon = m._geo_at(m.width() // 2, m.height() // 2)
    assert abs(lat - 29.71) < 0.05 and abs(lon - 115.99) < 0.05
    m.zoom_by(1)
    qapp.processEvents()
    assert -90 <= m._clat <= 90 and -180 <= m._clon <= 180
    assert abs(m._clat - 29.71) < 5 and abs(m._clon - 115.99) < 5, "缩放后经纬度颠倒或跳飞"
    m.close()
