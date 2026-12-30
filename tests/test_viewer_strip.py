# -*- coding: utf-8 -*-
"""大图 vs 底部缩略图条一一对应（回归保护）。

对应 2026-12-19 用户反馈「大图和底部的小缩略图对应不上」：IconMode 默认换行，
52 张图被排成两行，而缩略图条高度只有一行的 74px、垂直滚动条又是关的 ——
当前张的图标落到隐藏行，高亮就贴到了别的小图上。强制单行 + 横向滚动解决。
"""
import os
import time

import pytest
from PySide6.QtCore import Qt

from src.app.widgets.gallery_page import _GalleryViewer

PySide6 = pytest.importorskip("PySide6")


@pytest.fixture
def viewer(qapp, tmp_path):
    from PIL import Image
    paths = []
    for i in range(40):
        p = str(tmp_path / f"p{i:02d}.jpg")
        Image.new("RGB", (60, 40), (20 + i * 5, 60, 100)).save(p, quality=80)
        paths.append(p)
    v = _GalleryViewer(paths, paths[34], {})
    v.resize(900, 700)
    v.show()
    yield v, paths
    v.close()
    t0 = time.time()
    while v._strip_loader is not None and time.time() - t0 < 3:
        qapp.processEvents()
        time.sleep(0.01)


def test_strip_is_one_row_and_current_thumb_visible(viewer, qapp):
    v, paths = viewer
    for _ in range(20):
        qapp.processEvents()
        time.sleep(0.01)
    s = v._strip
    assert s.isWrapping() is False, "缩略图条必须单行，不能换行"
    assert s.verticalScrollBar().maximum() == 0, "不该有垂直滚动（隐藏行）"
    assert s.horizontalScrollBar().maximum() > 0, "单行超出视口应横向滚动"
    assert s.currentRow() == 34
    assert s.currentItem().data(Qt.UserRole) == v._current_path() == paths[34]
    vp = s.viewport().rect()
    assert s.visualRect(s.model().index(34, 0)).intersects(vp), "当前张的小图必须可见"


def test_click_strip_switches_big_image(viewer):
    v, paths = viewer
    v._on_strip_click(v._strip.item(10))
    assert v._current_path() == paths[10]
    assert os.path.basename(paths[10]) in v._title.text()
    assert v._strip.currentRow() == 10
