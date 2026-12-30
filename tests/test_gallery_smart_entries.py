# -*- coding: utf-8 -*-
"""相册簿首屏的智能分类入口：跨相册看「收藏 / 精选 / 淘汰 / 三星以上 / 已评分 / 有定位」。

复用图库已有的筛选（不另造一套判定）；点入口 = 进「全部照片」那套网格 + 套上条件。
"""
import os
import time

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QInputDialog, QListWidgetItem

from src.app.widgets.gallery_page import (
    CAT_GPS, FILTER_ALL, FILTER_EYES_CLOSED, FILTER_FAV, FILTER_GROUP, FILTER_SOLO,
    FILTER_STARS3, GalleryPage,
)
from src.core import faces, photo_marks, virtual_albums as va


def _mkphotos(folder, n):
    os.makedirs(folder, exist_ok=True)
    made = []
    for i in range(n):
        p = os.path.join(folder, f"p{i}.jpg")
        Image.new("RGB", (120, 90), (60 + i * 20, 100, 130)).save(p, quality=85)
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


def _open_one_album(page, tmp_path, n=4):
    a = str(tmp_path / "A")
    files = _mkphotos(a, n)
    page._settings.set_album_dirs([a])
    page.open_album()
    assert _wait_until(lambda: page._book.count() == 1), "一本文件夹册应渲染出来"
    return files


def test_entries_exist_with_counts_and_disabled_state(page, store, tmp_path):
    files = _open_one_album(page, tmp_path, 3)
    photo_marks.set_stars(files[0], 4)
    photo_marks.set_flag(files[1], "pick")
    page.show_album_book()          # 重画一次，刷新张数

    assert set(page._smart_btns) == {"fav", "pick", "reject", "stars3", "scored",
                                     "gps", "solo", "group", "eyes_closed", "people"}
    assert page._smart_btns["stars3"].text().endswith("1")
    assert page._smart_btns["pick"].text().endswith("1")
    assert page._smart_btns["fav"].isEnabled() is False, "一张收藏都没有 → 置灰"
    assert page._smart_btns["gps"].isEnabled() is True, \
        "有定位不预读 EXIF 张数，只要有照片就可点"


def test_empty_book_disables_all_entries(page, store):
    page.show_album_book()
    assert all(not b.isEnabled() for b in page._smart_btns.values())


def test_fav_entry_shows_only_favorites(page, store, tmp_path):
    files = _open_one_album(page, tmp_path, 4)
    photo_marks.set_fav(files[0], True)
    photo_marks.set_fav(files[2], True)

    page._smart_open("fav")
    assert page._filter.currentData() == FILTER_FAV
    assert sorted(page._paths) == sorted(files), "网格里放的是全部照片，由筛选收窄"
    assert sorted(page._visible_paths()) == sorted([files[0], files[2]])
    assert not page._back_book_btn.isHidden(), "从相册簿进来要能返回"


def test_stars_entry_shows_three_stars_and_up(page, store, tmp_path):
    files = _open_one_album(page, tmp_path, 3)
    photo_marks.set_stars(files[0], 5)
    photo_marks.set_stars(files[1], 2)

    page._smart_open("stars3")
    assert page._filter.currentData() == FILTER_STARS3
    assert page._visible_paths() == [files[0]], "2 星不该进来"


def test_gps_entry_sets_category_filter_and_clears_stars(page, store, tmp_path):
    _open_one_album(page, tmp_path, 2)
    page._filter.setCurrentIndex(page._filter.findData(FILTER_STARS3))
    page._smart_open("gps")
    assert page._cat_filter.currentData() == CAT_GPS
    assert page._filter.currentData() == FILTER_ALL, "切到「有定位」要清掉星级筛选"


def test_switching_entries_clears_previous_filter(page, store, tmp_path):
    _open_one_album(page, tmp_path, 2)
    page._smart_open("fav")
    assert page._filter.currentData() == FILTER_FAV
    page._smart_open("stars3")
    assert page._filter.currentData() == FILTER_STARS3, "换成三星以上，不叠加收藏"
    assert page._cat_filter.currentData() == "", "上一个入口的分类条件要清掉"


def test_smart_entry_without_photos_keeps_book(page, store):
    """相册簿里一张照片都没有时点入口：只提示，不炸、不跳页。"""
    page.show_album_book()
    page._smart_open("fav")
    assert page._status.text().startswith("相册簿还是空的")


# ---------------- 人脸数入口（单人 / 合影）----------------

def test_face_entries_have_no_precount(page, store, tmp_path):
    """人脸数要读盘，不预读张数——按钮只显示名字，且只要有照片就可点。"""
    _open_one_album(page, tmp_path, 2)
    assert page._smart_btns["solo"].text() == "单人"
    assert page._smart_btns["group"].text() == "合影 2+"
    assert page._smart_btns["solo"].isEnabled() is True


def test_solo_entry_filters_by_face_count(page, store, tmp_path, monkeypatch):
    files = _open_one_album(page, tmp_path, 3)
    # 直接喂缓存：避开真实 Vision 检测，测试要确定性
    monkeypatch.setattr(faces, "cached_many",
                        lambda paths: {files[0]: 1, files[1]: 2, files[2]: 0})
    page._smart_open("solo")
    assert page._filter.currentData() == FILTER_SOLO
    assert page._visible_paths() == [files[0]], "只有 1 张脸的进「单人」"


def test_group_entry_filters_two_or_more(page, store, tmp_path, monkeypatch):
    files = _open_one_album(page, tmp_path, 3)
    monkeypatch.setattr(faces, "cached_many",
                        lambda paths: {files[0]: 1, files[1]: 2, files[2]: 5})
    page._smart_open("group")
    assert page._filter.currentData() == FILTER_GROUP
    assert sorted(page._visible_paths()) == sorted([files[1], files[2]])


def test_face_filter_unknown_counts_are_not_guessed(page, store, tmp_path):
    """人脸数没测出来时（UNKNOWN=-1）不能当成有人脸，也不能当成「单人」。"""
    files = _open_one_album(page, tmp_path, 2)
    page._faces = {files[0]: faces.UNKNOWN, files[1]: 0}
    page._filter.setCurrentIndex(page._filter.findData(FILTER_SOLO))
    assert page._visible_paths() == []
    page._filter.setCurrentIndex(page._filter.findData(FILTER_GROUP))
    assert page._visible_paths() == []


# ---------------- 疑似闭眼（保守阈值，仅人工复核）----------------

def test_eyes_closed_entry_has_no_precount(page, store, tmp_path):
    _open_one_album(page, tmp_path, 2)
    assert page._smart_btns["eyes_closed"].text() == "疑似闭眼"
    assert "不会自动淘汰" in page._smart_btns["eyes_closed"].toolTip(), \
        "入口必须写明只用于复核，不自动淘汰"


def test_eyes_closed_entry_filters_only_flagged(page, store, tmp_path, monkeypatch):
    files = _open_one_album(page, tmp_path, 3)
    monkeypatch.setattr(faces, "cached_eye",
                        lambda path, mtime=None: {files[0]: 0.10,
                                                  files[1]: 0.30}.get(os.path.abspath(path)))
    page._smart_open("eyes_closed")
    assert page._filter.currentData() == FILTER_EYES_CLOSED
    assert page._visible_paths() == [files[0]], "只有低于阈值的进这个筛选"


def test_eyes_closed_unknown_is_not_flagged(page, store, tmp_path, monkeypatch):
    """没测出眼睛（None）不能当成闭眼——宁可漏，不可错。"""
    files = _open_one_album(page, tmp_path, 2)
    monkeypatch.setattr(faces, "cached_eye", lambda path, mtime=None: None)
    page._filter.setCurrentIndex(page._filter.findData(FILTER_EYES_CLOSED))
    assert page._visible_paths() == []


# ---------------- 人物（同一人聚类）----------------

def _fake_prints(page, files, monkeypatch):
    """喂特征缓存：前两张同一人、第三张另一人（避开真实 Vision）。"""
    vecs = {}
    for i, v in enumerate(([[1.0, 0.0]], [[1.0, 0.05]], [[0.0, 1.0]])):
        if i < len(files):
            vecs[files[i]] = v
    monkeypatch.setattr(faces, "cached_faceprints",
                        lambda path, mtime=None: vecs.get(os.path.abspath(path), []))


def test_people_entry_shows_person_groups(page, store, tmp_path, monkeypatch):
    files = _open_one_album(page, tmp_path, 3)
    _fake_prints(page, files, monkeypatch)
    page._smart_open("people")
    assert page._book_mode == "people", "人物是另一个列表视图"
    assert [g["count"] for g in page._people] == [2, 1], "按张数降序"
    assert page._book.count() == 2
    assert "人物 1" in page._book.item(0).text()


def test_person_item_opens_that_persons_photos(page, store, tmp_path, monkeypatch):
    files = _open_one_album(page, tmp_path, 3)
    _fake_prints(page, files, monkeypatch)
    page._smart_open("people")
    page._on_album_book_open(page._book.item(0))
    assert sorted(page._paths) == sorted(page._people[0]["paths"])
    assert page._root == "人物 1"
    assert not page._back_book_btn.isHidden(), "进入后要能返回"


def test_people_without_faces_tells_user(page, store, tmp_path, monkeypatch):
    _open_one_album(page, tmp_path, 2)
    monkeypatch.setattr(faces, "cached_faceprints", lambda path, mtime=None: [])
    page._smart_open("people")
    assert page._people == []
    assert "没有识别到人脸" in page._status.text()


def test_back_to_book_leaves_people_mode(page, store, tmp_path, monkeypatch):
    """从人物视图返回相册簿后，列表要恢复成「册」，不能还是人物。"""
    files = _open_one_album(page, tmp_path, 2)
    _fake_prints(page, files, monkeypatch)
    page._smart_open("people")
    assert page._book_mode == "people"
    page.show_album_book()
    assert page._book_mode == "albums"


def test_people_worker_path_runs_and_renders(page, store, tmp_path):
    """走真实 worker 分支：特征未缓存 → 起 FacePrintLoader → 完成后渲染。

    既有测试都把 cached_faceprints 喂成「已命中」，worker 分支其实没进过。
    这里用合成图（无人脸）：worker 应正常跑完并渲染出「没有识别到人脸」。
    """
    _open_one_album(page, tmp_path, 2)          # 不 monkeypatch 特征缓存
    page._smart_open("people")
    worker = page._people_worker
    assert worker is not None and worker.isRunning(), "特征缺失时应起后台 worker"
    assert worker.wait(30000), "worker 没跑完"
    qapp_process()
    assert page._book_mode == "people"
    assert page._people == [], "合成图没有人脸"
    assert "没有识别到人脸" in page._status.text(), f"状态栏: {page._status.text()}"


def qapp_process():
    """把队列信号投递到主线程（QThread 的 done 是队列连接）。"""
    from PySide6.QtWidgets import QApplication
    for _ in range(50):
        QApplication.processEvents()
        time.sleep(0.02)


def test_people_cover_crops_to_the_face(page, store, tmp_path, monkeypatch):
    """人物封面要裁到人脸上，不是图中心。

    造一张 200×100 的图，把「人脸」画在右上角；人脸框指向那里，
    裁出来的方块中心就该落在白色人脸区，而不是黑底。
    """
    from PySide6.QtGui import QColor, QPainter, QPixmap

    pm = QPixmap(200, 100)
    pm.fill(QColor(10, 10, 10))
    painter = QPainter(pm)
    painter.fillRect(150, 10, 30, 30, QColor(255, 255, 255))   # 「人脸」
    painter.end()

    # 归一化框（原点左下）：x=0.75,y=0.6,w=0.15,h=0.3 → 像素中心 (165, 25)
    monkeypatch.setattr(faces, "cached_face_box",
                        lambda path, mtime=None: [0.75, 0.6, 0.15, 0.3])
    item = QListWidgetItem()
    item.setData(Qt.UserRole + 1, "/tmp/any.jpg")

    crop = page._people_cover_crop(pm, item)
    assert crop is not None and crop.width() == crop.height()
    img = crop.toImage()
    mid = img.pixelColor(crop.width() // 2, crop.height() // 2)
    assert mid.red() > 200, f"方块中心应落在人脸上，实际 RGB={mid.red(),mid.green(),mid.blue()}"
    corner = img.pixelColor(1, 1)
    assert corner.red() < 60, "左上角还是黑底，说明不是中心裁剪"


def test_people_cover_falls_back_without_face_box(page, store, tmp_path, monkeypatch):
    """没有人脸框（未缓存/无人脸）→ 返回 None，由调用方回退成中心裁剪。"""
    from PySide6.QtGui import QColor, QPixmap

    pm = QPixmap(120, 80)
    pm.fill(QColor(10, 10, 10))
    monkeypatch.setattr(faces, "cached_face_box", lambda path, mtime=None: None)
    item = QListWidgetItem()
    item.setData(Qt.UserRole + 1, "/tmp/any.jpg")
    assert page._people_cover_crop(pm, item) is None


# ---------------- 给人物起名 ----------------

def test_people_list_shows_person_name(page, store, tmp_path, monkeypatch):
    files = _open_one_album(page, tmp_path, 3)
    _fake_prints(page, files, monkeypatch)
    page._smart_open("people")
    faces.set_person_name(page._people[0]["centroid"], "妈妈")
    page._render_people(page._people_paths)
    assert "妈妈" in page._book.item(0).text(), "起了名就该显示名字，而不是「人物 1」"
    assert "人物" not in page._book.item(1).text() or "人物 2" in page._book.item(1).text()


def test_person_menu_can_name_and_clear(page, store, tmp_path, monkeypatch):
    files = _open_one_album(page, tmp_path, 3)
    _fake_prints(page, files, monkeypatch)
    page._smart_open("people")
    centroid = page._people[0]["centroid"]

    monkeypatch.setattr(QInputDialog, "getText",
                        staticmethod(lambda *a, **k: ("老王", True)))
    page._name_person(0)
    assert faces.match_person_name(centroid) == "老王"
    assert "老王" in page._book.item(0).text()

    page._clear_person_name(0, "老王")
    assert faces.match_person_name(centroid) == ""
    assert "人物 1" in page._book.item(0).text()


def test_person_name_survives_recluster(page, store, tmp_path, monkeypatch):
    """起了名之后重新聚类（照片增减）也要认回来——名字是按质心记的。"""
    files = _open_one_album(page, tmp_path, 3)
    _fake_prints(page, files, monkeypatch)
    page._smart_open("people")
    monkeypatch.setattr(QInputDialog, "getText",
                        staticmethod(lambda *a, **k: ("妈妈", True)))
    page._name_person(0)

    page._render_people(page._people_paths)          # 重新聚类 + 重画
    assert "妈妈" in page._book.item(0).text()


def test_back_from_person_returns_to_people_list(page, store, tmp_path, monkeypatch):
    """从某个人的照片点「返回」应回到人物列表，而不是跳到相册簿。"""
    files = _open_one_album(page, tmp_path, 3)
    _fake_prints(page, files, monkeypatch)
    page._smart_open("people")
    page._on_album_book_open(page._book.item(0))
    assert page._back_to_people is True
    assert "返回人物" in page._back_book_btn.text(), page._back_book_btn.text()

    page._back_from_book_view()
    assert page._book_mode == "people", "应回到人物列表"
    assert page._book.count() == 2


def test_back_from_album_returns_to_album_book(page, store, tmp_path):
    """从一本文件夹册的照片点「返回」仍回到相册簿（原行为不变）。"""
    _open_one_album(page, tmp_path, 2)
    page._on_album_book_open(page._book.item(0))
    assert page._back_to_people is False
    assert "返回相册簿" in page._back_book_btn.text()
    page._back_from_book_view()
    assert page._book_mode == "albums"


def test_virtual_album_photos_visible_to_smart_entries(page, store, tmp_path):
    """只存在于自建册里的照片（所在文件夹没登记成册）也要被智能入口看见。

    「全部照片」/智能入口取的是**文件夹册 ∪ 自建册**的并集（set 去重，
    不会重复计数），否则这些照片在智能入口里等于不存在。
    """
    a = str(tmp_path / "A")
    files_a = _mkphotos(a, 1)
    b = str(tmp_path / "B")            # 这个文件夹不登记进相册簿
    files_b = _mkphotos(b, 2)
    page._settings.set_album_dirs([a])
    va.create("B 的照片")
    va.add_paths("B 的照片", files_b)

    page.open_album()
    assert _wait_until(lambda: page._book.count() == 2), "1 本文件夹册 + 1 本自建册"
    assert sorted(page._all_book_paths()) == sorted(files_a + files_b)

    photo_marks.set_fav(files_b[0], True)
    page._smart_open("fav")
    assert page._visible_paths() == [files_b[0]], \
        "自建册里的收藏照片也要能被「收藏」入口看到"


def test_book_paths_dedupe_when_album_is_also_a_folder(page, store, tmp_path):
    """同一张照片既在文件夹册又在自建册 → 并集里只出现一次。"""
    a = str(tmp_path / "A")
    files = _mkphotos(a, 2)
    page._settings.set_album_dirs([a])
    va.create("挑几张")
    va.add_paths("挑几张", files)
    page.open_album()
    assert _wait_until(lambda: page._book.count() == 2)
    assert sorted(page._all_book_paths()) == sorted(files), "去重后不该翻倍"
