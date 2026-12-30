"""社媒导出对话框 单元测试：勾选范围 + 导出项/文案的下标对齐。

要点：
- 顶部先设 `QT_QPA_PLATFORM=offscreen` 再导入 PySide6，使测试无需显示器也能跑；
- 用桩替换 `_ExportWorker`（同步发信号），从而在无网络/无线程的前提下，
  真正跑到 `_export()` 的取值逻辑——**这里正是「文案按下标对齐」的关键路径**。
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PIL import Image

PySide6 = pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from src.app.widgets import social_export_dialog as sed  # noqa: E402
from src.app.widgets.social_export_dialog import SocialExportDialog  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


class _Sig:
    def __init__(self):
        self._fns = []

    def connect(self, fn):
        self._fns.append(fn)

    def emit(self, *a):
        for fn in list(self._fns):
            fn(*a)


class _StubWorker:
    """同步桩：start() 立刻回调 done，因此不必等线程、也不碰磁盘/网络。"""

    last = None

    def __init__(self, items, output_dir, copies=None, parent=None):
        self.items = items
        self.output_dir = output_dir
        self.copies = dict(copies or {})
        self.done = _Sig()
        self.failed = _Sig()
        self.finished = _Sig()
        _StubWorker.last = self

    def start(self):
        self.done.emit({"exported": len(self.items), "failed": 0, "errors": [],
                        "dirs": {}, "copy_count": len(self.copies), "names": []})
        self.finished.emit()

    def isRunning(self):
        return False

    def wait(self, ms=0):
        return True

    def deleteLater(self):
        pass


@pytest.fixture
def dialog(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(sed, "_ExportWorker", _StubWorker)
    monkeypatch.setattr(sed.QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(sed.QMessageBox, "warning", staticmethod(lambda *a, **k: None))

    src = tmp_path / "src"
    src.mkdir()

    def mk(name, color):
        p = src / name
        a = np.full((600, 800, 3), color, np.uint8)
        a[300:450, 100:350] = 235
        Image.fromarray(a).save(p, quality=90)
        return str(p)

    picks = [{"path": mk(f"P{i}.jpg", (40 + i * 30, 40, 40)), "name": f"P{i}.jpg",
              "score": s, "grade": g, "category": "风景", "review": "r", "ai_review": "r"}
             for i, (s, g) in enumerate([(95, "S"), (85, "A"), (72, "B"), (81, "A")])]
    dlg = SocialExportDialog(picks, str(tmp_path))
    yield dlg
    dlg.deleteLater()


def test_default_selects_all(dialog):
    assert dialog._checked == {0, 1, 2, 3}
    assert dialog._sel_label.text() == "已选 4 / 4 张"
    assert dialog._btn_export.isEnabled()
    assert "4" in dialog._btn_export.text()


def test_clear_disables_export(dialog):
    dialog._check_none()
    assert dialog._checked == set()
    assert dialog._sel_label.text() == "已选 0 / 4 张"
    assert not dialog._btn_export.isEnabled()


def test_export_with_nothing_checked_is_blocked(dialog):
    dialog._check_none()
    dialog._export()
    assert _StubWorker.last is None or _StubWorker.last.items == []


def test_check_a_grade_only(dialog):
    dialog._check_a_grade()
    assert dialog._checked == {0, 1, 3}          # S / A / A；B(下标2) 被排除


def test_manual_toggle_updates_counter(dialog):
    dialog._check_a_grade()
    dialog._list.item(1).setCheckState(Qt.Unchecked)
    assert dialog._checked == {0, 3}
    assert dialog._sel_label.text() == "已选 2 / 4 张"


def test_export_only_checked_and_copies_align(dialog):
    """核心不变量：非连续选择时，导出的图片与文案必须一一对上，不串位。"""
    dialog._check_none()
    dialog._list.item(0).setCheckState(Qt.Checked)
    dialog._list.item(3).setCheckState(Qt.Checked)     # 非连续：跳过 1、2
    dialog._copies[0] = {"title": "第0张", "body": "A"}
    dialog._copies[3] = {"title": "第3张", "body": "B"}

    dialog._export()
    w = _StubWorker.last
    assert [it["name"] for it in w.items] == ["P0.jpg", "P3.jpg"]
    # 文案按 item 下标（0、1）对齐到 P0、P3
    assert set(w.copies.keys()) == {0, 1}
    assert w.copies[0]["title"] == "第0张"
    assert w.copies[1]["title"] == "第3张"


def test_export_skips_unreadable_and_shifts_copies(dialog):
    """中间夹一张读不出的：跳过它，且后面那张的文案不能因此错位。"""
    dialog._picks[1]["path"] = os.path.join(str(dialog._output_dir), "missing.jpg")
    dialog._copies[0] = {"title": "第0张", "body": "A"}
    dialog._copies[2] = {"title": "第2张", "body": "C"}

    dialog._export()
    w = _StubWorker.last
    assert [it["name"] for it in w.items] == ["P0.jpg", "P2.jpg", "P3.jpg"]
    assert w.copies[0]["title"] == "第0张"
    assert w.copies[1]["title"] == "第2张"      # 对齐到 P2，而不是被跳过的 P1
