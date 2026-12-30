# -*- coding: utf-8 -*-
"""统一标注层冒烟：★/♥/✓/色标 全部落到 photo_marks，重开（新实例）仍在。

对应 2026-10-13 的重构——星级/收藏从 SettingsManager 迁到 photo_marks，
本文件锁住「界面动作 → 唯一存储 → 重读仍在」这条链路，防止再退回双存储。
"""
import os

import pytest

from src.app.widgets.gallery_page import (
    FILTER_FAV, FILTER_STARS3, SORT_FAV, SORT_STARS, GalleryPage, _is_fav, _stars_of,
)
from src.core import photo_marks

PySide6 = pytest.importorskip("PySide6")


@pytest.fixture
def store(tmp_path):
    """标注存储指向临时 json（不碰用户真实 photo_marks.json）。"""
    f = tmp_path / "photo_marks.json"
    photo_marks._store_path = lambda: str(f)
    photo_marks.reset_cache_for_tests()
    yield str(f)
    photo_marks.reset_cache_for_tests()


def _page(qapp, monkeypatch):
    monkeypatch.setattr(GalleryPage, "_start_thumb_loader", lambda self, p, t: None)
    return GalleryPage()


def test_marks_land_in_photo_marks_and_survive_restart(qapp, monkeypatch, store, tmp_path):
    a = os.path.join(str(tmp_path), "a.jpg")
    b = os.path.join(str(tmp_path), "b.jpg")
    page = _page(qapp, monkeypatch)
    page._paths = [a, b]

    page._set_rating(a, 4)
    page._set_favorite(a, True)
    page._set_flag(a, "pick")
    page._set_color(a, "red")

    m = photo_marks.peek(a)
    assert (m["stars"], m["fav"], m["flag"], m["color"]) == (4, True, "pick", "red")

    # 重开应用 = 新建页面实例；标注仍在，且未标注的 b 不产生空条目
    page2 = _page(qapp, monkeypatch)
    page2._paths = [a, b]
    assert _stars_of(a) == 4 and _is_fav(a) is True
    assert _stars_of(b) == 0 and _is_fav(b) is False
    assert b not in photo_marks._load(), "只读不该给未标注照片落空条目"


def test_filter_and_sort_read_photo_marks(qapp, monkeypatch, store, tmp_path):
    """♥ 筛选、≥3★ 筛选、收藏优先、星级降序 都以 photo_marks 为准。"""
    a = os.path.join(str(tmp_path), "a.jpg")
    b = os.path.join(str(tmp_path), "b.jpg")
    c = os.path.join(str(tmp_path), "c.jpg")
    page = _page(qapp, monkeypatch)
    page._paths = [a, b, c]
    page._set_favorite(a, True)
    page._set_rating(b, 5)
    page._set_rating(c, 3)

    page._filter.setCurrentIndex(page._filter.findData(FILTER_FAV))
    assert page._visible_paths() == [a]
    page._filter.setCurrentIndex(page._filter.findData(FILTER_STARS3))
    assert sorted(page._visible_paths()) == sorted([b, c])
    page._filter.setCurrentIndex(0)

    page._sort.setCurrentIndex(page._sort.findData(SORT_FAV))
    assert page._visible_paths()[0] == a, "收藏优先排序：♥ 排最前"
    page._sort.setCurrentIndex(page._sort.findData(SORT_STARS))
    assert page._visible_paths() == [b, c, a], "星级降序：5★ → 3★ → 无星"


def test_clearing_marks_keeps_single_store(qapp, monkeypatch, store, tmp_path):
    """清除星级 / 取消收藏后，photo_marks 里同步归零（不再有第二份数据可残留）。"""
    a = os.path.join(str(tmp_path), "a.jpg")
    page = _page(qapp, monkeypatch)
    page._paths = [a]
    page._set_rating(a, 3)
    page._set_favorite(a, True)
    page._set_rating(a, 0)
    page._set_favorite(a, False)
    m = photo_marks.peek(a)
    assert m["stars"] == 0 and m["fav"] is False
