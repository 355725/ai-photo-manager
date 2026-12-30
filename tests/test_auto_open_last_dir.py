"""启动自动打开上一次浏览的文件夹（GalleryPage.__init__ 的 singleShot 自动载入）。

- 设置里记录的上次目录存在 → 构造后自动开始后台扫描并载入；
- 目录已失效（SD 卡未插等）→ 不自动开，输入框回落候选目录，等用户手动选。
"""
import time

from PIL import Image

from src.app.widgets.gallery_page import GalleryPage
from src.config.settings import SettingsManager


def _make_jpg(path, size=(60, 40), color=(30, 90, 120)):
    Image.new("RGB", size, color).save(path, quality=85)
    return str(path)


def _wait_scan_done(qapp, page, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        qapp.processEvents()
        w = getattr(page, "_scan_worker", None)
        if w is None or w.isFinished():
            return True
        time.sleep(0.01)
    return False


def test_auto_open_last_folder_on_start(qapp, monkeypatch, tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    paths = [_make_jpg(folder / f"p{i}.jpg") for i in range(3)]
    SettingsManager().set_gallery_dir(str(folder))
    monkeypatch.setattr(GalleryPage, "_start_thumb_loader", lambda self, p, t: None)
    page = GalleryPage()
    try:
        qapp.processEvents()
        assert _wait_scan_done(qapp, page)
        assert page._root == str(folder)
        assert sorted(page._paths) == sorted(paths)
        assert page._settings.get_gallery_dir() == str(folder)
    finally:
        page._stop_scan_worker()
        page._stop_shoot_worker()
        SettingsManager().set_gallery_dir("")
        page.deleteLater()


def test_missing_last_folder_skips_auto_open(qapp, monkeypatch, tmp_path):
    SettingsManager().set_gallery_dir(str(tmp_path / "gone"))  # 不存在的目录
    monkeypatch.setattr(GalleryPage, "_start_thumb_loader", lambda self, p, t: None)
    page = GalleryPage()
    try:
        qapp.processEvents()
        assert page._root == ""
        assert page._paths == []
        assert page._scan_worker is None
    finally:
        page._stop_scan_worker()
        page._stop_shoot_worker()
        SettingsManager().set_gallery_dir("")
        page.deleteLater()
