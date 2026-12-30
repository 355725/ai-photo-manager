"""图库「后台扫描目录」测试。

背景：`list_images()` 在大目录下会长时间阻塞——实测扫主目录 **17.8 秒**（3 万多张），
在主线程跑就是"点了没反应/假死"。这里锁住三件事：
1. `iter_images` 生成器与 `list_images` 结果**完全一致**（共用一份遍历/排除逻辑）；
2. `DirScanWorker` 能取消、结果与同步版一致；
3. 图库 `_open_folder()` **立即返回**（不在 UI 线程扫描），扫描完成后才填充网格。
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time

import pytest
from PIL import Image

from src.utils import file_utils
from src.utils.file_utils import iter_images, list_images


def _mk(path, color=(80, 80, 80)):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.new("RGB", (16, 16), color).save(path)
    return path


# --------------------------------------------------------------------------- #
# 生成器与同步版保持一致（共用实现，不许分叉）
# --------------------------------------------------------------------------- #
def test_iter_images_matches_list_images(tmp_path):
    root = str(tmp_path)
    for i in range(5):
        _mk(os.path.join(root, f"a{i}.jpg"))
    _mk(os.path.join(root, "sub", "b.jpg"))
    _mk(os.path.join(root, "sub", "deep", "c.png"))
    with open(os.path.join(root, "note.txt"), "w", encoding="utf-8") as f:
        f.write("不是图片")          # 用普通文本文件，别拿 PIL 存 .txt（会 ValueError）

    assert list(iter_images(root)) == list_images(root)
    assert len(list_images(root)) == 7


def test_iter_images_honors_exclude_dirs(tmp_path):
    """排除「输出目录」的语义必须保留（否则第二次分析会重复分析导出图）。"""
    root = str(tmp_path)
    _mk(os.path.join(root, "keep.jpg"))
    out = os.path.join(root, "已淘汰")
    _mk(os.path.join(out, "discarded.jpg"))
    _mk(os.path.join(out, "nested", "also_discarded.jpg"))

    names = {os.path.basename(p) for p in list_images(root, exclude_dirs=[out])}
    assert names == {"keep.jpg"}
    assert {os.path.basename(p) for p in iter_images(root, exclude_dirs=[out])} == names


def test_iter_images_should_stop(tmp_path):
    root = str(tmp_path)
    for i in range(10):
        _mk(os.path.join(root, f"p{i}.jpg"))
    seen = []
    for p in iter_images(root, should_stop=lambda: len(seen) >= 3):
        seen.append(p)
        if len(seen) >= 3:
            break
    assert len(seen) == 3


def test_iter_images_on_dir_called(tmp_path):
    root = str(tmp_path)
    _mk(os.path.join(root, "x.jpg"))
    _mk(os.path.join(root, "s", "y.jpg"))
    dirs = []
    list(iter_images(root, on_dir=lambda d: dirs.append(d)))
    assert len(dirs) >= 2


# --------------------------------------------------------------------------- #
# Worker
# --------------------------------------------------------------------------- #
def test_dir_scan_worker_matches_sync(tmp_path):
    from PySide6.QtWidgets import QApplication
    from src.app.workers.cull_workers import DirScanWorker

    app = QApplication.instance() or QApplication([])
    root = str(tmp_path)
    for i in range(6):
        _mk(os.path.join(root, f"w{i}.jpg"))

    got = {}
    w = DirScanWorker(root, token=7)
    w.done.connect(lambda token, paths: got.update(token=token, paths=paths))
    w.start()
    assert w.wait(20000)
    app.processEvents()      # QThread 信号是队列连接，必须有事件循环才会投递
    assert got["token"] == 7
    assert sorted(got["paths"]) == sorted(list_images(root))


def test_dir_scan_worker_can_be_cancelled(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from src.app.workers.cull_workers import DirScanWorker

    app = QApplication.instance() or QApplication([])
    root = str(tmp_path)
    for i in range(30):
        _mk(os.path.join(root, f"c{i}.jpg"))

    real = file_utils.iter_images

    def slow(folder, exclude_dirs=(), should_stop=None, on_dir=None):
        for p in real(folder, exclude_dirs):
            if should_stop and should_stop():
                return
            time.sleep(0.01)
            yield p

    monkeypatch.setattr(file_utils, "iter_images", slow)
    done, cancelled = [], []
    w = DirScanWorker(root, token=1)
    w.done.connect(lambda t, p: done.append(p))
    w.cancelled.connect(lambda t: cancelled.append(t))
    w.start()
    time.sleep(0.08)
    w.stop()
    assert w.wait(20000)
    app.processEvents()
    assert done == [] and cancelled == [1]


# --------------------------------------------------------------------------- #
# 图库：扫描不阻塞 UI
# --------------------------------------------------------------------------- #
PySide6 = pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402

from src.app.widgets.gallery_page import GalleryPage  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _page(qapp, monkeypatch):
    monkeypatch.setattr(GalleryPage, "_start_thumb_loader", lambda self, p, t: None)
    return GalleryPage()


def test_open_folder_returns_immediately_and_fills_later(qapp, monkeypatch, tmp_path):
    """核心回归：`_open_folder()` 必须立即返回（扫描在后台），完成后才填充网格。"""
    root = str(tmp_path)
    for i in range(12):
        _mk(os.path.join(root, f"g{i}.jpg"))

    real = file_utils.iter_images

    def slow(folder, exclude_dirs=(), should_stop=None, on_dir=None):
        for p in real(folder, exclude_dirs):
            if should_stop and should_stop():
                return
            time.sleep(0.02)          # 模拟大目录的慢扫描
            yield p

    monkeypatch.setattr(file_utils, "iter_images", slow)
    page = _page(qapp, monkeypatch)
    page._dir_edit.setText(root)

    t0 = time.time()
    page._open_folder()
    elapsed = time.time() - t0
    assert elapsed < 0.2, f"调用不应阻塞（实际 {elapsed:.2f}s）"
    assert page._paths == [], "扫描未完成时不应已有结果"
    assert "正在扫描" in page._status.text()

    worker = page._scan_worker
    assert worker is not None and worker.isRunning()
    assert worker.wait(30000)
    qapp.processEvents()

    assert len(page._paths) == 12
    assert len(page._row_of) == 12          # 照片数（不含日期分组头）
    assert page._open_btn.isEnabled(), "扫描结束后「打开」按钮要恢复可用"
    page.deleteLater()


def test_open_folder_progress_reported(qapp, monkeypatch, tmp_path):
    root = str(tmp_path)
    for i in range(6):
        _mk(os.path.join(root, f"p{i}.jpg"))
    page = _page(qapp, monkeypatch)
    page._dir_edit.setText(root)
    page._open_folder()
    page._scan_worker.wait(20000)
    qapp.processEvents()
    assert len(page._row_of) == 6
    page.deleteLater()


def test_open_folder_honours_discard_exclusion(qapp, monkeypatch, tmp_path):
    """图库里「已淘汰」子目录必须被排除。"""
    root = str(tmp_path)
    _mk(os.path.join(root, "keep.jpg"))
    _mk(os.path.join(root, "已淘汰", "gone.jpg"))
    page = _page(qapp, monkeypatch)
    page._dir_edit.setText(root)
    page._open_folder()
    page._scan_worker.wait(20000)
    qapp.processEvents()
    assert [os.path.basename(p) for p in page._paths] == ["keep.jpg"]
    page.deleteLater()


def test_open_folder_invalid_dir_warns_and_does_not_start_worker(qapp, monkeypatch, tmp_path):
    from src.app.widgets import gallery_page as gp
    warned = []
    monkeypatch.setattr(gp.QMessageBox, "warning",
                        staticmethod(lambda *a, **k: warned.append(a)))
    page = _page(qapp, monkeypatch)
    page._dir_edit.setText(str(tmp_path / "does-not-exist"))
    page._open_folder()
    assert warned, "无效目录应提示"
    assert page._scan_worker is None
    page.deleteLater()


# --------------------------------------------------------------------------- #
# 归档目录必须被跳过（回归：实测「自己吃自己」bug）
# --------------------------------------------------------------------------- #
def test_archive_dirs_are_skipped_by_default_name(tmp_path):
    """输出目录默认命名 AI显影_<时间戳>，必须跳过——否则下次运行会把
    上一次的归档副本当新照片重新分析（并白花一次 API 钱）。"""
    root = str(tmp_path)
    _mk(os.path.join(root, "real.jpg"))
    out = os.path.join(root, "AI显影_20260816_193332")
    _mk(os.path.join(out, "精选", "picked.jpg"))
    _mk(os.path.join(out, "废片", "bad.jpg"))
    _mk(os.path.join(out, "精选", "子目录", "nested.jpg"))

    names = {os.path.basename(p) for p in list_images(root)}
    assert names == {"real.jpg"}, names


def test_archive_dir_skipped_after_rename_via_marker(tmp_path):
    """用户把输出目录改名后，仍要靠标记文件识别出来。"""
    from src.utils.file_utils import ARCHIVE_MARKER, mark_archive

    root = str(tmp_path)
    _mk(os.path.join(root, "real.jpg"))
    renamed = os.path.join(root, "我的精选归档")
    _mk(os.path.join(renamed, "精选", "picked.jpg"))
    mark_archive(renamed)          # 归档时写入标记（不是靠目录名识别）

    assert {os.path.basename(p) for p in list_images(root)} == {"real.jpg"}

    # 去掉标记后应恢复可见 → 证明是标记在起作用，而非别的规则
    os.remove(os.path.join(renamed, ARCHIVE_MARKER))
    assert len(list_images(root)) == 2


def test_named_like_archive_but_without_marker_is_still_skipped(tmp_path):
    """AI显影_* 命名的老归档（无标记）也必须跳过。"""
    root = str(tmp_path)
    _mk(os.path.join(root, "a.jpg"))
    _mk(os.path.join(root, "AI显影_精评", "x.jpg"))
    assert {os.path.basename(p) for p in list_images(root)} == {"a.jpg"}


def test_legacy_named_archive_without_marker_is_skipped(tmp_path):
    """旧版应用名「AI摄影管家_」的归档（早期未写标记文件）也必须跳过。
    真机 ~/Pictures 下就存在这种无标记的旧归档目录。"""
    root = str(tmp_path)
    _mk(os.path.join(root, "a.jpg"))
    _mk(os.path.join(root, "AI摄影管家_精评", "old.jpg"))
    _mk(os.path.join(root, "AI摄影管家_20260816_193332", "picked.jpg"))
    assert {os.path.basename(p) for p in list_images(root)} == {"a.jpg"}


def test_normal_dirs_are_not_skipped(tmp_path):
    """普通子目录（哪怕叫「精选」）不能被误杀。"""
    root = str(tmp_path)
    _mk(os.path.join(root, "精选", "a.jpg"))          # 用户自己的目录，不是归档
    _mk(os.path.join(root, "子目录", "b.jpg"))
    assert len(list_images(root)) == 2


def test_mark_archive_and_looks_like_archive(tmp_path):
    from src.utils.file_utils import looks_like_archive, mark_archive

    d = str(tmp_path / "任意名字")
    os.makedirs(d)
    assert looks_like_archive(d) is False
    assert mark_archive(d) is True
    assert looks_like_archive(d) is True


def test_export_organized_writes_archive_marker(tmp_path):
    """归档时应写入标记文件，供后续扫描跳过。"""
    from src.core.record import PhotoRecord
    from src.core.selection.top_selector import export_organized
    from src.utils.file_utils import ARCHIVE_MARKER

    src = tmp_path / "src"
    src.mkdir()
    p = str(src / "ok.jpg")
    Image.new("RGB", (64, 48), (10, 20, 30)).save(p)
    rec = PhotoRecord(path=p)
    out = str(tmp_path / "out")
    export_organized([rec], [], [], [], out)
    assert os.path.isfile(os.path.join(out, ARCHIVE_MARKER))
    picked = os.listdir(os.path.join(out, "精选"))
    assert len(picked) == 1, picked      # 精选内会按 TOP<N> 重命名，只校验数量


# --------------------------------------------------------------------------- #