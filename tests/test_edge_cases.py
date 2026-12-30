# -*- coding: utf-8 -*-
"""边界输入与压力回归：空目录、损坏图片、特殊字符路径、连续切页/收放。"""
import os
from PIL import Image
import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication


@pytest.fixture(autouse=True)
def _restore_app_stylesheet(qapp):
    """这些测试会装全局 QSS，结束时必须还原，否则 QSS 的 min-height
    会覆盖后续测试中 widget.setMinimumHeight(...) 的断言。"""
    old = qapp.styleSheet()
    yield
    qapp.setStyleSheet(old)

from src.app.widgets.gallery_page import _GalleryViewer, _rotate_file
from src.core.export.favorites import export_favorites
from src.core import photo_marks


def test_empty_and_corrupt_dir(qapp, tmp_path):
    from src.app.main_window import MainWindow
    from src.app.styles.theme import apply_palette, load_stylesheet
    apply_palette(qapp); qapp.setStyleSheet(load_stylesheet())
    w = MainWindow(); w.resize(1100, 720); w.show(); qapp.processEvents()
    empty = tmp_path / "empty"; empty.mkdir()
    w._gallery._apply_folder(str(empty), [], persist=False)
    qapp.processEvents()
    assert "没有找到" in w._gallery._status.text()
    bad = tmp_path / "bad"; bad.mkdir()
    (bad / "broken.jpg").write_bytes(b"not a jpeg at all")
    (bad / "好 照片 #1.jpg").write_bytes(b"also broken")
    w._gallery._apply_folder(str(bad), [str(bad / "broken.jpg"), str(bad / "好 照片 #1.jpg")], persist=False)
    qapp.processEvents()
    w._gallery.wait_workers(3000)
    w.close(); qapp.processEvents()


def test_rotate_bad_inputs(qapp, tmp_path):
    assert _rotate_file(str(tmp_path / "missing.jpg"), True) != ""
    bad = tmp_path / "broken.jpg"; bad.write_bytes(b"garbage")
    assert _rotate_file(str(bad), True) != ""
    noext = tmp_path / "noext"; noext.write_bytes(b"garbage")
    assert _rotate_file(str(noext), True) != ""
    good = tmp_path / "中文 名 #1.jpg"
    Image.new("RGB", (120, 80), (10, 20, 30)).save(str(good))
    assert _rotate_file(str(good), True) == ""
    assert Image.open(good).size == (80, 120)


def test_export_favorites_bad_dir(qapp, tmp_path):
    src = tmp_path / "a.jpg"
    Image.new("RGB", (120, 80), (10, 20, 30)).save(str(src))
    photo_marks.set_fav(str(src), True)
    missing = tmp_path / "no" / "such" / "dir"
    done, failed = export_favorites([str(src)], str(missing), mode="phone")
    assert len(done) + len(failed) == 1
    photo_marks.set_fav(str(src), False)


def test_viewer_empty_and_repeated_toggles(qapp, tmp_path):
    v = _GalleryViewer([], "", {})
    v.show(); qapp.processEvents(); v.close(); qapp.processEvents()
    p = str(tmp_path / "a.jpg")
    Image.new("RGB", (200, 100), (20, 40, 60)).save(p)
    v = _GalleryViewer([p], p, {})
    v.resize(800, 600); v.show(); qapp.processEvents()
    for _ in range(5):
        v._go_prev(); v._go_next(); v._show_fit(); v._show_100()
        qapp.processEvents()
    v.close(); qapp.processEvents()


def test_settings_sections_and_popups_stress(qapp):
    from src.app.main_window import MainWindow
    from src.app.styles.theme import apply_palette, load_stylesheet
    apply_palette(qapp); qapp.setStyleSheet(load_stylesheet())
    w = MainWindow(); w.resize(900, 600); w.show(); qapp.processEvents()
    for _ in range(3):
        for collapsed in (True, False):
            if getattr(w, "_sidebar_collapsed", False) != collapsed:
                w._toggle_collapse(); qapp.processEvents()
        w._goto_settings(); qapp.processEvents()
        sp = w._settings_page
        for i in range(sp._cats.count()):
            if sp._cats.item(i).flags() == 0:
                continue
            sp._cats.setCurrentRow(i); qapp.processEvents()
        for row in (1, 2, 3, 5, 6, 7, 8):
            w._nav.setCurrentRow(row); qapp.processEvents()
    w.close(); qapp.processEvents()
