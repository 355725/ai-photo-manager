# -*- coding: utf-8 -*-
"""2026-11-04 边界排查：并行预处理的取消、ORB 匹配、扫描坏图容错。

对应三周内新加的代码（filter_photos 线程池 / ORB 几何校验 / scan 并行化）。
公开资料先确认过两个坑：
- `with ThreadPoolExecutor` 退出 == `shutdown(wait=True)`，回调抛异常会干等全部任务
  （Python 官方文档 + StackOverflow 77980426）；
- `BFMatcher.knnMatch(k=2)` 可能返回 0/1 个匹配，裸解包 `for m, n in matches`
  会抛 ValueError（StackOverflow 31291993 / CSDN 106738642）。
不联网、不花钱、不碰真实照片。
"""
import time
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from src.core.culling import session as sess
from src.core.preprocessing import geo_verify as gv
from src.core.preprocessing import quality_filter as qf
from src.core.record import PhotoRecord

real_sleep = time.sleep


@pytest.fixture
def imgs(tmp_path):
    out = []
    for i in range(4):
        p = tmp_path / f"p{i}.jpg"
        Image.new("RGB", (64, 48), (30 + i * 40, 90, 70)).save(p, quality=90)
        out.append(str(p))
    return out


class _Abort(Exception):
    """模拟界面点「取消」时进度回调抛出的中断。"""


# ---------- 1. 并行预处理：取消必须立刻生效 ----------

def test_filter_photos_abort_returns_without_waiting(monkeypatch, tmp_path):
    """4 张 × 0.8s / 2 线程，第一张报进度时取消。

    旧写法 `with ThreadPoolExecutor` 退出会 join 剩余任务 → 要等 1.6s；
    RAW 批量预处理时这就是「点了取消界面还卡住几分钟」。
    """
    paths = [str(tmp_path / f"x{i}.jpg") for i in range(4)]

    def slow(path, opts):
        real_sleep(0.8)
        return PhotoRecord(path=path)

    monkeypatch.setattr(qf, "_process_one", slow)
    seen = {"n": 0}

    def on_progress(stage, cur, total, msg):
        seen["n"] += 1
        if seen["n"] == 1:
            raise _Abort()

    t0 = time.monotonic()
    with pytest.raises(_Abort):
        qf.filter_photos(paths, on_progress=on_progress, max_workers=2)
    cost = time.monotonic() - t0

    assert seen["n"] == 1, "进度回调没触发，这个用例没测到东西"
    assert cost < 1.3, (
        f"取消后还卡了 {cost:.2f}s —— `with` 在 join 剩余任务")
    real_sleep(1.0)      # 让后台残留线程跑完，别污染后面的计时用例


# ---------- 2. ORB：knnMatch 短 pair 不许把去重流程搞崩 ----------

def test_orb_knn_short_pairs_do_not_crash(monkeypatch, tmp_path):
    """k=2 也可能只回 0/1 个邻居；裸解包会抛 ValueError。

    orb_consistent 承诺「无法判定返回 None，绝不主动并组」，
    抛异常会让整个 find_groups / 去重流程当场中断。
    """
    a, b = str(tmp_path / "a.jpg"), str(tmp_path / "b.jpg")

    class KP:
        pt = (5.0, 5.0)

    class M:
        queryIdx = 0
        trainIdx = 0
        distance = 1.0

    class ORB:
        def detectAndCompute(self, img, mask):
            return [KP() for _ in range(6)], np.zeros((6, 32), np.uint8)

    class BF:
        def knnMatch(self, d1, d2, k=2):
            return [[M()], []]       # 一个只有 1 个、一个是空的

    fake = SimpleNamespace(
        ORB_create=lambda **kw: ORB(),
        BFMatcher=lambda *a, **kw: BF(),
        NORM_HAMMING=6,
        RANSAC=0,
        findHomography=lambda *a, **kw: (None, None),
    )
    monkeypatch.setattr(gv, "cv2", fake)
    monkeypatch.setattr(gv, "_load_gray",
                        lambda p: np.zeros((100, 100), np.uint8))

    assert gv.orb_consistent(a, b) is None


# ---------- 3. AI 评分并发：点「停止」不许干等在飞的请求 ----------

def test_analysis_stop_does_not_join_inflight(monkeypatch, tmp_path):
    """循环里 `shutdown(wait=False)` 外面还套着 `with` == 退出时再 wait=True。

    AI 请求单张几十秒，点停止后界面会一直卡到在飞的请求全部返回。
    """
    from src.app.controllers import analysis_controller as ac

    paths = [str(tmp_path / f"a{i}.jpg") for i in range(4)]
    recs = [PhotoRecord(path=p) for p in paths]

    class FakeModel:
        usage = {}

        def analyze(self, path, prompt):
            real_sleep(0.8)
            return {"scores": {}, "category": "", "review": ""}

    monkeypatch.setattr(ac, "build_model", lambda *a, **kw: FakeModel())
    monkeypatch.setattr(ac, "scoring_prompt", lambda: "p")
    monkeypatch.setattr(ac, "compute_total", lambda d: 7.0)
    monkeypatch.setattr(ac, "save_scores", lambda d: None)
    monkeypatch.setattr(
        ac, "filter_photos",
        lambda paths, options, on_progress=None, max_workers=1: (recs, []))

    ctrl = ac.AnalysisController()
    cancelled = []

    def on_progress(stage, cur, total, msg):
        if stage == "ai" and cur >= 1:
            ctrl._stop_event.set()

    t0 = time.monotonic()
    ctrl.run(paths, "fake", "key", str(tmp_path / "out"), top_n=2,
             on_progress=on_progress,
             on_cancelled=lambda info: cancelled.append(info),
             concurrency=2)
    cost = time.monotonic() - t0

    assert ctrl._stop_event.is_set(), "没触发停止，这个用例没测到东西"
    assert cancelled, "停止后应回调 on_cancelled"
    assert cancelled[0]["analysed"] < 4, (
        f"只分析了部分却回报 {cancelled[0]['analysed']}/4 张，等于谎报完成")
    assert cost < 1.3, f"点停止后还卡了 {cost:.2f}s（在飞请求被 join 了）"
    real_sleep(1.0)


# ---------- 4. 扫描：一张坏图不许拖垮整批 ----------

@pytest.mark.parametrize("workers", [1, 2])
def test_scan_survives_one_bad_file(monkeypatch, imgs, workers):
    """选片扫描里单张读失败（坏图/权限）不该让整批崩。

    同项目 filter_photos._process_one 已有「绝不抛出」兜底，scan 缺这一层。
    """
    real = sess.blur_score

    def flaky(path, gray=None):
        if path.endswith("p1.jpg"):
            raise OSError("模拟坏图")
        return real(path, gray=gray)

    monkeypatch.setattr(sess, "blur_score", flaky)
    items = sess.CullSession().scan(imgs, max_workers=workers)
    assert len(items) == len(imgs)
