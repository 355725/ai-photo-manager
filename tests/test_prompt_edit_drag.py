# -*- coding: utf-8 -*-
"""提示词修图页的「拖拽 + 缩略图预览」测试（2026-10-08 新增）。

需求：不必先去图库选片，**直接把照片拖到页面**就能识别，还要能看到缩略图、
双击能放大预览。

要点：
- 过滤：非图片扩展名（.txt/.heic 等）必须被挡掉；
- 去重：同一张拖两次只算一张（否则「N 张 = N 次调用」的计费提示会虚高）；
- 缩略图：后台线程生成（主线程解码 10~16MB 原图会卡界面），完成前不崩；
- 预览：双击能打开预览窗；预览失败要显示提示而不是抛异常。
全部打桩/临时图，不联网、不花钱。
"""
import os

import pytest
from PIL import Image
from PySide6.QtCore import QEvent, QEventLoop, QMimeData, QPoint, Qt, QTimer, QUrl
from PySide6.QtGui import QDropEvent, QKeyEvent

from src.app.widgets.prompt_edit_page import PromptEditPage, _PreviewDialog
from src.config.settings import SettingsManager


@pytest.fixture
def page(qapp):
    pg = PromptEditPage(SettingsManager())
    yield pg
    pg.stop_worker()


@pytest.fixture
def jpg(tmp_path):
    p = tmp_path / "a.jpg"
    Image.new("RGB", (900, 600), (120, 90, 70)).save(p, quality=90)
    return str(p)


@pytest.fixture
def png(tmp_path):
    p = tmp_path / "b.png"
    Image.new("RGB", (500, 500), (60, 140, 200)).save(p, quality=90)
    return str(p)


def _drop(page, paths):
    """构造真实的 QDropEvent 走 dropEvent（而不是直接调 _add_paths）。"""
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
    ev = QDropEvent(QPoint(10, 10), Qt.CopyAction, mime,
                    Qt.LeftButton, Qt.NoModifier)
    page.dropEvent(ev)


def _wait_thumbs(page, ms: int = 8000) -> None:
    """等后台缩略图线程跑完（它的信号要靠主事件循环转发）。"""
    w = page._thumb_worker
    if w is None:
        return
    loop = QEventLoop()
    w.finished.connect(loop.quit)
    QTimer.singleShot(ms, loop.quit)      # 兜底，别把测试挂死
    loop.exec()


# ---------------- 拖拽 ----------------

def test_drop_adds_photos(page, jpg, png):
    _drop(page, [jpg, png])
    assert len(page._paths) == 2
    assert page._thumbs.count() == 2, "每张照片都要有缩略图占位"


def test_drop_filters_non_images(page, jpg, tmp_path):
    junk = tmp_path / "note.txt"
    junk.write_text("not an image")
    pdf = tmp_path / "b.pdf"
    pdf.write_bytes(b"%PDF")
    _drop(page, [str(junk), str(pdf), jpg])
    assert len(page._paths) == 1, "只该收图片"


def test_drop_accepts_camera_raw(page, tmp_path):
    """相机 RAW（富士 .raf 等）必须能拖进来 —— 他就是用富士机，
    之前这里只认 IMAGE_EXTS，把 .raf 悄悄挡掉了。"""
    from src.utils.file_utils import is_photo_file
    raf = tmp_path / "shot.RAF"
    raf.write_bytes(b"FUJIFILMCCD-RAW ....")      # 只需扩展名命中白名单
    nef = tmp_path / "other.nef"
    nef.write_bytes(b"II*\x00")
    assert is_photo_file(str(raf)), "白名单应含 .raf"
    _drop(page, [str(raf), str(nef)])
    assert len(page._paths) == 2, "RAW 也该被收下"


def test_drop_dedupes_same_file(page, jpg):
    """同一张拖两次只算一张——否则计费提示会虚高。"""
    _drop(page, [jpg])
    _drop(page, [jpg])
    assert len(page._paths) == 1
    assert page._thumbs.count() == 1


def test_drop_accepts_and_ignores_batches(page, jpg, tmp_path):
    junk = tmp_path / "b.pdf"
    junk.write_bytes(b"%PDF")
    _drop(page, [str(junk)])
    assert page._paths == [], "全是无效文件时不该报错、也不该添加"


def test_paths_are_absolute(page, jpg):
    _drop(page, [jpg])
    assert page._paths[0] == os.path.abspath(jpg)


# ---------------- 缩略图 / 预览 ----------------

def test_thumb_worker_fills_icons(page, jpg):
    """后台线程跑完后图标要真的填上（不是空白占位）。"""
    _drop(page, [jpg])
    _wait_thumbs(page)
    item = page._thumbs.item(0)
    assert not item.icon().isNull(), "缩略图应已生成"
    assert item.data(Qt.UserRole) == os.path.abspath(jpg), "完整路径要存在 item 里"


def test_preview_dialog_loads_image(page, jpg):
    dlg = _PreviewDialog(jpg, page)
    dlg._load()                            # 同步跑一次，免依赖事件循环
    assert dlg._label.pixmap() is not None
    assert not dlg._label.pixmap().isNull(), "预览应显示出图像"
    dlg.close()


def test_preview_dialog_reports_bad_file(page, tmp_path):
    bad = tmp_path / "broken.jpg"
    bad.write_bytes(b"not really a jpeg")
    dlg = _PreviewDialog(str(bad), page)
    dlg._load()                            # 不能抛异常
    assert "无法预览" in dlg._label.text()
    dlg.close()


def test_bad_file_gets_visible_warning(page, tmp_path):
    """坏 RAW（缺 rawpy / 损坏）不能只留一片空白缩略图 —— 必须标出来。"""
    bad = tmp_path / "broken.RAF"
    bad.write_bytes(b"FUJIFILMCCD-RAW" + b"\x00" * 200)
    _drop(page, [str(bad)])
    _wait_thumbs(page)
    item = page._thumbs.item(0)
    assert "⚠" in item.text(), f"坏文件应有标记，实际：{item.text()}"
    assert "无法生成缩略图" in item.toolTip()
    page.stop_worker()


def test_clear_removes_everything(page, jpg, png):
    _drop(page, [jpg, png])
    page._clear_paths()
    assert page._paths == []
    assert page._thumbs.count() == 0
    assert "尚未选择" in page._src_label.text()


def test_key_delete_removes_selected_thumb(page, jpg, png):
    _drop(page, [jpg, png])
    page._thumbs.item(0).setSelected(True)
    page.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
    assert len(page._paths) == 1, "Delete 应移除选中的那张"
    page.stop_worker()
