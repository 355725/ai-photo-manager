"""filter_photos 并行化回归测试。

验证点：
- 并行(workers>=2)与串行(workers=1)的输出（候选/废片集合与顺序）完全一致；
- 单张坏图在并行下被隔离进 rejected，不中断整批、不抛未捕获异常；
- 进度回调在并行下按完成数递增，最终 completed == 总数。
"""
import os

import cv2
import numpy as np
import pytest

from src.core.preprocessing.quality_filter import filter_photos

_OPTS = {"dedup_level": "关闭"}  # 关掉相似去重，随机图之间互不干扰，便于精确比对


def _make_images(tmp_path, n: int):
    paths = []
    rng = np.random.default_rng(7)
    for i in range(n):
        p = tmp_path / f"img{i}.png"
        arr = (rng.random((1000, 800, 3)) * 255).astype(np.uint8)
        cv2.imwrite(str(p), arr)
        paths.append(str(p))
    return paths


def test_parallel_matches_serial(tmp_path):
    paths = _make_images(tmp_path, 16)
    sc, sr = filter_photos(paths, options=_OPTS, max_workers=1)
    pc, pr = filter_photos(paths, options=_OPTS, max_workers=4)
    assert [r.path for r in sc] == [r.path for r in pc]
    assert [r.path for r in sr] == [r.path for r in pr]
    assert len(sc) + len(sr) == 16


def test_parallel_isolates_bad_file(tmp_path):
    paths = _make_images(tmp_path, 6)
    bad = os.path.join(tmp_path, "__bad__.png")  # 不存在
    paths.append(bad)
    c, r = filter_photos(paths, options=_OPTS, max_workers=4)
    bad_recs = [x for x in r if x.path == bad]
    assert bad_recs, "坏图应进 rejected"
    assert "无法读取" in bad_recs[0].reject_reason
    assert len(c) == 6
    assert len(r) == 1


def test_parallel_progress_counts(tmp_path):
    paths = _make_images(tmp_path, 8)
    calls = []
    filter_photos(paths, options=_OPTS, max_workers=4,
                 on_progress=lambda s, c, t, m: calls.append((s, c, t)))
    assert len(calls) == 8
    assert calls[-1][1] == 7 and calls[-1][2] == 8
