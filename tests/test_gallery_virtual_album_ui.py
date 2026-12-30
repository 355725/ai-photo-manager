# -*- coding: utf-8 -*-
"""相册簿里的自建相册（虚拟相册）：跨文件夹挑照片组一册，只记路径、不动文件。

手机相册的核心就是这个——不是「一个文件夹一本册」，而是「我挑的照片一本册」。
"""
import os
import time

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from src.app.widgets.gallery_page import GalleryPage
from src.core import virtual_albums as va


def _mkphotos(folder, n):
    os.makedirs(folder, exist_ok=True)
    made = []
    for i in range(n):
        p = os.path.join(folder, f"p{i}.jpg")
        Image.new("RGB", (120, 90), (70 + i * 25, 110, 90)).save(p, quality=85)
        made.append(p)
    return made


def _wait_until(fn, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if fn():
            return True
        time.sleep(0.02)
    return bool(fn())


def _dialog_text(value, ok=True):
    return staticmethod(lambda *a, **k: (value, ok))


@pytest.fixture
def page(qapp):
    pg = GalleryPage()
    yield pg
    pg._stop_scan_worker()
    pg.wait_workers(3000)
    pg._settings.set_album_dirs([])
    pg.deleteLater()


def _book_kinds(page):
    return [page._book.item(i).data(Qt.UserRole) for i in range(page._book.count())]


# ---------------- 新建 / 显示 ----------------

def test_new_virtual_album_shows_in_book(page, monkeypatch):
    """没有任何文件夹册时也能开相册簿，并显示自建册（带「自建」标记）。"""
    monkeypatch.setattr(QInputDialog, "getText", _dialog_text("2026 夏天"))
    page._new_virtual_album()
    assert va.names() == ["2026 夏天"]

    page.open_album()
    assert _wait_until(lambda: page._book.count() == 1), "空文件夹册不该拦住相册簿"
    it = page._book.item(0)
    assert it.data(Qt.UserRole) == ("v", "2026 夏天")
    assert "自建" in it.text() and "0 张" in it.text()


def test_new_virtual_album_rejects_duplicate(page, monkeypatch):
    va.create("甲")
    monkeypatch.setattr(QInputDialog, "getText", _dialog_text("甲"))
    page._new_virtual_album()
    assert va.names() == ["甲"] and "已有同名" in page._status.text()


def test_folder_and_virtual_albums_side_by_side(page, tmp_path):
    a, b = (str(tmp_path / n) for n in ("A", "B"))
    _mkphotos(a, 2)
    _mkphotos(b, 1)
    page._settings.set_album_dirs([a, b])
    va.create("自建甲")
    page.open_album()
    assert _wait_until(lambda: page._book.count() == 4), "全部照片 + 2 文件夹册 + 1 自建册"
    kinds = _book_kinds(page)
    assert kinds[0] == "__all__", "「全部照片」仍在最前（只合并文件夹册）"
    assert ("v", "自建甲") in kinds


# ---------------- 加照片 / 移出 ----------------

def test_add_photos_via_dialog_and_dedupe(page, monkeypatch, tmp_path):
    files = _mkphotos(str(tmp_path / "A"), 2)
    va.create("精选")
    monkeypatch.setattr(QInputDialog, "getItem", staticmethod(lambda *a, **k: ("精选", True)))
    page._add_to_virtual_album(files)
    assert va.get("精选")["paths"] == files
    page._add_to_virtual_album(files)
    assert va.get("精选")["paths"] == files, "重复加入不该出现两份"
    assert "已经" in page._status.text()


def test_add_to_brand_new_album(page, monkeypatch, tmp_path):
    files = _mkphotos(str(tmp_path / "A"), 1)
    monkeypatch.setattr(QInputDialog, "getItem",
                        staticmethod(lambda *a, **k: ("＋ 新建相册…", True)))
    monkeypatch.setattr(QInputDialog, "getText", _dialog_text("新册"))
    page._add_to_virtual_album(files)
    assert va.names() == ["新册"]
    assert va.get("新册")["paths"] == files


def test_add_cancelled_changes_nothing(page, monkeypatch, tmp_path):
    files = _mkphotos(str(tmp_path / "A"), 1)
    monkeypatch.setattr(QInputDialog, "getItem", staticmethod(lambda *a, **k: ("", False)))
    page._add_to_virtual_album(files)
    assert va.list_albums() == []


def test_remove_photos_keeps_viewing_that_album(page, tmp_path):
    files = _mkphotos(str(tmp_path / "A"), 3)
    va.create("册")
    va.add_paths("册", files)
    page._virtual_current = "册"
    page._paths = list(files)
    page._root = "册"

    page._remove_from_virtual_album(files[:2])
    assert va.get("册")["paths"] == files[2:]
    assert page._paths == [files[2]], "视图立刻只剩没被移除的那张"
    assert page._virtual_current == "册", "移出照片后仍留在该册里，不该跳回相册簿"


# ---------------- 打开 / 封面 / 排序 / 删除 ----------------

def test_open_virtual_album_shows_photos_from_multiple_folders(page, tmp_path):
    fa = _mkphotos(str(tmp_path / "A"), 2)
    fb = _mkphotos(str(tmp_path / "B"), 1)
    va.create("混选")
    va.add_paths("混选", fa + fb)

    page.open_album()
    assert _wait_until(lambda: page._book.count() == 1)
    page._on_album_book_open(page._book.item(0))
    assert page._virtual_current == "混选"
    assert sorted(page._paths) == sorted(fa + fb), "跨文件夹挑的照片都在册里"
    assert page._root == "混选"
    assert not page._back_book_btn.isHidden(), "进入自建册后要有返回入口"


def test_virtual_album_cover_used_in_book(page, tmp_path):
    files = _mkphotos(str(tmp_path / "A"), 3)
    va.create("册")
    va.add_paths("册", files)
    va.set_cover("册", files[0])
    page.open_album()
    assert _wait_until(lambda: page._book.count() == 1)
    assert page._book.item(0).data(Qt.UserRole + 1) == files[0], "相册簿用指定封面"


def test_pin_and_move_virtual_album(page):
    for n in ("A", "B", "C"):
        va.create(n)
    va.set_pinned("C", True)
    page.open_album()
    assert _wait_until(lambda: page._book.count() == 3)
    assert [k[1] for k in _book_kinds(page)] == ["C", "A", "B"], "置顶册排最前"
    # 置顶册固定在最前，此时不给「上移/下移」（点了也看不出变化）；取消置顶后再手动排序
    va.set_pinned("C", False)
    page._move_album(("v", "C"), -1)
    assert va.names() == ["A", "C", "B"], "取消置顶后可手动上移"


def test_delete_virtual_album_needs_confirm(page, monkeypatch):
    va.create("甲")
    va.create("乙")
    page.open_album()
    assert _wait_until(lambda: page._book.count() == 2)

    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Cancel)
    page._remove_album(("v", "甲"))
    assert va.names() == ["甲", "乙"], "点取消不该删册"

    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Ok)
    page._remove_album(("v", "甲"))
    assert va.names() == ["乙"]
    assert _wait_until(lambda: page._book.count() == 1)


def test_rename_virtual_album(page, monkeypatch):
    va.create("甲")
    monkeypatch.setattr(QInputDialog, "getText", _dialog_text("乙"))
    page._rename_album(("v", "甲"))
    assert va.names() == ["乙"]

    va.create("丙")
    monkeypatch.setattr(QInputDialog, "getText", _dialog_text("丙"))
    page._rename_album(("v", "乙"))
    assert sorted(va.names()) == ["丙", "乙"], "撞名要拒绝"
    assert "已有同名" in page._status.text()
