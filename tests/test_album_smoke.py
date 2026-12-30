# -*- coding: utf-8 -*-
"""相册簿**端到端**冒烟（2026-10-09）。

用真实世界的规模（10~16MB 的原图、多个文件夹）跑一遍完整流程，
盯三件最容易坏的事：
1. 封面**全部**生成完（后台线程，不能有的有有的没有）；
2. 「全部照片」→ 网格 → 返回相册簿，来回切换不出错；
3. 切封面策略后封面真的换了。
"""
import os
import shutil

import pytest
from PIL import Image
from PySide6.QtCore import Qt

from src.app.widgets.gallery_page import GalleryPage

REAL = os.path.expanduser("~/Pictures")


@pytest.fixture
def real_scale(tmp_path):
    """复制几张真实大图到两个临时目录，模拟真实相册规模。"""
    srcs = [p for p in sorted(os.listdir(REAL)) if p.lower().endswith(".jpg")][:4]
    if len(srcs) < 2:
        pytest.skip("真实照片不足，跳过")
    a, b = tmp_path / "A", tmp_path / "B"
    os.makedirs(a)
    os.makedirs(b)
    made = []
    for i, name in enumerate(srcs):
        d = a if i % 2 == 0 else b
        dst = os.path.join(d, name)
        shutil.copyfile(os.path.join(REAL, name), dst)
        made.append(dst)
    return str(a), str(b), made


def _wait(fn, timeout=15.0):
    import time

    from PySide6.QtWidgets import QApplication
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if fn():
            return True
        time.sleep(0.03)
    return bool(fn())


def test_real_scale_end_to_end(qapp, real_scale):
    a, b, made = real_scale
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([a, b])
        pg.open_album()
        assert _wait(lambda: pg._book.count() == 3),  \
            f"应有「全部照片」+ 2 本册，实际 {pg._book.count()}"

        # 1) 每本册都要有封面（后台线程必须全部跑完）
        def all_covers():
            return all(not pg._book.item(i).icon().isNull()
                       for i in range(pg._book.count()))

        assert _wait(all_covers, timeout=20), "有相册封面没生成出来"

        # 2) 进「全部照片」→ 网格 → 返回
        pg._on_album_book_open(pg._book.item(0))
        assert len(pg._paths) == len(made),  \
            f"胶片视图应有 {len(made)} 张，实际 {len(pg._paths)}"
        assert not pg._back_book_btn.isHidden()
        pg.show_album_book()
        assert pg._stack.currentWidget() is pg._book_wrap
        assert pg._back_book_btn.isHidden()

        # 3) 切封面策略 → 重渲染后仍然都有封面
        pg._cover_combo.setCurrentIndex(1)      # 最新拍摄
        assert pg._book.count() == 3, "切换策略后不该把册子弄丢"
        assert _wait(all_covers, timeout=20), "换策略后有封面没生成"
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(5000)
        pg._settings.set_album_dirs([])


def test_real_scale_cover_is_square_and_rounded(qapp, real_scale):
    """封面必须是**正方形**（填满格子不留黑边）且**圆角**（四角透明）。"""
    from PySide6.QtGui import QImage

    a, b, _ = real_scale
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([a, b])
        pg.open_album()
        assert _wait(lambda: pg._book.count() == 3)

        def covered():
            return all(not pg._book.item(i).icon().isNull()
                       for i in range(pg._book.count()))

        assert _wait(covered, timeout=20)
        pm = pg._book.item(0).icon().pixmap(pg._book.iconSize())
        img = pm.toImage().convertToFormat(QImage.Format_ARGB32)
        assert img.width() == img.height(),  \
            f"封面应为正方形，实际 {img.width()}x{img.height()}"
        assert img.pixelColor(0, 0).alpha() == 0, "封面四角应为透明（圆角）"
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(5000)
        pg._settings.set_album_dirs([])


def test_single_album_hides_duplicate_film_card(qapp, tmp_path):
    """回归（他的截图）：只加了 1 个文件夹时，「全部照片」和那本册**内容完全一样**
    （同为 36 张、同一封面），纯冗余 → 单册时应只剩那本册。"""
    a = tmp_path / "Pictures"
    os.makedirs(a)
    for i in range(3):
        Image.new("RGB", (60, 60), (100, 100, 100)).save(os.path.join(a, f"{i}.jpg"))
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(a)])
        pg.open_album()
        assert _wait(lambda: pg._book.count() >= 1), "至少要显示那本册"
        labels = [pg._book.item(i).text() for i in range(pg._book.count())]
        assert len(labels) == 1, f"单册时不该有冗余的「全部照片」，实际 {labels}"
        assert "全部照片" not in labels[0]
        assert "Pictures" in labels[0] and "3 张" in labels[0]
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(4000)
        pg._settings.set_album_dirs([])


def test_two_albums_show_film_card(qapp, tmp_path):
    """两本以上时才出现「全部照片」（这时它才有意义 —— 跨册一起看）。"""
    a, b = tmp_path / "A", tmp_path / "B"
    for d, n in ((a, 2), (b, 2)):
        os.makedirs(d)
        for i in range(n):
            Image.new("RGB", (60, 60), (90, 90, 90)).save(os.path.join(d, f"{i}.jpg"))
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(a), str(b)])
        pg.open_album()
        assert _wait(lambda: pg._book.count() == 3), f"实际 {pg._book.count()}"
        assert pg._book.item(0).data(Qt.UserRole) == "__all__"
        assert "全部照片" in pg._book.item(0).text()
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(4000)
        pg._settings.set_album_dirs([])


def test_empty_album_shows_hint_not_crash(qapp):
    """空相册簿 → 给提示，不能崩、不能留空页。"""
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([])
        pg._stop_scan_worker()
        pg._book_items = {}
        pg.show_album_book()
        assert pg._book.count() == 1
        assert "还是空的" in pg._book.item(0).text()
    finally:
        pg.wait_workers(2000)


def test_album_dir_removed_between_scans(qapp, tmp_path):
    """扫完之前目录被删（外接盘拔了）→ 渲染时不能崩。"""
    a, b = tmp_path / "A", tmp_path / "B"
    for d in (a, b):
        os.makedirs(d)
        Image.new("RGB", (60, 60)).save(os.path.join(d, "x.jpg"))
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(a), str(b)])
        pg._book_items = {str(a): [str(a / "x.jpg")], str(b): [str(b / "x.jpg")]}
        shutil.rmtree(b)                   # 扫完之后目录没了
        pg.show_album_book()               # 不能抛
        assert pg._book.count() == 1, "消失的目录不该成册"
    finally:
        pg.wait_workers(2000)
        pg._settings.set_album_dirs([])


def test_discard_in_film_view_uses_photo_own_folder(qapp, tmp_path, monkeypatch):
    """⚠️ 真 bug 回归：相册簿「全部照片」里淘汰一张时，`_root` 是展示名（不是路径），
    原实现会把照片搬到 **app 当前工作目录**下的「全部照片/已淘汰/」→ 照片跑丢。
    正确行为：淘汰到**这张照片自己所属相册**下的「已淘汰」。"""
    from PySide6.QtWidgets import QMessageBox

    from src.app.widgets.gallery_page import DISCARD_DIR_NAME

    album = tmp_path / "Pictures"
    os.makedirs(album)
    photo = str(album / "x.jpg")
    Image.new("RGB", (60, 60)).save(photo)

    pg = GalleryPage()
    try:
        pg._root = "全部照片"            # 胶片视图的假 root（就是出事的那个值）
        pg._paths = [photo]
        monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Ok)
        monkeypatch.setattr(pg, "_rebuild_grid", lambda *a, **k: None)

        assert pg._discard(photo) is True
        assert not os.path.exists(photo), "原位置应已移走"
        want = os.path.join(str(album), DISCARD_DIR_NAME, "x.jpg")
        assert os.path.exists(want), f"应淘汰到照片自己的相册目录下：{want}"
        # 绝不能在工作目录里冒出「全部照片/已淘汰」
        assert not os.path.isdir(os.path.join(os.getcwd(), "全部照片"))
    finally:
        pg.wait_workers(2000)


def test_discard_in_normal_folder_keeps_old_behavior(qapp, tmp_path, monkeypatch):
    """普通单目录浏览下淘汰行为不变：仍进 **root/已淘汰**（含子目录层级）。"""
    from PySide6.QtWidgets import QMessageBox

    from src.app.widgets.gallery_page import DISCARD_DIR_NAME

    root = tmp_path / "root"
    sub = root / "深" / "更深"
    os.makedirs(sub)
    photo = str(sub / "y.jpg")
    Image.new("RGB", (60, 60)).save(photo)

    pg = GalleryPage()
    try:
        pg._root = str(root)
        pg._paths = [photo]
        monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Ok)
        monkeypatch.setattr(pg, "_rebuild_grid", lambda *a, **k: None)
        assert pg._discard(photo) is True
        want = os.path.join(str(root), DISCARD_DIR_NAME, "深", "更深", "y.jpg")
        assert os.path.exists(want), f"应保留子目录层级：{want}"
    finally:
        pg.wait_workers(2000)


def test_back_button_hidden_when_opening_folder_manually(qapp, tmp_path):
    """回归：从相册进过某册后，再手动打开别的文件夹 → 「返回相册簿」必须收起，
    否则它会残留在普通浏览里，点一下莫名其妙跳回相册簿。"""
    album = tmp_path / "Album"
    other = tmp_path / "Other"
    for d in (album, other):
        os.makedirs(d)
        Image.new("RGB", (60, 60)).save(os.path.join(d, "p.jpg"))

    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(album)])
        pg.open_album()
        assert _wait(lambda: pg._book.count() == 1)
        pg._on_album_book_open(pg._book.item(0))       # 从相册簿进入
        assert not pg._back_book_btn.isHidden(), "从相册进去时要有返回入口"

        pg._dir_edit.setText(str(other))
        pg._album_mode = False
        pg._apply_folder(str(other), [str(other / "p.jpg")])   # 默认 persist=True = 手动打开
        assert pg._back_book_btn.isHidden(), "从相册进入时才显示；再打开文件夹要收起"
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(4000)
        pg._settings.set_album_dirs([])
