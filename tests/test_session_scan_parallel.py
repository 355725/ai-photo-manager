"""CullSession.scan 并行化回归测试。

验证点：
- 并行(workers>=2)与串行(workers=1)的 items 顺序与派生属性（phash/ahash/dhash/
  md5/blur/exposure verdict）完全一致；
- 进度回调在并行下按完成计数，最终 completed == 总数。

注：session.scan 对坏图的处理与原串行一致（直接抛异常中断整批，不做单张隔离），
因此这里只覆盖「正常图并行一致性」，坏图隔离是 filter_photos 的契约。
"""
import numpy as np
import cv2

from src.core.culling.session import CullSession

_OPTS = {}  # scan 默认参数即可


def _make_images(tmp_path, n: int):
    paths = []
    rng = np.random.default_rng(3)
    for i in range(n):
        p = tmp_path / f"c{i}.png"
        arr = (rng.random((1000, 800, 3)) * 255).astype(np.uint8)
        cv2.imwrite(str(p), arr)
        paths.append(str(p))
    return paths


def test_scan_parallel_matches_serial(tmp_path):
    paths = _make_images(tmp_path, 12)
    s1 = CullSession()
    i1 = s1.scan(paths, max_workers=1)
    s4 = CullSession()
    i4 = s4.scan(paths, max_workers=4)
    assert [it.path for it in i1] == [it.path for it in i4]
    assert len(i1) == 12
    for a, b in zip(i1, i4):
        assert a.rec.phash == b.rec.phash
        assert a.rec.ahash == b.rec.ahash
        assert a.rec.dhash == b.rec.dhash
        assert a.rec.md5 == b.rec.md5
        assert a.rec.blur == b.rec.blur
        assert (a.rec.exposure or {}).get("verdict") == (b.rec.exposure or {}).get("verdict")


def test_scan_parallel_progress_counts(tmp_path):
    paths = _make_images(tmp_path, 8)
    calls = []
    CullSession().scan(paths,
                       on_progress=lambda s, c, t, m: calls.append((s, c, t)),
                       max_workers=4)
    assert len(calls) == 8
    assert calls[-1][1] == 7 and calls[-1][2] == 8
