# -*- coding: utf-8 -*-
"""相册簿边界测试（2026-10-12 主动排查）。

扫一批容易漏的场景，跑出真 bug 再修。覆盖：封面策略切换、封面与 item 错位、
失效目录统计、拖拽冲突、跨册去重。
"""
import os

import pytest
from PySide6.QtCore import Qt

from src.app.widgets.gallery_page import GalleryPage


def _mk(folder, n, color=(90, 90, 90)):
    os.makedirs(folder, exist_ok=True)
    out = []
    for i in range(n):
        p = os.path.join(folder, f"p{i}.jpg")
        from PIL import Image
        Image.new("RGB", (300, 240), color).save(p, quality=88)
        out.append(p)
    return out


def _wait(fn, timeout=12.0):
    import time

    from PySide6.QtWidgets import QApplication
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if fn():
            return True
        time.sleep(0.03)
    return bool(fn())


@pytest.fixture
def pg(qapp):
    page = GalleryPage()
    yield page
    page._stop_scan_worker()
    page.wait_workers(4000)


def _all_covered(page):
    return all(not page._book.item(i).icon().isNull()
               for i in range(page._book.count()))


# ---------------- 封面策略 ----------------

def test_cover_mode_switch_keeps_cover_aligned(qapp, pg, tmp_path):
    """切封面策略 → 重渲染后 covers 与 item 顺序仍要一一对应（错位会张冠李戴）。"""
    a, b = tmp_path / "A", tmp_path / "B"
    _mk(str(a), 3, (120, 30, 30))
    _mk(str(b), 3, (30, 30, 120))
    pg._settings.set_album_dirs([str(a), str(b)])
    try:
        pg.open_album()
        assert _wait(lambda: pg._book.count() == 3)
        assert _wait(lambda: _all_covered(pg), timeout=20)
        before = [pg._book.item(i).data(Qt.UserRole + 1)
                  for i in range(pg._book.count())]
        for idx in (1, 2):                      # 逐个策略切一遍
            pg._cover_combo.setCurrentIndex(idx)
            assert _wait(lambda: _all_covered(pg), timeout=20)
            after = [pg._book.item(i).data(Qt.UserRole + 1)
                     for i in range(pg._book.count())]
            # 封面路径必须始终属于对应那本册（data 里的目录才是权威）
            for i, cover in enumerate(after):
                d = pg._book.item(i).data(Qt.UserRole)
                if d == "__all__":
                    continue
                assert os.path.dirname(cover) == d, \
                    f"封面错位：第 {i} 项封面 {cover} 不属于 {d}"
    finally:
        pg._settings.set_album_dirs([])


def test_cover_mode_switch_does_not_lose_books(qapp, pg, tmp_path):
    """切策略不该把册子弄丢（重渲染 = show_album_book 重跑）。"""
    a, b = tmp_path / "A", tmp_path / "B"
    _mk(str(a), 2)
    _mk(str(b), 2)
    pg._settings.set_album_dirs([str(a), str(b)])
    try:
        pg.open_album()
        assert _wait(lambda: pg._book.count() == 3)
        for i in (1, 2, 0):
            pg._cover_combo.setCurrentIndex(i)
            assert pg._book.count() == 3, f"切到 {i} 后册子丢了"
    finally:
        pg._settings.set_album_dirs([])


def test_total_count_ignores_dead_dirs(qapp, pg, tmp_path):
    """失效目录（已删/盘没挂）不该计入相册簿总张数（状态栏会虚高）。"""
    import shutil

    a, b = tmp_path / "A", tmp_path / "B"
    _mk(str(a), 3)
    _mk(str(b), 2)
    pg._settings.set_album_dirs([str(a), str(b)])
    try:
        pg._book_items = {str(a): [os.path.join(str(a), f"p{i}.jpg") for i in range(3)],
                          str(b): [os.path.join(str(b), f"p{i}.jpg") for i in range(2)]}
        shutil.rmtree(b)                    # B 消失
        pg.show_album_book()
        # 只显示 A 那一本，状态栏总数 = 3（不该算上已消失的 B 的 2 张）
        assert pg._book.count() == 1
        assert "共 3 张" in pg._status.text(), \
            f"总数应只算活着的相册，实际状态栏：{pg._status.text()}"
    finally:
        pg._settings.set_album_dirs([])


# ---------------- 拖拽 ----------------

def test_drag_mixed_dirs_and_files(qapp, pg, tmp_path):
    """一次拖进来「2 个文件夹 + 1 个图片」→ 只加目录，图片忽略。"""
    from PySide6.QtCore import QMimeData, QPoint, QUrl
    from PySide6.QtGui import QDropEvent

    a, b = tmp_path / "A", tmp_path / "B"
    _mk(str(a), 1)
    _mk(str(b), 1)
    stray = os.path.join(str(a), "p0.jpg")
    pg._settings.set_album_dirs([])
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(a)),
                  QUrl.fromLocalFile(stray),
                  QUrl.fromLocalFile(str(b))])
    pg.dropEvent(QDropEvent(QPoint(5, 5), Qt.CopyAction, mime,
                            Qt.LeftButton, Qt.NoModifier))
    assert set(pg._settings.get_album_dirs()) == {str(a), str(b)}


def test_drag_same_folder_twice(qapp, pg, tmp_path):
    """同一文件夹拖两次只算一次（去重）。"""
    from PySide6.QtCore import QMimeData, QPoint, QUrl
    from PySide6.QtGui import QDropEvent

    a = tmp_path / "A"
    _mk(str(a), 1)
    pg._settings.set_album_dirs([])
    for _ in range(2):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(a))])
        pg.dropEvent(QDropEvent(QPoint(5, 5), Qt.CopyAction, mime,
                                Qt.LeftButton, Qt.NoModifier))
    assert pg._settings.get_album_dirs() == [str(a)]


# ---------------- 跨册去重 ----------------

def test_same_photo_in_two_albums(qapp, pg, tmp_path):
    """同一张照片同时属于两本册（加了父目录又加子目录）→ 各册显示各自的全集，
    但「全部照片」里只出现一次。"""
    root, sub = tmp_path / "root", tmp_path / "root" / "sub"
    _mk(str(root), 2, (100, 100, 100))
    sub_files = _mk(str(sub), 2, (200, 50, 50))
    pg._settings.set_album_dirs([str(root), str(sub)])
    try:
        pg.open_album()
        assert _wait(lambda: pg._book.count() == 3)
        pg._on_album_book_open(pg._book.item(0))       # 全部照片
        assert len(pg._paths) == len(set(pg._paths)), \
            "胶片视图里同一张不能出现两次"
    finally:
        pg._settings.set_album_dirs([])
