# -*- coding: utf-8 -*-
"""旋转持久化：大图里旋转 → 写回磁盘 → 退出/重启后仍是旋转后的方向。

对应 2026-12-19 用户反馈「我要旋转，而且旋转后会自动保存，退出大图、软件，
再次打开还是旋转后的方向」。修前的两个坑：
1. 解码不看 EXIF 方向 → 相机竖拍（Orientation 6/8）在界面里是横躺的；
2. 旋转只转像素、原样带回旧 EXIF 方向 → 其他软件（预览/相册）按旧标记再转一次，
   看起来「没保存 / 又转回去了」。
"""
import os
import time
from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from src.app.widgets.gallery_page import GalleryPage, _GalleryViewer, _rotate_file
from src.core.culling.thumb_cache import ThumbCache
from src.core.image_io import extract_exif, load_image, make_thumbnail

PySide6 = pytest.importorskip("PySide6")


def _quadrants(w=40, h=20):
    """四象限着色：左上红 / 右上绿 / 左下蓝 / 右下黄 —— 用来断言旋转方向。"""
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(h):
        for x in range(w):
            if y < h // 2:
                px[x, y] = (255, 0, 0) if x < w // 2 else (0, 255, 0)
            else:
                px[x, y] = (0, 0, 255) if x < w // 2 else (255, 255, 0)
    return im


def _write_jpeg(path, im, orientation=None):
    exif = Image.Exif()
    exif[0x010F] = "TestMake"
    exif[0x0110] = "TestModel"
    if orientation is not None:
        exif[0x0112] = orientation
    im.save(path, format="JPEG", quality=95, exif=exif.tobytes())


def _diff(a: Image.Image, b: Image.Image) -> float:
    """两张图缩到同一小尺寸后的平均像素差（容忍 JPEG 重编码误差）。"""
    size = (8, 4) if a.width >= a.height else (4, 8)
    x = np.asarray(a.convert("RGB").resize(size), dtype=int)
    y = np.asarray(b.convert("RGB").resize(size), dtype=int)
    return float(np.abs(x - y).mean())


def test_load_image_and_thumbnail_honor_exif_orientation(tmp_path):
    """竖拍（Orientation=8，像素横存）摆正后是竖图：大图/缩略图/属性尺寸一致。"""
    p = str(tmp_path / "v.jpg")
    _write_jpeg(p, _quadrants(400, 200), orientation=8)

    assert load_image(p).size == (200, 400)
    with Image.open(BytesIO(make_thumbnail(p, size=120))) as th:
        assert th.size[0] < th.size[1]
    meta = extract_exif(p)
    assert (meta["width"], meta["height"]) == (200, 400)


def test_rotate_cw_rewrites_pixels_and_keeps_exif(tmp_path):
    p = str(tmp_path / "a.jpg")
    raw = _quadrants()
    _write_jpeg(p, raw, orientation=1)

    assert _rotate_file(p, True) == ""

    with Image.open(p) as im:
        assert im.size == (20, 40)
        assert im.getexif().get(274) in (None, 1)
        assert im.getexif().get(271) == "TestMake"
        assert _diff(im, raw.transpose(Image.Transpose.ROTATE_270)) < 12


def test_rotate_on_vertical_photo_clears_stale_orientation(tmp_path):
    """Orientation=8 的竖拍：顺时针转后像素 = 原横存像素，方向标记必须清掉。"""
    p = str(tmp_path / "v.jpg")
    raw = _quadrants()
    _write_jpeg(p, raw, orientation=8)
    assert load_image(p).size == (20, 40)          # 摆正后是竖图

    assert _rotate_file(p, True) == ""

    with Image.open(p) as im:                      # 直接读像素（不再按 EXIF 转）
        assert im.size == (40, 20)
        assert im.getexif().get(274) in (None, 1), "旧方向标记没清 → 其他软件会再转一次"
        assert _diff(im, raw) < 12
    assert load_image(p).size == (40, 20)          # 重新打开仍是旋转后的方向


def test_thumbnail_cache_follows_rotation_across_restart(tmp_path):
    """旋转后缩略图跟着变（内存 + 新实例模拟重启），不会拿旧方向的缓存。"""
    p = str(tmp_path / "v.jpg")
    _write_jpeg(p, _quadrants(400, 200), orientation=8)   # 摆正后 200×400 竖图
    cache_root = tmp_path / "cache"
    cache = ThumbCache(size=120, root=cache_root)
    with Image.open(BytesIO(cache.get(p))) as th:
        assert th.size[0] < th.size[1]

    assert _rotate_file(p, True) == ""                    # 顺时针 → 横图

    with Image.open(BytesIO(cache.get(p))) as th:          # 同一缓存实例
        assert th.size[0] > th.size[1]
    cache2 = ThumbCache(size=120, root=cache_root)         # 模拟重启：新实例
    with Image.open(BytesIO(cache2.get(p))) as th:
        assert th.size[0] > th.size[1]


def _page(qapp, monkeypatch):
    monkeypatch.setattr(GalleryPage, "_start_thumb_loader", lambda self, p, t: None)
    return GalleryPage()


def test_viewer_rotate_signal_saves_and_reloads(qapp, monkeypatch, tmp_path):
    """大图旋转按钮/快捷键 → 写回文件 + 查看器重载（退出重开还是新方向）。"""
    p = str(tmp_path / "a.jpg")
    raw = _quadrants()
    _write_jpeg(p, raw, orientation=1)
    page = _page(qapp, monkeypatch)
    monkeypatch.setattr(page, "_rebuild_grid", lambda: None)

    dlg = _GalleryViewer([p], p, {})
    dlg.rotate_requested.connect(page._rotate_from_viewer)
    try:
        dlg.rotate_requested.emit(p, True)
        with Image.open(p) as im:
            assert im.size == (20, 40)
            assert _diff(im, raw.transpose(Image.Transpose.ROTATE_270)) < 12
        # 模拟退出大图 + 重启：新页面实例再读，文件就是旋转后的
        assert load_image(p).size == (20, 40)
    finally:
        dlg.close()
        t0 = time.time()
        while dlg._loader is not None and time.time() - t0 < 3:
            qapp.processEvents()
            time.sleep(0.01)
