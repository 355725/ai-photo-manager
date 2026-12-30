"""照片属性 单元测试：EXIF 提取（含 ISO/有理数回归）+ 属性渲染 + 属性对话框。"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image

from src.core.image_io import (
    extract_exif, format_bytes, normalize_exif_time, photo_properties, properties_as_text,
)


# --------------------------------------------------------------------------- #
# 字节 / 时间格式化
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("n,expected", [
    (0, "0 B"), (512, "512 B"), (1024, "1.0 KB"), (1536, "1.5 KB"),
    (1024 * 1024, "1.0 MB"), (int(3.4e9), "3.2 GB"),
])
def test_format_bytes(n, expected):
    assert format_bytes(n) == expected


@pytest.mark.parametrize("bad", [None, -1, "x", float("nan")])
def test_format_bytes_invalid(bad):
    assert format_bytes(bad) == "—"


@pytest.mark.parametrize("raw,expected", [
    ("2026:09:15 10:30:00", "2026-09-15 10:30:00"),
    ("2026:09:15 10:30:00 ", "2026-09-15 10:30:00"),
    ("2026-09-15 10:30:00", "2026-09-15 10:30:00"),
    ("其他", "其他"),
    (None, ""),
])
def test_normalize_exif_time(raw, expected):
    assert normalize_exif_time(raw) == expected


# --------------------------------------------------------------------------- #
# EXIF 提取：ISO 与有理数（回归）
# --------------------------------------------------------------------------- #
def _jpeg_with_exif(path):
    """写一张带完整 EXIF 的 JPEG：相机/镜头/ISO/光圈/快门/焦距/拍摄时间。"""
    im = Image.new("RGB", (1200, 800), (100, 110, 120))
    exif = Image.Exif()
    exif[0x010F] = "TestMake"
    exif[0x0110] = "TestModel"
    ifd = exif.get_ifd(0x8769)
    ifd[0x9003] = "2026:09:15 10:30:00"   # DateTimeOriginal
    ifd[0x829A] = (1, 250)                 # ExposureTime
    ifd[0x829D] = (28, 10)                 # FNumber
    ifd[0x8827] = 400                      # ISOSpeedRatings
    ifd[0x920A] = (50, 1)                  # FocalLength
    ifd[0xA434] = "TestLens 50mm"          # LensModel
    im.save(path, quality=90, exif=exif)
    return path


def test_extract_exif_reads_iso_and_rationals(tmp_path):
    """回归：Pillow 的 ISO 标签名是 ISOSpeedRatings（不是 ISO），
    且有理数可能以 (分子,分母) 元组出现——两者原先都会被静默丢掉。"""
    p = _jpeg_with_exif(str(tmp_path / "a.jpg"))
    meta = extract_exif(p)
    assert meta["iso"] == 400 and isinstance(meta["iso"], int)   # 不能是 "400"
    assert meta["aperture"] == pytest.approx(2.8)
    assert meta["shutter"] == pytest.approx(1 / 250)
    assert meta["focal_length"] == pytest.approx(50.0)
    assert meta["camera"] == "TestMake TestModel"
    assert meta["lens"] == "TestLens 50mm"


def test_extract_exif_without_exif_does_not_crash(tmp_path):
    p = str(tmp_path / "plain.jpg")
    Image.new("RGB", (640, 480), (10, 20, 30)).save(p)
    meta = extract_exif(p)
    assert meta["width"] == 640 and meta["height"] == 480
    assert meta["size_bytes"] > 0
    assert "iso" not in meta or meta.get("iso") in (None, "")


# --------------------------------------------------------------------------- #
# 属性渲染
# --------------------------------------------------------------------------- #
def test_photo_properties_full(tmp_path):
    p = _jpeg_with_exif(str(tmp_path / "shot.jpg"))
    rows = photo_properties(p)
    labels = [k for k, _ in rows]
    d = dict(rows)
    assert labels[0] == "文件名" and labels[-1] == "路径"
    assert d["文件名"] == "shot.jpg"
    assert d["格式"] == "JPG"
    assert d["尺寸"] == "1200 × 800（1.0 MP）"
    assert d["拍摄时间"] == "2026-09-15 10:30:00"          # 冒号日期已规整
    assert d["ISO"] == "400"
    assert d["光圈"] == "f/2.8" and d["快门"] == "1/250s" and d["焦距"] == "50mm"
    assert d["相机"] == "TestMake TestModel"
    assert "修改时间" in d
    assert d["文件大小"].endswith("KB")
    # 关键顺序：文件 → 尺寸/大小 → 时间 → 器材 → 路径
    assert labels.index("尺寸") < labels.index("文件大小") < labels.index("拍摄时间")
    assert labels.index("拍摄时间") < labels.index("相机") < labels.index("路径")


def test_photo_properties_plain_jpeg_skips_missing_fields(tmp_path):
    p = str(tmp_path / "plain.jpg")
    Image.new("RGB", (300, 200), (5, 5, 5)).save(p)
    d = dict(photo_properties(p))
    assert d["格式"] == "JPG" and "拍摄时间" not in d and "镜头" not in d
    assert d["文件大小"] != "—"


def test_photo_properties_missing_file_is_safe():
    rows = photo_properties("/definitely/not/here.jpg")
    d = dict(rows)
    assert d["文件名"] == "here.jpg"
    assert d["文件大小"] == "—"
    assert d["路径"] == "/definitely/not/here.jpg"


def test_photo_properties_uses_passed_meta_without_disk(tmp_path):
    """传入已解析的 meta 时应直接使用（批量流程避免重复读盘）。"""
    meta = {"width": 4000, "height": 3000, "size_bytes": 2 * 1024 * 1024,
            "camera": "X", "iso": 100, "datetime_taken": "2020:01:02 03:04:05"}
    d = dict(photo_properties("/tmp/whatever.nef", meta=meta))
    assert d["格式"] == "NEF"
    assert d["尺寸"] == "4000 × 3000（12.0 MP）"
    assert d["文件大小"] == "2.0 MB"
    assert d["拍摄时间"] == "2020-01-02 03:04:05"


def test_properties_as_text(tmp_path):
    p = _jpeg_with_exif(str(tmp_path / "t.jpg"))
    text = properties_as_text(p)
    assert "文件名：t.jpg" in text and "ISO：400" in text and "\n" in text


# --------------------------------------------------------------------------- #
# 属性对话框
# --------------------------------------------------------------------------- #
PySide6 = pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402

from src.app.widgets.photo_properties_dialog import PhotoPropertiesDialog  # noqa: E402


def _clipboard_text() -> str:
    from PySide6.QtGui import QGuiApplication
    return QGuiApplication.clipboard().text()


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _wait_props(qapp, cond, timeout=10.0):
    """属性改为后台读取（v1.40.76）：先出占位，读完再断言。"""
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_dialog_single(qapp, tmp_path):
    p = _jpeg_with_exif(str(tmp_path / "one.jpg"))
    dlg = PhotoPropertiesDialog([p])
    assert dlg._n == 1
    assert _wait_props(qapp, lambda: bool(dlg._rows)), "属性应由后台线程回填"
    labels = [k for k, _ in dlg._rows]
    assert "文件名" in labels and "文件大小" in labels and "ISO" in labels
    dlg._copy_all()
    assert "ISO：400" in _clipboard_text()
    dlg.close()
    dlg.deleteLater()


def test_dialog_multi_summary(qapp, tmp_path):
    paths = []
    for i in range(3):
        im = Image.new("RGB", (1000 + i, 500), (i * 40, 40, 40))
        p = str(tmp_path / f"m{i}.jpg")
        im.save(p)
        paths.append(p)
    dlg = PhotoPropertiesDialog(paths)
    assert _wait_props(qapp, lambda: len(dlg._rows) > 1 and all(
        dlg._file_table.item(r, 1).text() != "读取中…" for r in range(3)))
    d = dict(dlg._rows)
    assert d["张数"] == "3 张"
    assert d["合计大小"].endswith(("B", "KB", "MB"))
    assert dlg._file_table.rowCount() == 3
    assert dlg._file_table.columnCount() == 4
    dlg._copy_all()
    txt = _clipboard_text()
    assert "张数：3 张" in txt and "逐个文件" in txt
    dlg.close()
    dlg.deleteLater()


def test_dialog_empty_is_safe(qapp):
    dlg = PhotoPropertiesDialog([])
    assert dlg._n == 0
    dlg.deleteLater()