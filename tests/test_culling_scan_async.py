"""选片页「扫描」必须把目录枚举放后台（回归：主线程 list_images 扫大目录会假死）。

背景：`list_images()` 实测扫 3 万张的主目录要 17.8 秒，放在 UI 线程就是「点了没反应」。
图库页早已改用 `DirScanWorker`；选片页 `_start_scan()` 曾在主线程直接枚举。这里锁住：
1. `_start_scan()` 立即返回，枚举在 DirScanWorker 里跑；
2. 枚举完成后才启动分析线程（CullScanWorker）；
3. 空目录只提示、不启动分析；收尾名单必须包含目录枚举线程。
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time

import pytest
from PIL import Image

from src.app.widgets import culling_page as cp
from src.core.culling.thumb_cache import ThumbCache


def _mk(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.new("RGB", (16, 16), (80, 80, 80)).save(path)
    return path


def _pump(qapp, cond, timeout=5.0):
    """跑事件循环直到条件成立（QThread 信号是队列连接，必须有事件循环才投递）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def page(qapp, monkeypatch, tmp_path):
    """选片页 + 临时缩略图缓存（不写用户真实缓存目录）。"""
    monkeypatch.setattr(cp, "ThumbCache",
                        lambda size=400: ThumbCache(size=size, root=tmp_path / "thumbs"))
    pg = cp.CullingPage()
    yield pg
    pg.wait_workers(10000)
    pg.deleteLater()


def test_start_scan_returns_immediately_then_analyses(page, qapp, monkeypatch, tmp_path):
    from src.utils import file_utils

    root = str(tmp_path / "photos")
    for i in range(6):
        _mk(os.path.join(root, f"c{i}.jpg"))

    real = file_utils.iter_images

    def slow(folder, exclude_dirs=(), should_stop=None, on_dir=None):
        for p in real(folder, exclude_dirs):
            if should_stop and should_stop():
                return
            time.sleep(0.02)          # 模拟大目录的慢扫描
            yield p

    monkeypatch.setattr(file_utils, "iter_images", slow)
    page._dir_edit.setText(root)

    t0 = time.time()
    page._start_scan()
    elapsed = time.time() - t0
    assert elapsed < 0.2, f"目录枚举不应阻塞主线程（实际 {elapsed:.2f}s）"
    assert page._dir_worker is not None and page._dir_worker.isRunning()
    assert page._scan_worker is None, "枚举完成前不应启动分析线程"
    assert not page._scan_btn.isEnabled()

    assert page._dir_worker.wait(30000)
    assert _pump(qapp, lambda: page._scan_worker is not None), "枚举完成后应启动分析线程"
    assert page._session.root == root
    page._stop_scan()


def test_empty_folder_informs_and_skips_analysis(page, qapp, monkeypatch, tmp_path):
    root = str(tmp_path / "empty")
    os.makedirs(root)
    infos = []
    monkeypatch.setattr(cp.QMessageBox, "information",
                        staticmethod(lambda *a, **k: infos.append(a)))

    page._dir_edit.setText(root)
    page._start_scan()
    assert page._dir_worker is not None
    assert page._dir_worker.wait(30000)

    assert _pump(qapp, lambda: bool(infos)), "空目录应提示「没有照片」"
    assert page._scan_worker is None, "空目录不应启动分析线程"
    assert not page._progress.isVisible()
    assert _pump(qapp, lambda: page._scan_btn.isEnabled()), "枚举结束后「开始」按钮要恢复可用"


def test_wait_workers_covers_dir_worker(page):
    """目录枚举线程必须在收尾名单里：否则关窗时销毁运行中的 QThread / 迟到信号碰已删控件。"""
    from PySide6.QtCore import QThread, Signal

    class _Dummy(QThread):
        done = Signal(str)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.stopped = False

        def stop(self):
            self.stopped = True

    w = _Dummy(page)
    got = []
    w.done.connect(lambda x: got.append(x))
    page._dir_worker = w

    assert page.wait_workers(200)
    w.done.emit("late")
    assert got == [], "目录枚举线程没断信号"
    page._dir_worker = None