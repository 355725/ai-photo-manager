# -*- coding: utf-8 -*-
"""★ 收藏导出：真文件复制（原图 / 手机尺寸）+ 收藏清单来源。

对应用户需求「筛选出收藏的照片 → 保存到手机」：导出的是真文件，
而不是 virtual_albums.json 里只记路径的虚拟册。
"""
import os
import shutil

import pytest
from PIL import Image

from src.core import photo_marks
from src.core.export.favorites import export_favorites


def _make_jpg(path, size=(4000, 3000), orientation=None, color=(120, 90, 60)):
    im = Image.new("RGB", size, color)
    kw = {}
    if orientation:
        exif = Image.Exif()
        exif[0x0112] = orientation
        kw["exif"] = exif.tobytes()
    im.save(path, quality=92, **kw)
    return path


def test_export_original_copies_bytes_and_keeps_name(tmp_path):
    src = _make_jpg(str(tmp_path / "A.JPG"))
    out = tmp_path / "out"
    done, failed = export_favorites([src], str(out), mode="original")
    assert failed == []
    assert len(done) == 1
    assert os.path.getsize(done[0][1]) == os.path.getsize(src)
    with Image.open(done[0][1]) as im:
        assert im.size == (4000, 3000)


def test_export_phone_resizes_and_clears_orientation(tmp_path):
    src = _make_jpg(str(tmp_path / "B.JPG"), size=(8000, 6000), orientation=8)
    out = tmp_path / "out"
    done, failed = export_favorites([src], str(out), mode="phone")
    assert failed == []
    with Image.open(done[0][1]) as im:
        assert max(im.size) == 4000
        assert im.getexif().get(274) in (None, 1), "手机尺寸图不该带旧方向标记"


def test_export_never_overwrites_existing_file(tmp_path):
    src = _make_jpg(str(tmp_path / "C.JPG"), color=(10, 20, 30))
    out = tmp_path / "out"
    out.mkdir()
    shutil.copy2(src, str(out / "C.JPG"))          # 目标已有同名文件
    done, failed = export_favorites([src], str(out), mode="original")
    assert failed == [] and len(done) == 1
    assert os.path.basename(done[0][1]) == "C_1.JPG"
    with Image.open(str(out / "C_1.JPG")) as im:
        assert im.getpixel((0, 0)) == (10, 20, 30)


def test_export_reports_missing_files(tmp_path):
    done, failed = export_favorites([str(tmp_path / "nope.jpg")], str(tmp_path / "out"))
    assert done == [] and len(failed) == 1


def test_favorite_paths_only_existing_and_fav(tmp_path):
    store = tmp_path / "photo_marks.json"
    photo_marks._store_path = lambda: str(store)
    photo_marks.reset_cache_for_tests()
    a = _make_jpg(str(tmp_path / "a.jpg"), size=(40, 30))
    b = _make_jpg(str(tmp_path / "b.jpg"), size=(40, 30))
    gone = str(tmp_path / "gone.jpg")
    _make_jpg(gone, size=(40, 30))
    photo_marks.set_fav(a, True)
    photo_marks.set_fav(b, False)
    photo_marks.set_fav(gone, True)
    os.remove(gone)
    got = photo_marks.favorite_paths()
    assert got == [a]
    photo_marks.reset_cache_for_tests()


def test_exported_mark_and_filter(tmp_path):
    """导出成功后打「已导出」标记；筛选能筛出，peek 只读不落空记录。"""
    store = tmp_path / "photo_marks.json"
    photo_marks._store_path = lambda: str(store)
    photo_marks.reset_cache_for_tests()
    a = _make_jpg(str(tmp_path / "a.jpg"), size=(40, 30))
    b = _make_jpg(str(tmp_path / "b.jpg"), size=(40, 30))
    n = photo_marks.export_many([a, a, b])
    assert n == 2
    assert photo_marks.peek(a)["exported"] is True
    assert photo_marks.peek(b)["exported"] is True
    assert photo_marks.export_many([a]) == 0        # 幂等
    photo_marks.set_exported(b, False)
    assert photo_marks.peek(b)["exported"] is False
    # 磁盘持久化
    import json
    data = json.load(open(store, encoding="utf-8"))
    assert data[a]["exported"] is True
    photo_marks.reset_cache_for_tests()


def test_exported_filter_constant_and_badge(qapp):
    """筛选常量与角标参数接通（不渲染，检查签名与默认行为）。"""
    from src.app.widgets.gallery_page import FILTER_EXPORTED, _draw_badges
    assert FILTER_EXPORTED == "exported"
    # 多一个 exported 关键字参数，默认 False 不影响旧调用
    import inspect
    sig = inspect.signature(_draw_badges)
    assert "exported" in sig.parameters
    assert sig.parameters["exported"].default is False


def test_export_phone_jpeg_data_not_in_png_name(tmp_path):
    """手机尺寸对 .png 源：输出必须改成 .jpg 后缀（JPEG 数据别写进 .png 文件名）。"""
    png = _make_jpg(str(tmp_path / "C.PNG"), size=(3000, 2000))
    done, failed = export_favorites([png], str(tmp_path / "out"), mode="phone")
    assert failed == []
    dst = done[0][1]
    assert dst.lower().endswith(".jpg")
    with Image.open(dst) as im:
        assert im.format == "JPEG"


def test_export_marks_follow_source_even_when_target_renamed(tmp_path):
    """目标已有同名文件 → 导出为 _1 后缀；调用方仍能拿到正确的源路径对。"""
    src = _make_jpg(str(tmp_path / "A.JPG"), color=(9, 9, 9))
    out = tmp_path / "out"
    out.mkdir()
    Image.new("RGB", (10, 10), (0, 0, 0)).save(out / "A.JPG", quality=90)
    done, failed = export_favorites([src], str(out), mode="original")
    assert failed == []
    assert done == [(src, str(out / "A_1.JPG"))]


def test_exported_filter_shows_marked_photos(qapp, monkeypatch, tmp_path):
    """筛选=已导出 时只显示打过标记的照片（GalleryPage._visible_paths）。"""
    from src.app.widgets.gallery_page import GalleryPage, FILTER_EXPORTED
    store = tmp_path / "photo_marks.json"
    photo_marks._store_path = lambda: str(store)
    photo_marks.reset_cache_for_tests()
    a = _make_jpg(str(tmp_path / "a.jpg"), size=(40, 30))
    b = _make_jpg(str(tmp_path / "b.jpg"), size=(40, 30))
    monkeypatch.setattr(GalleryPage, "_start_thumb_loader", lambda self, p, t: None)
    page = GalleryPage()
    try:
        page._paths = [a, b]
        photo_marks.set_exported(a, True)
        page._filter.setCurrentIndex(page._filter.findData(FILTER_EXPORTED))
        assert page._visible_paths() == [a]
        page._filter.setCurrentIndex(0)
        assert sorted(page._visible_paths()) == sorted([a, b])
        page.wait_workers()          # 切筛选触发的后台线程排干，防 QThread 销毁警告
    finally:
        photo_marks.reset_cache_for_tests()


def test_export_phone_size_cap_falls_back(tmp_path):
    """纯噪点最难压缩：q95 若超 10MB 必须逐档降画质兜底，最终不超上限。"""
    import numpy as np
    rng = np.random.default_rng(7)
    arr = rng.integers(0, 256, size=(6000, 4500, 3), dtype=np.uint8)
    src = str(tmp_path / "noise.jpg")
    Image.fromarray(arr).save(src, quality=92)
    out = tmp_path / "out"
    done, failed = export_favorites([src], str(out), mode="phone")
    assert failed == []
    assert im_size(done[0][1]) == 4000
    assert os.path.getsize(done[0][1]) <= 10 * 1024 * 1024


def im_size(path):
    with Image.open(path) as im:
        return max(im.size)
