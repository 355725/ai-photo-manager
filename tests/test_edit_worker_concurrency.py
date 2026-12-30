# -*- coding: utf-8 -*-
"""批量修图调度（`_drive` / `_EditWorker`）测试。

背景：图像编辑 API 单张实测 ~100 秒（全在服务端等），原来串行跑 N 张
= N×100 秒。这里锁死「确实是并发的」，以及几个不能坏的行为：
单张失败不影响其它张、限流要退避重试、中途取消不再提交新任务。
不碰网络、不花一分钱。
"""
import time

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from src.app.widgets.prompt_edit_page import (
    API_WORKERS, _EditWorker, _drive,
)

real_sleep = time.sleep      # 计时用例要用真等待，先留一份原始引用


@pytest.fixture
def paths(tmp_path):
    return [str(tmp_path / f"p{i}.jpg") for i in range(4)]


# ---------------- 并发 ----------------

def test_drive_is_parallel(paths):
    """4 张 × 0.05s 真等待：4 路并发 ~0.05s，串行要 ~0.2s。"""
    def slow(p):
        real_sleep(0.05)
        return p + ".out"

    t0 = time.monotonic()
    done, events = _drive(paths, slow, workers=4)
    cost = time.monotonic() - t0

    assert done == 4 and len(events) == 4
    assert all(k == "done" for k, _, _ in events)
    assert cost < 0.18, f"耗时 {cost:.2f}s 像串行，并发没生效"


def test_drive_serial_when_workers_one(paths):
    """workers=1 必须退回串行，别出现「设 1 反而更快」的假并发。"""
    def slow(p):
        real_sleep(0.05)
        return p + ".out"

    t0 = time.monotonic()
    done, events = _drive(paths, slow, workers=1)
    cost = time.monotonic() - t0

    assert done == 4 and len(events) == 4
    assert cost >= 0.18, f"workers=1 应该串行，却只用了 {cost:.2f}s"


# ---------------- 失败隔离 ----------------

def test_one_failure_does_not_kill_others(paths):
    """其中一张炸了，剩下 3 张照样出结果。"""
    def flaky(p):
        if p.endswith("p1.jpg"):
            raise RuntimeError("模型抽风")
        return p + ".out"

    done, events = _drive(paths, flaky, workers=4)
    assert done == 3
    assert sorted(k for k, _, _ in events) == ["done", "done", "done", "fail"]
    fails = [payload for k, _, payload in events if k == "fail"]
    assert fails and "模型抽风" in fails[0]


# ---------------- 限流退避 ----------------

def test_rate_limit_retries_once_on_exception(paths, monkeypatch):
    """真撞 429 时 `image_edit` 抛的是**异常**（不是返回错误文本）。

    生产契约：成功返路径、失败抛 RuntimeError。所以退避重试必须捕异常——
    原来只检查返回值，真撞 429 时反而漏重试，用户只能手动重跑全部。
    """
    slept = []
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s))
    calls = []

    def rate_limited(p):
        calls.append(p)
        if len(calls) == 1:
            raise RuntimeError("接口返回 429：Too Many Requests")
        return p + ".out"

    done, events = _drive(paths, rate_limited, workers=1)
    assert slept == [3], f"只有第一张撞限流需要退避，实际 {slept}"
    assert len(calls) == len(paths) + 1, "应恰好多跑一次（重试）"
    assert done == 4 and len(events) == 4


def test_rate_limit_retry_gives_up_quietly(paths, monkeypatch):
    """重试后再撞限流：异常照常转成 fail 事件，不往外抛、不无限重试。"""
    monkeypatch.setattr(time, "sleep", lambda s: None)
    calls = []

    def always_limited(p):
        calls.append(p)
        raise RuntimeError("429 Too Many Requests")

    done, events = _drive(paths, always_limited, workers=1)
    assert len(calls) == len(paths) * 2, "每张只重试一次"
    assert done == 0
    assert [k for k, _, _ in events] == ["fail"] * len(paths)


def test_no_retry_on_real_error(paths, monkeypatch):
    """真异常不重试（重试只会更慢），且转成 fail 事件不往外抛。"""
    monkeypatch.setattr(time, "sleep", lambda s: None)
    calls = []

    def boom(p):
        calls.append(p)
        raise RuntimeError("InvalidEndpointOrModel")

    done, events = _drive(paths, boom, workers=1)
    # 4 张各调用一次、没有第二次 → 说明没重试（8 次就说明重试了）
    assert len(calls) == len(paths), f"真报错不该重试，实际调用 {len(calls)} 次"
    assert done == 0
    assert ["fail"] * len(paths) == [k for k, _, _ in events]
    assert all("InvalidEndpointOrModel" in payload for _, _, payload in events)


# ---------------- 边跑边报（进度实时化）----------------

def test_drive_streams_events_before_returning(paths):
    """`on_event` 必须**出一张报一张**，不能等整批跑完才一次性报。

    用死锁证明：第 2 张的完成依赖第 1 张的事件已报出来。若退回「批量最后才报」，
    这里会一直等到断言超时 → 测试失败。
    """
    import threading

    first_seen = threading.Event()

    def do_one(p):
        if p.endswith("p1.jpg"):
            assert first_seen.wait(5), "on_event 没有实时回调（又是批量最后才报）"
        real_sleep(0.02)
        return p + ".out"

    def on_event(kind, path, payload):
        if path.endswith("p0.jpg"):
            first_seen.set()

    done, events = _drive(paths, do_one, workers=2, on_event=on_event)
    assert done == 4 and len(events) == 4
    assert first_seen.is_set()


def test_drive_without_on_event_still_works(paths):
    """不传 on_event（老调用方）行为不变：照样返回 (成功数, 事件列表)。"""
    done, events = _drive(paths, lambda p: p + ".out", workers=2)
    assert done == 4 and len(events) == 4
    assert all(k == "done" for k, _, _ in events)


# ---------------- 取消 ----------------

def test_stop_stops_submitting(paths):
    """中途取消：不再提交新任务，且不抛异常。"""
    submitted = []

    def slow(p):
        submitted.append(p)
        real_sleep(0.05)
        return p + ".out"

    done, events = _drive(paths, slow, workers=1,
                          should_stop=lambda: len(submitted) >= 2)
    assert len(submitted) < 4, f"取消后不该继续提交，实际提交 {len(submitted)} 张"
    assert isinstance(done, int) and isinstance(events, list)


# ---------------- worker 信号（跨线程） ----------------

def test_worker_emits_results_over_signals(qapp, paths, monkeypatch):
    """改成并发后，UI 还得收得到 done_one / progressed / finished_all。"""
    monkeypatch.setattr(_EditWorker, "_one", lambda self, p: p + ".out")
    w = _EditWorker(paths, "提示词", api_key="k", model="m", workers=3)

    outs, progresses, finished = [], [], []

    w.done_one.connect(lambda p, o: outs.append(o))
    w.progressed.connect(lambda i, total: progresses.append((i, total)))
    w.finished_all.connect(lambda n, failed: (finished.append((n, failed)),
                                              loop.quit()))
    w.failed_one.connect(lambda p, r: None)

    loop = QEventLoop()
    QTimer.singleShot(10000, loop.quit)      # 兜底：别把测试挂死
    w.start()
    loop.exec()                               # 跨线程信号靠主事件循环转发
    w.wait()

    assert sorted(outs) == sorted(p + ".out" for p in paths), "每张都得报一次成功"
    assert [i for i, _ in sorted(progresses)] == [1, 2, 3, 4], "进度要逐条报"
    assert {total for _, total in progresses} == {len(paths)}, \
        f"进度分母必须是总张数（原来是已报事件数，第一张完成进度条就满了）：{progresses}"
    assert finished and finished[0] == (4, []), "收尾要报成功数"
    assert API_WORKERS >= 1


def test_worker_progress_is_realtime(qapp, tmp_path, monkeypatch):
    """进度/结果信号必须在**处理过程中**就出来，不是等全部跑完才一次性来。

    构造：一张秒回、另一张一直阻塞。若信号是「批量最后才发」，那么在阻塞那张
    放行前 `got` 必然为空 → 断言失败；实时发的话，阻塞期间就已经收到了第一张。
    """
    import threading

    fast = str(tmp_path / "fast.jpg")
    blocked = str(tmp_path / "blocked.jpg")
    gate = threading.Event()

    def one(self, p):
        if p == blocked:
            return gate.wait(5) and p + ".out"
        return p + ".out"

    monkeypatch.setattr(_EditWorker, "_one", one)
    w = _EditWorker([fast, blocked], "提示词", api_key="k", model="m", workers=2)

    got = []
    w.done_one.connect(lambda p, o: got.append(o))     # 收的是结果路径
    loop = QEventLoop()
    w.finished_all.connect(lambda n, failed: loop.quit())
    QTimer.singleShot(10000, loop.quit)      # 兜底：别把测试挂死

    w.start()
    deadline = time.monotonic() + 5
    while not got and time.monotonic() < deadline:
        QApplication.processEvents()
        real_sleep(0.01)
    assert got, "另一张还在跑，这一张的结果就该到了（否则 10 张时界面 10 分钟没反馈）"

    gate.set()                                # 放行阻塞那张，让它正常收尾
    loop.exec()
    w.wait()
    assert sorted(got) == sorted([fast + ".out", blocked + ".out"])
