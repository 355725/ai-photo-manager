# -*- coding: utf-8 -*-
"""相册簿的册级管理：重命名（别名）/ 置顶 / 上移下移 / 手动封面 / 批量收藏。

对应 2026-10-13「继续抄手机相册的相册功能」：相册簿不能只是列文件夹，
还要能改名、置顶排序、自己指定封面、从簿里移除——都只改清单/元数据，不动磁盘文件。
"""
import os
import time

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from src.app.widgets.gallery_page import GalleryPage, _is_fav
from src.config.settings import SettingsManager
from src.core import photo_marks


def _mkphotos(folder, n):
    os.makedirs(folder, exist_ok=True)
    made = []
    for i in range(n):
        p = os.path.join(folder, f"p{i}.jpg")
        Image.new("RGB", (120, 90), (60 + i * 30, 120, 100)).save(p, quality=85)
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


@pytest.fixture
def store(tmp_path):
    f = tmp_path / "photo_marks.json"
    photo_marks._store_path = lambda: str(f)
    photo_marks.reset_cache_for_tests()
    yield str(f)
    photo_marks.reset_cache_for_tests()


@pytest.fixture
def page(qapp):
    pg = GalleryPage()
    yield pg
    pg._stop_scan_worker()
    pg.wait_workers(3000)
    pg._settings.set_album_dirs([])
    pg.deleteLater()


# ---------------- 重命名（别名） ----------------

def test_album_alias_persists_and_shows_in_book(page, tmp_path):
    a = str(tmp_path / "海边")
    _mkphotos(a, 2)
    page._settings.set_album_dirs([a])
    page._settings.set_album_meta(a, alias="2026 夏天")

    assert SettingsManager().get_album_meta()[a]["alias"] == "2026 夏天", \
        "新实例（= 重启软件）也要读得到别名"
    assert page._album_name(a) == "2026 夏天", "显示名应走别名"

    page.open_album()
    assert _wait_until(lambda: page._book.count() == 1), "只有一本册 → 不显示「全部照片」"
    assert "2026 夏天" in page._book.item(0).text()


def test_rename_dialog_sets_and_clears_alias(page, tmp_path, monkeypatch):
    """改名走对话框；改回与文件夹同名 = 没改，别名清掉（不留冗余状态）。"""
    a = str(tmp_path / "A")
    _mkphotos(a, 1)
    page._settings.set_album_dirs([a])

    monkeypatch.setattr(QInputDialog, "getText",
                        staticmethod(lambda *a, **k: ("旅行 2026", True)))
    page._rename_album(a)
    assert page._settings.get_album_meta()[a]["alias"] == "旅行 2026"
    assert page._album_name(a) == "旅行 2026"

    monkeypatch.setattr(QInputDialog, "getText",
                        staticmethod(lambda *a, **k: ("A", True)))
    page._rename_album(a)
    assert (page._settings.get_album_meta().get(a) or {}).get("alias", "") == ""
    assert page._album_name(a) == "A", "清掉别名后回落到文件夹名"


def test_rename_cancelled_keeps_alias(page, tmp_path, monkeypatch):
    a = str(tmp_path / "A")
    _mkphotos(a, 1)
    page._settings.set_album_dirs([a])
    page._settings.set_album_meta(a, alias="原名")
    monkeypatch.setattr(QInputDialog, "getText",
                        staticmethod(lambda *a, **k: ("新名", False)))   # 点取消
    page._rename_album(a)
    assert page._album_name(a) == "原名"


# ---------------- 置顶 / 排序 ----------------

def test_pinned_album_sorts_first(page, tmp_path):
    a, b, c = (str(tmp_path / n) for n in ("A", "B", "C"))
    for d in (a, b, c):
        _mkphotos(d, 1)
    page._settings.set_album_dirs([a, b, c])
    page._settings.set_album_meta(c, pinned=True)

    assert page._ordered_albums([a, b, c]) == [c, a, b], "置顶册排最前，其余保持原顺序"

    page.open_album()
    assert _wait_until(lambda: page._book.count() == 4), "全部照片 + 3 本册"
    assert page._book.item(1).data(Qt.UserRole) == c, "相册簿里第一本应是置顶那本"
    assert "📌" in page._book.item(1).text(), "置顶册要有标记"


def test_move_album_up_down(page, tmp_path):
    a, b, c = (str(tmp_path / n) for n in ("A", "B", "C"))
    s = page._settings
    s.set_album_dirs([a, b, c])
    assert s.move_album_dir(c, -1) == [a, c, b]
    assert s.move_album_dir(a, -1) == [a, c, b], "已在最前 → 不动"
    assert s.move_album_dir(a, +1) == [c, a, b]
    assert s.move_album_dir(b, +1) == [c, a, b], "已在最后 → 不动"


# ---------------- 移除 / 元数据清理 ----------------

def test_removing_album_drops_its_meta(page, tmp_path):
    a, b = (str(tmp_path / n) for n in ("A", "B"))
    s = page._settings
    s.set_album_dirs([a, b])
    s.set_album_meta(a, alias="甲", pinned=True, cover="/tmp/x.jpg")
    s.set_album_dirs([b])
    meta = s.get_album_meta()
    assert a not in meta, "移出相册簿后，别名/置顶/封面不该残留"
    assert b not in meta


def test_remove_album_via_confirm_only_edits_list(page, tmp_path, monkeypatch):
    """从相册簿移除：确认后只改清单（照片一张不动）；点取消则原样保留。"""
    a, b = (str(tmp_path / n) for n in ("A", "B"))
    for d in (a, b):
        _mkphotos(d, 1)
    page._settings.set_album_dirs([a, b])
    page.open_album()
    assert _wait_until(lambda: page._book.count() == 3)

    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Cancel)
    page._remove_album(a)
    assert a in page._settings.get_album_dirs(), "点取消不该移除"

    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Ok)
    page._remove_album(a)
    assert a not in page._settings.get_album_dirs()
    assert a not in page._book_items
    assert _wait_until(lambda: page._book.count() == 1), "只剩一本册 → 不显示「全部照片」"


def test_album_meta_ignores_broken_json(page):
    page._settings._qs.setValue("album_meta_json", "{{{坏JSON")
    assert page._settings.get_album_meta() == {}, "存档坏了要当没有"
    page._settings._qs.setValue("album_meta_json", '["不是字典"]')
    assert page._settings.get_album_meta() == {}


# ---------------- 手动封面 ----------------

def test_manual_cover_wins_and_self_heals(page, tmp_path):
    a = str(tmp_path / "A")
    files = _mkphotos(a, 3)
    page._settings.set_album_dirs([a])
    page._settings.set_album_meta(a, cover=files[0])

    assert page._pick_cover(files, a) == files[0], "手动封面优先于「最新修改」等自动策略"
    # 封面那张被删/移走 → 自动回退，不留空封面
    rest = files[1:]
    assert page._pick_cover(rest, a) in rest


def test_album_dir_of_matches_subfolders(page, tmp_path):
    """相册是递归扫描的，子目录里的照片也算那一册（右键才有「设为封面」）。"""
    a = str(tmp_path / "A")
    sub = os.path.join(a, "sub")
    _mkphotos(sub, 1)
    page._settings.set_album_dirs([a])
    assert page._album_dir_of(os.path.join(sub, "p0.jpg")) == a
    assert page._album_dir_of(str(tmp_path / "别处" / "x.jpg")) == ""


# ---------------- 相册内批量收藏 ----------------

def test_batch_favorite_lands_in_photo_marks(page, store, tmp_path):
    a = str(tmp_path / "A")
    files = _mkphotos(a, 3)
    page._paths = list(files)

    page._set_favorite_batch(files, True)
    assert all(_is_fav(p) for p in files)

    page._set_favorite_batch(files[:2], False)
    assert not any(_is_fav(p) for p in files[:2])
    assert _is_fav(files[2]), "批量取消只作用于传入的那几张"
