"""macOS 原生菜单栏：结构、快捷键、转发逻辑（App Store 级规范锁定）。"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.app.main_window import MainWindow


@pytest.fixture()
def win(qapp):
    w = MainWindow()
    yield w
    w.close()


def _titles(menu):
    return [a.text() for a in menu.actions() if not a.isSeparator()]


def test_menu_structure(win):
    # 用 _menus 里保存的引用访问：actions()[i].menu() 的临时 wrapper 被 GC
    # 会连带删除 C++ 对象（PySide6 addMenu 返回值默认 Python-owned）
    menus = win._menus
    assert [m.title() for m in menus] == ["AI显影", "文件", "编辑", "视图", "照片", "窗口", "帮助"]
    assert "关于 AI显影" in _titles(menus[0])
    assert "设置…" in _titles(menus[0])
    assert "退出 AI显影" in _titles(menus[0])
    assert _titles(menus[3])[:8] == MainWindow._NAV_TITLES


def test_menu_shortcuts(win):
    seqs = []
    for menu in win._menus:
        for a in menu.actions():
            if a.shortcut().toString():
                seqs.append(a.shortcut().toString())
    for expect in ("Ctrl+,", "Ctrl+Q", "Ctrl+O", "Ctrl+C", "Ctrl+1", "Ctrl+8",
                   "Ctrl+F", "Ctrl+W", "Ctrl+M"):
        assert expect in seqs, f"缺快捷键 {expect}"


def test_view_menu_switches_pages(win):
    """⌘3 应切到「选片」（导航行 2）。"""
    act = win._menus[3].actions()[2]
    act.trigger()
    assert win._nav.currentRow() == 3      # row 0 是「浏览」节头，选片在 row 3
    assert win._stack.currentIndex() == 2  # 选片页 stack 索引 2
    win._goto_page(0)


def test_edit_forward_to_focused_field(win, qapp):
    """编辑菜单转发：焦点在文本框时拷贝/全选生效。"""
    from PySide6.QtWidgets import QLineEdit, QApplication
    le = QLineEdit("hello world")
    le.show()
    le.setFocus()
    for _ in range(5):
        qapp.processEvents()
        if QApplication.focusWidget() is le:
            break
        __import__("time").sleep(0.02)
    assert QApplication.focusWidget() is le, "offscreen 下焦点应落到文本框"
    called = []
    le.selectAll = lambda *a: called.append(1)
    win._forward_text("selectAll")
    assert called == [1]
    le.deleteLater()


def test_viewer_image_copy_reaches_clipboard(qapp, tmp_path):
    """查看器 ⌘C 复制预览图（菜单转发与窗口级快捷键共用同一入口）。"""
    from PIL import Image
    from PySide6.QtGui import QGuiApplication
    d = tmp_path
    paths = []
    for i in range(2):
        pth = str(d / f"p{i}.jpg")
        Image.new("RGB", (400, 300), (50, 90, 130)).save(pth, quality=85)
        paths.append(pth)
    from src.app.widgets.gallery_page import _GalleryViewer
    QGuiApplication.clipboard().clear()
    v = _GalleryViewer(paths, paths[0], {})
    v.show()
    t0 = __import__("time").time()
    while __import__("time").time() - t0 < 4:
        qapp.processEvents()
        if v._pixmap is not None:
            break
        __import__("time").sleep(0.02)
    v._copy_current()
    assert not QGuiApplication.clipboard().image().isNull()
    v.close()
