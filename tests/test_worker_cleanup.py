# -*- coding: utf-8 -*-
"""线程收尾：wait() 完 ≠ 收干净（2026-11-04）。

10-13 实测过一次稳定 segfault：修图页的缩略图线程结束后，队列里剩下的
done 信号在页面销毁后才投递，槽去碰已删除的 C++ 控件 → 进程直接崩
（try/except 拦不住）。当时只修了 PromptEditPage.stop_worker。

这里检查其它页面的 wait_workers 是否也漏了同一层保护。
"""
import pytest
from PySide6.QtCore import QThread, Signal

from src.app.widgets.gallery_page import GalleryPage
from src.app.widgets.search_page import SearchPage


class _DummyWorker(QThread):
    done = Signal(str)
    failed = Signal(str)
    progressed = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.stopped = False

    def stop(self):
        self.stopped = True


def test_gallery_wait_workers_stops_late_signals(qapp, monkeypatch):
    page = GalleryPage()
    w = _DummyWorker(page)
    got = []
    w.done.connect(lambda x: got.append(x))
    page._scan_worker = w       # 真实场景里 worker 一定登记在页面字段上
    monkeypatch.setattr(page, "_active_workers", lambda: [w])

    page.wait_workers(100)
    w.done.emit("late")
    assert got == [], "图库收尾后仍投递信号，界面销毁时会 segfault"


def test_culling_wait_workers_disconnects_finished_worker(qapp):
    from src.app.widgets.culling_page import CullingPage
    page = CullingPage()
    w = _DummyWorker(page)
    got = []
    w.done.connect(lambda x: got.append(x))
    page._scan_worker = w       # 未 start：_w_running() 为 False，原来会跳过

    assert page.wait_workers(100)
    w.done.emit("late")
    assert got == [], "已结束的 worker 没断信号"


def test_culling_wait_workers_covers_nl_worker(qapp):
    """一句话检索线程原来根本不在收尾名单里。"""
    from src.app.widgets.culling_page import CullingPage
    page = CullingPage()
    w = _DummyWorker(page)
    got = []
    w.done.connect(lambda x: got.append(x))
    page._nl_worker = w

    page.wait_workers(100)
    w.done.emit("late")
    assert got == []


def test_group_compare_close_disconnects_judge_worker(qapp, monkeypatch):
    """AI 裁决线程是 dialog 子对象，关窗时原来完全没管 → 运行中线程被销毁。"""
    from PySide6.QtGui import QCloseEvent
    from src.app.widgets.culling_page import _GroupCompareDialog

    class _S:
        def group_items(self, gid):
            return []

    class _P:
        _session = _S()

    for name in ("_build_ui", "_refresh_cards", "_queue_loads"):
        monkeypatch.setattr(_GroupCompareDialog, name, lambda self: None)

    dlg = _GroupCompareDialog(_P(), 0)
    judge = _DummyWorker(dlg)
    got = []
    judge.done.connect(lambda x: got.append(x))
    dlg._loader = None
    dlg._judge_worker = judge
    dlg.closeEvent(QCloseEvent())
    judge.done.emit("late")
    assert got == []


def test_preview_close_disconnects_loader(qapp, monkeypatch):
    from PySide6.QtGui import QCloseEvent
    from src.app.widgets.culling_page import _PreviewDialog

    for name in ("_build_ui", "_show_current"):
        monkeypatch.setattr(_PreviewDialog, name, lambda self: None)
    dlg = _PreviewDialog(object(), [], 0)
    w = _DummyWorker(dlg)
    got = []
    w.done.connect(lambda x: got.append(x))
    dlg._loader = w
    dlg.closeEvent(QCloseEvent())
    w.done.emit("late")
    assert got == []


def test_settings_close_disconnects_ping_worker(qapp):
    """弹窗关闭后主事件循环继续跑，残留信号更要断干净。"""
    from PySide6.QtGui import QCloseEvent
    from src.app.widgets.settings_dialog import SettingsDialog

    dlg = SettingsDialog()
    w = _DummyWorker(dlg)
    got = []
    w.done.connect(lambda x: got.append(x))
    dlg._ping_worker = w
    dlg.closeEvent(QCloseEvent())
    w.done.emit("late")
    assert got == []


def test_gallery_disconnects_already_finished_worker(qapp, monkeypatch):
    """已 finished 的 worker 不在 _active_workers() 里，但信号仍可能没投递。"""
    page = GalleryPage()
    w = _DummyWorker(page)
    got = []
    w.done.connect(lambda x: got.append(x))
    page._scan_worker = w
    monkeypatch.setattr(page, "_active_workers", lambda: [])

    assert page.wait_workers(100)
    w.done.emit("late")
    assert got == [], "已结束的线程没断信号，正是 segfault 的那批"


def test_search_wait_workers_stops_late_signals(qapp, monkeypatch):
    page = SearchPage()
    w = _DummyWorker(page)
    got = []
    w.done.connect(lambda x: got.append(x))
    monkeypatch.setattr(page, "_scan_worker", w)
    monkeypatch.setattr(page, "_thumb_loader", None)

    page.wait_workers(100)
    w.done.emit("late")
    assert got == [], "搜索页收尾后仍投递信号"
