"""统一文件/目录选择对话框 测试。

不弹真实对话框：用桩替换 `QFileDialog`，断言我们**确实启用了非原生面板**
（DontUseNativeDialog —— 这是"选文件夹窗口不出现导致卡死"的修复核心），
以及返回值/异常边界的行为契约。
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")   # 必须在导入 PySide6 之前

import pytest

from src.app.widgets import file_dialogs as fd


class _FakeDlg:
    instances = []
    next_result = None
    next_files = []

    def __init__(self, parent=None, title=""):
        self.parent = parent
        self.title = title
        self.file_mode = None
        self.options = {}
        self.directory = None
        self.name_filter = None
        self.raised = self.activated = False
        _FakeDlg.instances.append(self)

    def setFileMode(self, m): self.file_mode = m
    def setOption(self, opt, on=True): self.options[opt] = on
    def setDirectory(self, d): self.directory = d
    def setNameFilter(self, f): self.name_filter = f
    def raise_(self): self.raised = True
    def activateWindow(self): self.activated = True
    def exec(self): return _FakeDlg.next_result
    def selectedFiles(self): return list(_FakeDlg.next_files)


class _FakeQFileDialog:
    class Option:
        ShowDirsOnly = "ShowDirsOnly"
        DontUseNativeDialog = "DontUseNativeDialog"
        DontResolveSymlinks = "DontResolveSymlinks"

    class FileMode:
        Directory = "Directory"
        ExistingFiles = "ExistingFiles"

    class DialogCode:
        Accepted = 1
        Rejected = 0

    def __new__(cls, *a, **k):
        return _FakeDlg(*a, **k)


class _Parent:
    def window(self):
        return self

    def raise_(self):
        self.raised = True

    def activateWindow(self):
        self.activated = True


@pytest.fixture
def fake(monkeypatch):
    _FakeDlg.instances.clear()
    _FakeDlg.next_result = _FakeQFileDialog.DialogCode.Rejected
    _FakeDlg.next_files = []
    monkeypatch.setattr(fd, "QFileDialog", _FakeQFileDialog)
    return _FakeDlg


# --------------------------------------------------------------------------- #
# 目录选择
# --------------------------------------------------------------------------- #
def test_pick_directory_disables_native_panel(fake):
    """核心回归：必须用 Qt 自绘对话框，否则原生面板可能不出现 → 整个 app 卡死。"""
    fake.next_result = _FakeQFileDialog.DialogCode.Accepted
    fake.next_files = ["/Users/c3/Pictures"]
    got = fd.pick_directory(_Parent(), "选择要浏览的文件夹", "/Users/c3")
    d = fake.instances[-1]
    assert d.options["DontUseNativeDialog"] is True
    assert d.options["ShowDirsOnly"] is True
    assert d.file_mode == "Directory"
    assert d.directory == "/Users/c3"
    assert d.title == "选择要浏览的文件夹"
    assert d.raised and d.activated          # 主动到前台
    assert got == "/Users/c3/Pictures"


def test_pick_directory_cancel_returns_empty(fake):
    fake.next_result = _FakeQFileDialog.DialogCode.Rejected
    fake.next_files = ["/somewhere"]
    assert fd.pick_directory(_Parent()) == ""


def test_pick_directory_accepted_but_no_selection(fake):
    fake.next_result = _FakeQFileDialog.DialogCode.Accepted
    fake.next_files = []
    assert fd.pick_directory(_Parent()) == ""


@pytest.mark.parametrize("parent", [None])
def test_pick_directory_without_parent_is_safe(fake, parent):
    fake.next_result = _FakeQFileDialog.DialogCode.Rejected
    assert fd.pick_directory(parent) == ""


def test_pick_directory_bad_start_dir_does_not_raise(fake):
    fake.next_result = _FakeQFileDialog.DialogCode.Rejected

    class _Bad(_Parent):
        def window(self):
            raise RuntimeError("boom")

    assert fd.pick_directory(_Bad(), start_dir="/nonexistent/path") == ""


# --------------------------------------------------------------------------- #
# 文件选择
# --------------------------------------------------------------------------- #
def test_pick_files_builds_filter_and_disables_native(fake):
    fake.next_result = _FakeQFileDialog.DialogCode.Accepted
    fake.next_files = ["/a/1.jpg", "/a/2.nef"]
    got = fd.pick_files(_Parent(), "选择照片", "/a", extensions=[".jpg", ".nef"])
    d = fake.instances[-1]
    assert d.options["DontUseNativeDialog"] is True
    assert d.file_mode == "ExistingFiles"
    assert "*.jpg" in d.name_filter and "*.nef" in d.name_filter
    assert got == ["/a/1.jpg", "/a/2.nef"]


def test_pick_files_cancel_returns_empty_list(fake):
    fake.next_result = _FakeQFileDialog.DialogCode.Rejected
    assert fd.pick_files(_Parent(), extensions=[".jpg"]) == []


def test_pick_files_explicit_name_filter_wins(fake):
    fake.next_result = _FakeQFileDialog.DialogCode.Rejected
    fd.pick_files(_Parent(), name_filter="仅 JPG (*.jpg)", extensions=[".nef"])
    assert fake.instances[-1].name_filter == "仅 JPG (*.jpg)"


# --------------------------------------------------------------------------- #
# 回归守卫：不允许再散落原生静态调用
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("rel", [
    "src/app/widgets/gallery_page.py",
    "src/app/widgets/culling_page.py",
    "src/app/widgets/home_page.py",
])
def test_pages_do_not_call_native_file_dialogs(rel):
    """这些页面必须走 file_dialogs，不得再直接用 QFileDialog 的静态方法
    （原生面板一旦不可见就会让 app 假死，凭这一条守住）。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, rel), encoding="utf-8").read()
    assert "QFileDialog" not in src, f"{rel} 又直接引用了 QFileDialog"
    assert "pick_directory" in src or "pick_files" in src


# --------------------------------------------------------------------------- #
# 真实 QFileDialog 集成：确认 Qt 接受非原生选项，且整条路径不阻塞
# --------------------------------------------------------------------------- #
PySide6 = pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QFileDialog  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def test_real_dialog_accepts_non_native_options(qapp):
    d = QFileDialog()
    d.setOption(QFileDialog.Option.DontUseNativeDialog, True)
    d.setOption(QFileDialog.Option.ShowDirsOnly, True)
    d.setFileMode(QFileDialog.FileMode.Directory)
    assert d.testOption(QFileDialog.Option.DontUseNativeDialog) is True
    assert d.testOption(QFileDialog.Option.ShowDirsOnly) is True


def test_pick_directory_real_path_does_not_block(qapp, monkeypatch):
    """把 exec 换成「立即取消」，跑完整真实构造路径（选项/激活/取值），确认不阻塞、不抛异常。"""
    monkeypatch.setattr(QFileDialog, "exec",
                        lambda self: QFileDialog.DialogCode.Rejected)
    monkeypatch.setattr(QFileDialog, "selectedFiles", lambda self: [])
    assert fd.pick_directory(None, "t", "/tmp") == ""


def test_pick_files_real_path_does_not_block(qapp, monkeypatch):
    monkeypatch.setattr(QFileDialog, "exec",
                        lambda self: QFileDialog.DialogCode.Rejected)
    monkeypatch.setattr(QFileDialog, "selectedFiles", lambda self: [])
    assert fd.pick_files(None, "t", "/tmp", extensions=[".jpg"]) == []
