"""删除原文件的安全线 + 批量语义（回归保护）。

铁律：删除**只移入系统废纸篓**、绝不永久删除；调用前必须二次确认；
失败不得虚报成功。实现入口唯一：`file_utils.trash_file` 与
`GalleryPage._delete_photos`。
"""
import pytest

from src.app.widgets import gallery_page as gp
from src.app.widgets.gallery_page import GalleryPage
from src.utils import file_utils as fu


# ---------------- trash_file：只到废纸篓、失败不谎报 ----------------

def test_trash_file_success_returns_empty(tmp_path, monkeypatch):
    f = tmp_path / "a.jpg"
    f.write_bytes(b"\xff\xd8\xff\xd9")
    seen = []
    monkeypatch.setattr(fu, "_trash_call", lambda p: seen.append(p) or True)
    assert fu.trash_file(str(f)) == ""      # 空串 = 成功
    assert seen == [str(f)]


def test_trash_file_reports_failure(tmp_path, monkeypatch):
    f = tmp_path / "b.jpg"
    f.write_bytes(b"\xff\xd8\xff\xd9")
    monkeypatch.setattr(fu, "_trash_call", lambda p: False)
    assert fu.trash_file(str(f)) != "", "后端失败必须报错，不能谎报成功"


def test_trash_file_wraps_backend_exception(tmp_path, monkeypatch):
    f = tmp_path / "c.jpg"
    f.write_bytes(b"\xff\xd8\xff\xd9")

    def boom(p):
        raise PermissionError("只读卷")

    monkeypatch.setattr(fu, "_trash_call", boom)
    assert "只读卷" in fu.trash_file(str(f))


def test_trash_file_skips_backend_when_missing(monkeypatch):
    called = []
    monkeypatch.setattr(fu, "_trash_call", lambda p: called.append(p) or True)
    assert fu.trash_file("/tmp/绝不存在的文件_zzz.jpg") != ""
    assert called == [], "路径不存在时不该调用后端"


# ---------------- 批量删除：确认 / 取消 / 部分失败 ----------------

class _FakeBtn:
    def __init__(self, text):
        self._t = text


class _FakeBox:
    """替换 QMessageBox：记录文案、可控点哪个按钮。"""
    Warning = 1
    YesRole = 2
    RejectRole = 3
    warned = []
    last = None

    def __init__(self, parent=None):
        self._btns = []
        self.default = None
        _FakeBox.last = self

    def setWindowTitle(self, t):
        self.title = t

    def setIcon(self, i):
        pass

    def setText(self, t):
        self.text = t

    def setInformativeText(self, t):
        self.info = t

    def addButton(self, text, role):
        b = _FakeBtn(text)
        self._btns.append(b)
        if role == _FakeBox.YesRole:
            self._yes = b
        return b

    def setDefaultButton(self, b):
        self.default = b

    def exec(self):
        pass

    def clickedButton(self):
        return self._yes if CONFIRM["yes"] else self._btns[-1]

    @staticmethod
    def warning(*a, **k):
        _FakeBox.warned.append(a)


CONFIRM = {"yes": True}


class _PageStub:
    """_delete_photos 的最小上下文（自己兼任 _status，省一层壳）。"""
    _status_text = ""

    def __init__(self, paths=()):
        self._paths = list(paths)
        self._thumbs = {p: 1 for p in self._paths}
        self.rebuilt = 0
        self._status = self

    def setText(self, t):
        type(self)._status_text = t

    def _rebuild_grid(self):
        self.rebuilt += 1


@pytest.fixture
def page_stub(monkeypatch):
    monkeypatch.setattr(gp, "QMessageBox", _FakeBox)
    _FakeBox.warned.clear()
    _PageStub._status_text = ""
    return _PageStub()


def test_batch_delete_removes_all(page_stub, monkeypatch):
    A, B, C = "/p/a.jpg", "/p/b.jpg", "/p/c.jpg"
    monkeypatch.setattr(gp, "trash_file", lambda p: "")
    page_stub._paths = [A, B, C]
    n = GalleryPage._delete_photos(page_stub, [A, B, C])
    assert n == 3
    assert page_stub._paths == []
    assert page_stub.rebuilt == 1


def test_batch_delete_partial_failure_keeps_failed(page_stub, monkeypatch):
    A, B, C = "/p/a.jpg", "/p/b.jpg", "/p/c.jpg"
    monkeypatch.setattr(gp, "trash_file",
                        lambda p: "" if p != B else "只读卷")
    page_stub._paths = [A, B, C]
    n = GalleryPage._delete_photos(page_stub, [A, B, C])
    assert n == 2, "只统计真删成功的张数"
    assert page_stub._paths == [B], "删失败的那张必须留在列表里"
    assert _FakeBox.warned, "部分失败必须单独提示"


def test_batch_delete_cancel_is_noop(page_stub, monkeypatch):
    A, B = "/p/a.jpg", "/p/b.jpg"
    hit = []
    monkeypatch.setattr(gp, "trash_file", lambda p: hit.append(p) or "")
    CONFIRM["yes"] = False
    try:
        page_stub._paths = [A, B]
        assert GalleryPage._delete_photos(page_stub, [A, B]) == 0
    finally:
        CONFIRM["yes"] = True
    assert hit == [] and page_stub._paths == [A, B] and page_stub.rebuilt == 0


def test_confirm_dialog_default_is_cancel(page_stub, monkeypatch):
    """默认按钮必须是「取消」——批量删防手滑的最后一道闸。"""
    monkeypatch.setattr(gp, "trash_file", lambda p: "")
    CONFIRM["yes"] = False
    GalleryPage._delete_photos(page_stub, ["/p/a.jpg"])
    CONFIRM["yes"] = True
    assert _FakeBox.last.default._t == "取消"


def test_single_delete_keeps_bool_semantics(page_stub, monkeypatch):
    """大图查看器依赖 bool 返回值：成功 True / 失败 False。"""
    A = "/p/a.jpg"
    # _delete_file 内部转调 self._delete_photos，把真实实现挂到桩上
    page_stub._delete_photos = (
        lambda paths, parent=None: GalleryPage._delete_photos(page_stub, paths, parent))
    monkeypatch.setattr(gp, "trash_file", lambda p: "")
    assert GalleryPage._delete_file(page_stub, A) is True
    monkeypatch.setattr(gp, "trash_file", lambda p: "失败")
    assert GalleryPage._delete_file(page_stub, A) is False
