# -*- coding: utf-8 -*-
"""看图体验：切图不黑屏（缩略图占位）+ 相邻预解码秒开。

对应 2026-12-19 优化：40MP 照片解码 1-2 秒，旧实现切图先清屏显示「解码中…」，
来回翻页每张都等；现在 ① 切换瞬间先用 320px 缓存缩略图占位，② 后台预解码
左右相邻各一张进 LRU（按 mtime 校验，旋转/修改自动失效），翻页命中缓存秒开。
"""
import os
import time

import pytest
from PIL import Image

from src.app.widgets.gallery_page import _GalleryViewer

PySide6 = pytest.importorskip("PySide6")


@pytest.fixture
def viewer(qapp, tmp_path):
    paths = []
    for i in range(3):
        p = str(tmp_path / f"p{i}.jpg")
        Image.new("RGB", (1200, 800), (30 + i * 40, 90, 120)).save(p, quality=85)
        paths.append(p)
    v = _GalleryViewer(paths, paths[1], {})
    v.resize(900, 700)
    v.show()
    yield v, paths
    v.close()
    _wait(qapp, v)


def _wait(qapp, v, timeout=8):
    """等所有后台线程跑完（isFinished 而非 isRunning：线程刚 start 的 Starting 态
    isRunning 会返回 False，早退会导致假失败）。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        qapp.processEvents()
        busy = ((v._loader is not None and not v._loader.isFinished())
                or (v._pre_loader is not None and not v._pre_loader.isFinished())
                or (v._strip_loader is not None and not v._strip_loader.isFinished()))
        if not busy:
            # ready 是跨线程 queued 信号：线程 isFinished 时槽可能还没跑到，
            # 返回前再排空一次事件队列，避免 _previews 尚未写入的假失败。
            qapp.processEvents()
            return True
        time.sleep(0.01)
    return False


def test_switch_never_goes_black(viewer, qapp):
    """切到新照片时必须有东西在画面上（占位图或成图），不许黑屏「解码中…」。"""
    v, paths = viewer
    _wait(qapp, v)
    v._go_next()
    # 解码线程刚起步，此刻画面上必须已经有占位 pixmap
    assert not v._image.pixmap().isNull(), "切图瞬间黑屏了"
    assert v._current_path() == paths[2]


def test_preload_neighbors_then_flip_is_instant(viewer, qapp):
    """停在中间张：左右相邻都预解码进 LRU；翻页不再启动解码线程。"""
    v, paths = viewer
    t0 = time.time()
    while time.time() - t0 < 8:
        qapp.processEvents()
        if all(p in v._previews for p in paths):
            break
        time.sleep(0.01)
    for p in paths:
        assert p in v._previews, f"{os.path.basename(p)} 没进预览缓存"
    v._go_next()
    assert v._loader is None, "命中预览缓存不该再启动解码"
    assert v._pixmap is not None and v._current_path() == paths[2]


def test_cache_hit_skips_decode(viewer, qapp):
    """当前张必在预览 LRU（刚显示过）→ 重显走缓存，不重新解码/计数。

    注意 _go_next 到末张后不再前进（非环绕），nxt 不能按取模算。
    """
    v, paths = viewer
    assert _wait(qapp, v)
    if paths.index(v._current_path()) + 1 < len(paths):
        v._go_next()
        assert _wait(qapp, v)
    cur = v._current_path()
    assert cur in v._previews, "刚显示过的照片应已在预览缓存"
    token = v._token
    v._show_current()
    assert v._token == token, "缓存命中不该重新计数/解码"
    assert v._loader is None, "缓存命中不该再启动解码"
    assert v._previews.get(cur, (None,))[0] == v._mtime_of(cur)


def test_rotation_bumps_mtime_invalidates_cache(viewer, qapp):
    """旋转后 mtime 变化 → 预览缓存自动失效，重新解码出新方向。"""
    v, paths = viewer
    assert _wait(qapp, v)
    cur = v._current_path()
    os.utime(cur, None)          # mtime 变化（等价于旋转写回文件）
    v._show_current()
    assert v._loader is not None, "mtime 变了还吃旧缓存，会显示旋转前的方向"
    _wait(qapp, v)


def test_zoom_label_and_one_to_one(viewer, qapp):
    """顶部缩放指示随缩放更新；1:1 按原图像素显示；适配态带「适配」前缀。"""
    v, paths = viewer
    assert _wait(qapp, v)
    v._show_100()
    qapp.processEvents()
    ow = v._orig_dims.get(v._current_path(), (0, 0))[0]
    assert ow == 1200
    assert v._zoom_label.text() == "100%", "原图 1200px = 预览 1200px，1:1 应显示 100%"
    v._show_fit()
    qapp.processEvents()
    assert v._zoom_label.text().startswith("适配"), "适配态应显示占比并带前缀"
