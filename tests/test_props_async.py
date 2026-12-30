"""属性读取必须后台化（回归：主线程读 EXIF 会卡切图 / 卡属性对话框）。

RAW 走 exifread + rawpy 读文件头，单张约 0.3–1.2 秒；查看器切图与属性对话框多选
原来都在主线程读。现在统一走 `PropsLoader`：先出占位，后台读完回填。
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time

from PIL import Image

from src.app.workers.cull_workers import PropsLoader
from src.app.widgets.photo_properties_dialog import PhotoPropertiesDialog


def _mk(path, size=(64, 48)):
    Image.new("RGB", size, (20, 30, 40)).save(path)
    return path


def _pump(qapp, cond, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_props_loader_emits_rows_and_dims(qapp, tmp_path):
    p = _mk(str(tmp_path / "a.jpg"))
    got = {}
    w = PropsLoader([p], token=7)
    w.ready.connect(lambda tk, idx, rows, dims:
                    got.update(token=tk, idx=idx, rows=rows, dims=dims))
    w.start()
    assert w.wait(20000)
    qapp.processEvents()
    assert got["token"] == 7 and got["idx"] == 0
    assert got["dims"] == (64, 48)
    keys = {k for k, _ in got["rows"]}
    assert {"文件名", "格式", "尺寸"} <= keys


def test_dialog_single_does_not_block_and_fills_later(qapp, monkeypatch, tmp_path):
    from src.core import image_io

    p = _mk(str(tmp_path / "s.jpg"))
    real_exif = image_io.extract_exif
    real_props = image_io.photo_properties
    calls = []

    def slow_exif(path):
        calls.append(path)
        time.sleep(0.15)          # 模拟 RAW 读 EXIF 的耗时
        return real_exif(path)

    monkeypatch.setattr(image_io, "extract_exif", slow_exif)
    monkeypatch.setattr(image_io, "photo_properties",
                        lambda path, meta=None: real_props(path, meta=meta))

    t0 = time.time()
    dlg = PhotoPropertiesDialog([p])
    elapsed = time.time() - t0
    try:
        assert elapsed < 0.2, f"打开属性对话框不应等 EXIF（实际 {elapsed:.2f}s）"
        assert dlg._single_table.item(0, 0).text() == "读取中…"
        assert _pump(qapp, lambda: dlg._single_table.rowCount() > 1), "属性应回填"
        assert dlg._rows, "读完后 _rows 要更新（复制全部要用）"
        assert any(k == "尺寸" for k, _ in dlg._rows)
        assert calls == [p]
    finally:
        dlg.close()
        dlg.deleteLater()


def test_dialog_multi_fills_rows_and_summary(qapp, tmp_path):
    paths = [_mk(str(tmp_path / f"m{i}.jpg"), size=(32 + i, 24)) for i in range(3)]
    dlg = PhotoPropertiesDialog(paths)
    try:
        assert dlg._file_table.rowCount() == 3
        assert _pump(qapp, lambda: all(
            dlg._file_table.item(r, 1).text() != "读取中…" for r in range(3)))
        for r in range(3):
            assert "×" in dlg._file_table.item(r, 1).text(), "尺寸列应已回填"
        keys = {k for k, _ in dlg._rows}
        assert {"张数", "合计大小"} <= keys
        assert dlg._sum_table.rowCount() == len(dlg._rows)
    finally:
        dlg.close()
        dlg.deleteLater()


def test_viewer_side_panel_waits_for_props(qapp, tmp_path):
    """查看器切图不再主线程读 EXIF：侧栏先出「属性读取中…」，后台回填尺寸。"""
    from src.app.widgets.gallery_page import _GalleryViewer

    p = _mk(str(tmp_path / "v.jpg"), size=(80, 60))
    dlg = _GalleryViewer([p], p, {})
    try:
        assert _pump(qapp, lambda: dlg._orig_dims.get(p) == (80, 60)), \
            "原始尺寸应由后台线程回填"
        assert "属性读取中…" not in dlg._side.text()
        assert "尺寸" in dlg._side.text()
    finally:
        dlg.close()
        dlg.deleteLater()