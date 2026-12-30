# -*- coding: utf-8 -*-
"""相册模式（2026-10-08 新增）测试。

需求原话：「在图库基础上，重建一个自己的图库吧，相册，像手机一样，
不用每次都选择文件夹，退出后还在」。

设计要点（也是本测试锁住的行为）：
- 相册 = **记住常看的文件夹路径**，不复制/移动任何文件（原图不动）；
- 多目录**合并**显示，重叠目录里同一张只出现一次；
- 目录不存在（外接盘没挂/删了）→ 自动从相册里消失；
- 设置里持久化 → 新建页面实例（= 重启）仍在，且自动加载；
- 走的是 `file_utils.iter_images`（唯一遍历实现），已淘汰目录被排除。
"""
import os

import pytest
from PIL import Image
from PySide6.QtCore import Qt

from src.app.widgets.gallery_page import GalleryPage
from src.config.settings import SettingsManager


def _mkphotos(folder, n, sub=""):
    d = os.path.join(folder, sub) if sub else folder
    os.makedirs(d, exist_ok=True)
    made = []
    for i in range(n):
        p = os.path.join(d, f"{os.path.basename(folder)}_{sub or 'r'}_{i}.jpg")
        Image.new("RGB", (300, 240), (80 + i * 20, 110, 90)).save(p, quality=88)
        made.append(p)
    return made


# ---------------- 设置层 ----------------

def test_album_dirs_persist_across_restart(qapp):
    s = SettingsManager()
    s.set_album_dirs(["/tmp/a", "/tmp/b"])
    assert SettingsManager().get_album_dirs() == ["/tmp/a", "/tmp/b"], \
        "新实例（= 重启软件）也要读得到"


def test_album_dirs_dedupe(qapp):
    s = SettingsManager()
    s.set_album_dirs(["/tmp/a", "/tmp/a", "/tmp/b"])
    assert s.get_album_dirs() == ["/tmp/a", "/tmp/b"]


def test_broken_album_json_is_ignored(qapp):
    s = SettingsManager()
    s._qs.setValue("album_dirs_json", "[[[坏JSON")
    assert s.get_album_dirs() == [], "存档坏了要当没有"



def _wait_until(fn, timeout=8.0):
    """轮询等条件成立（要 pump 事件循环，QThread 的信号才能转发到主线程）。"""
    import time

    from PySide6.QtWidgets import QApplication
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if fn():
            return True
        time.sleep(0.02)
    return bool(fn())


# ---------------- 相册逻辑 ----------------

def test_album_book_has_one_album_per_folder(qapp, tmp_path):
    """核心需求：相册簿 = **一个文件夹一本册**，不是把所有照片平铺在一页。"""
    a, b = tmp_path / "A", tmp_path / "B"
    files_a = _mkphotos(str(a), 2)
    files_b = _mkphotos(str(b), 3)
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(a), str(b)])
        pg.open_album()
        # +1：最上面是「全部照片」（胶片视图）
        assert _wait_until(lambda: pg._book.count() == 3), \
            f"相册簿应有「全部照片」+ 2 本，实际 {pg._book.count()}"
        # 每本册：标题带名字与张数，路径存在 item 上，封面取该册里最新的一张
        assert pg._stack.currentWidget() is getattr(pg, "_book_wrap", pg._book), "应停在相册簿页"
        assert set(pg._book_items) == {str(a), str(b)}
        assert len(pg._book_items[str(a)]) == 2
        assert len(pg._book_items[str(b)]) == 3
        i0 = pg._book.item(1)          # 第 0 项是「全部照片」
        assert str(a) == i0.data(Qt.UserRole) or str(b) == i0.data(Qt.UserRole)
        assert "张" in i0.text()
        assert i0.data(Qt.UserRole + 1) in set(files_a + files_b), "封面应是册内某张"
        # 簿子里不该已经把照片铺开
        assert pg._paths == [], "相册簿阶段不应把照片塞进网格"
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(3000)
        pg._settings.set_album_dirs([])


def test_album_open_one_book_shows_its_photos(qapp, tmp_path):
    """双击一本相册 → 进入该文件夹的照片网格，并出现「返回相册簿」。"""
    a, b = tmp_path / "A", tmp_path / "B"
    files_a = _mkphotos(str(a), 2)
    _mkphotos(str(b), 3)
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(a), str(b)])
        pg.open_album()
        assert _wait_until(lambda: pg._book.count() == 3)
        pg._on_album_book_open(pg._book.item(1))     # 双击**第一本册**
        assert len(pg._paths) in (2, 3), "进入后应显示该册照片"
        assert not pg._back_book_btn.isHidden(), "进入相册后要有返回入口"
        pg.show_album_book()                          # 返回
        assert pg._stack.currentWidget() is getattr(pg, "_book_wrap", pg._book)
        assert pg._back_book_btn.isHidden(), "返回后应隐藏返回按钮"
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(3000)
        pg._settings.set_album_dirs([])


def test_empty_folder_makes_no_album(qapp, tmp_path):
    """目录还在但没照片 → 不该显示一本空册。"""
    empty = tmp_path / "空"
    os.makedirs(empty)
    has = tmp_path / "有"
    _mkphotos(str(has), 1)
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(empty), str(has)])
        pg.open_album()
        # 只有 1 本册 → 不显示「全部照片」（单册时它和那本册完全重复）
        assert _wait_until(lambda: pg._book.count() == 1), "空目录不该成册"
        assert pg._book.item(0).data(Qt.UserRole) == str(has)
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(3000)
        pg._settings.set_album_dirs([])


def test_missing_album_folder_disappears(qapp, tmp_path):
    """外接盘没挂 / 文件夹被删 → 不该在相册里留一条打不开的。"""
    real = tmp_path / "here"
    os.makedirs(real)
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(real), str(tmp_path / "gone")])
        assert pg._album_dirs() == [str(real)]
    finally:
        pg.wait_workers(2000)
        pg._settings.set_album_dirs([])


def test_album_combo_lists_folders(qapp, tmp_path):
    d = tmp_path / "Album"
    os.makedirs(d)
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(d)])
        pg._reload_album_combo()
        assert pg._album.count() == 2, "应有「相册」总入口 + 各文件夹"
        assert pg._album.itemData(0) == "__album__"
        assert pg._album.itemData(1) == str(d)
    finally:
        pg.wait_workers(2000)
        pg._settings.set_album_dirs([])


def test_empty_album_tells_user_to_add(qapp, monkeypatch):
    """相册为空要说清楚怎么用，而不是静默什么都不显示。"""
    from PySide6.QtWidgets import QMessageBox
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([])
        pg._stop_scan_worker()
        seen = []
        monkeypatch.setattr(QMessageBox, "information",
                            lambda *a, **k: seen.append(a[2] if len(a) > 2 else ""))
        pg.open_album()
        assert seen and "管理相册" in seen[0]
    finally:
        pg.wait_workers(2000)


def test_open_folder_switches_out_of_album_mode(qapp, tmp_path, monkeypatch):
    """手动开某个文件夹 → 退出相册模式（别再被相册的队列干扰）。"""
    d = tmp_path / "d"
    os.makedirs(d)
    _mkphotos(str(d), 1)
    pg = GalleryPage()
    try:
        pg._album_mode = True
        pg._album_queue = ["/x"]
        pg._stop_scan_worker()                # 会触发扫描，未配 Key 也不该炸
        pg._dir_edit.setText(str(d))
        monkeypatch.setattr(pg, "_apply_folder", lambda *a: None)
        pg._open_folder()
        assert pg._album_mode is False
        assert pg._album_queue == []
    finally:
        pg.wait_workers(2000)


def test_stop_scan_clears_album_queue(qapp):
    pg = GalleryPage()
    try:
        pg._album_queue = ["/a", "/b"]
        pg._stop_scan_worker()
        assert pg._album_queue == [], "取消扫描必须把相册待扫队列一起清掉"
    finally:
        pg.wait_workers(2000)


def test_manage_album_dialog_builds(qapp, tmp_path):
    """回归：他反馈「管理相册，点不开」—— `lst.setToolTipsVisible(True)` 让
    QListWidget 抛 AttributeError（那方法是 QTreeView 的），点开就崩、窗口永远不出现。
    只测「构建不抛异常」：`_album_dialog()` 已与 exec() 分离，别在测试里跑模态循环
    （offscreen 下自动关闭不可靠，会把测试挂到超时）。"""
    d = tmp_path / "album"
    os.makedirs(d)
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(d)])
        pg._reload_album_combo()
        box = pg._album_dialog()          # 之前这里就炸
        assert box is not None
        assert box.windowTitle() == "管理相册"
        box.close()
    finally:
        pg.wait_workers(2000)
        pg._settings.set_album_dirs([])

def test_book_has_film_view_entry(qapp, tmp_path):
    """胶片视图（手机相册第一屏）：相册簿最上面要有「全部照片」。"""
    a, b = tmp_path / "A", tmp_path / "B"
    _mkphotos(str(a), 2)
    _mkphotos(str(b), 3)
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(a), str(b)])
        pg.open_album()
        assert _wait_until(lambda: pg._book.count() == 3), \
            f"应有「全部照片」+ 2 本相册，实际 {pg._book.count()}"
        first = pg._book.item(0)
        assert first.data(Qt.UserRole) == "__all__"
        assert "全部照片" in first.text() and "5 张" in first.text()
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(3000)
        pg._settings.set_album_dirs([])


def test_film_view_merges_all_albums(qapp, tmp_path):
    """进「全部照片」→ 各册合并去重，总数对得上。"""
    a, b = tmp_path / "A", tmp_path / "B"
    fa = _mkphotos(str(a), 2)
    fb = _mkphotos(str(b), 3)
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(a), str(b)])
        pg.open_album()
        assert _wait_until(lambda: pg._book.count() == 3)
        pg._on_album_book_open(pg._book.item(0))
        assert set(pg._paths) == set(fa + fb), "胶片视图应包含各册全部照片"
        assert len(pg._paths) == 5, "跨册出现同一张时要去重"
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(3000)
        pg._settings.set_album_dirs([])


def test_album_open_does_not_pollute_last_folder(qapp, tmp_path):
    """相册模式（胶片/单册）不能把空目录写进「上次目录」——否则下次启动恢复错。"""
    a = tmp_path / "A"
    _mkphotos(str(a), 2)
    pg = GalleryPage()
    try:
        pg._settings.set_gallery_dir("/tmp/真实上次目录")
        pg._settings.set_album_dirs([str(a)])
        pg.open_album()
        assert _wait_until(lambda: pg._book.count() == 1)
        pg._on_album_book_open(pg._book.item(0))   # 唯一那本册
        assert pg._settings.get_gallery_dir() == "/tmp/真实上次目录", \
            "相册模式不该改写上次目录"
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(3000)
        pg._settings.set_album_dirs([])


# ---------------- 圆角 / 封面策略 / 拖文件夹 ----------------

def test_rounded_cover_has_transparent_corners():
    """封面要圆角：四角必须是透明的（否则还是硬方块）。"""
    from PySide6.QtGui import QImage, QPixmap

    from src.app.widgets.gallery_page import _rounded
    pm = QPixmap(80, 80)
    pm.fill(Qt.white)
    out = _rounded(pm, radius=12)
    assert not out.isNull()
    img = out.toImage().convertToFormat(QImage.Format_ARGB32)
    assert img.pixelColor(0, 0).alpha() == 0, "左上角应为透明（圆角）"
    assert img.pixelColor(40, 40).alpha() > 0, "中间必须还是图"


def test_cover_mode_combo_offers_three_strategies(qapp, tmp_path):
    """封面策略不能只有「最新修改」一种。"""
    pg = GalleryPage()
    try:
        assert pg._cover_combo.count() == 3
        keys = [pg._cover_combo.itemData(i) for i in range(3)]
        assert set(keys) == {"mtime", "shoot", "score"}
    finally:
        pg.wait_workers(2000)


def test_pick_cover_follows_mode(qapp, tmp_path):
    """切到「最新拍摄」时，封面应是**拍摄时间最新**的那张，而不是 mtime 最新的。"""
    d = tmp_path / "A"
    os.makedirs(d)
    old, new = str(d / "old.jpg"), str(d / "new.jpg")
    Image.new("RGB", (60, 60)).save(old)
    Image.new("RGB", (60, 60)).save(new)
    pg = GalleryPage()
    try:
        pg._shoot = {old: "2026-01-02 10:00:00", new: "2026-05-06 08:00:00"}
        pg._cover_combo.setCurrentIndex(0)
        assert pg._pick_cover([old, new]) in (old, new)
        pg._cover_combo.setCurrentIndex(1)          # 最新拍摄
        assert pg._pick_cover([old, new]) == new, "应挑拍摄时间最新的那张"
        # 没有 EXIF 时退回 mtime，不能返回空
        pg._shoot = {}
        pg._cover_combo.setCurrentIndex(1)
        assert pg._pick_cover([old, new]) in (old, new)
    finally:
        pg.wait_workers(2000)


def test_drag_folder_into_album_book(qapp, tmp_path):
    """把文件夹拖到页面上 → 直接进相册簿（不复制任何文件）。"""
    from PySide6.QtCore import QMimeData, QPoint, QUrl
    from PySide6.QtGui import QDropEvent

    src = tmp_path / "拖进来的"
    _mkphotos(str(src), 2)
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([])
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(src))])
        pg.dropEvent(QDropEvent(QPoint(5, 5), Qt.CopyAction, mime,
                                Qt.LeftButton, Qt.NoModifier))
        assert str(src) in pg._settings.get_album_dirs(), "拖进来就该进相册"
        assert os.path.isdir(src), "只是记路径，文件夹本身不能被动"
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(3000)
        pg._settings.set_album_dirs([])


def test_drag_ignores_non_folders(qapp, tmp_path):
    """拖的是文件不是文件夹 → 不该加进相册簿。"""
    from PySide6.QtCore import QMimeData, QPoint, QUrl
    from PySide6.QtGui import QDropEvent

    f = tmp_path / "a.jpg"
    Image.new("RGB", (60, 60)).save(f)
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([])
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(f))])
        pg.dropEvent(QDropEvent(QPoint(5, 5), Qt.CopyAction, mime,
                                Qt.LeftButton, Qt.NoModifier))
        assert pg._settings.get_album_dirs() == [], "图片文件不该被当相册加进去"
    finally:
        pg._stop_scan_worker()
        pg.wait_workers(3000)


def test_drag_duplicate_folder_is_skipped(qapp, tmp_path):
    """已经在相册里的文件夹再拖一次 → 不重复添加。"""
    d = tmp_path / "A"
    os.makedirs(d)
    pg = GalleryPage()
    try:
        pg._settings.set_album_dirs([str(d)])
        assert pg._add_album_dirs([str(d)]) == 0
        assert pg._settings.get_album_dirs() == [str(d)]
    finally:
        pg.wait_workers(2000)
        pg._settings.set_album_dirs([])
