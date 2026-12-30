# -*- coding: utf-8 -*-
"""修图「失败时」和「取消时」的体验（2026-10-13 新增）。

上一轮跑通了并发与进度条，但有两个地方从来没被验证过：

1. **失败原因看不看得懂**。服务端返回的是英文（`invalid api key`、
   `Too Many Requests`、`ModelNotOpen`），状态栏只有一行、弹窗只列前 5 条，
   跑 10 张全是同一个 429 时会刷 10 行一模一样的字，看不出该干什么。
2. **点了取消到底停没停**。`_drive` 里 `f.cancel()` 只能取消**还没开始**的，
   已经在飞的 3 张照跑（单张实测 ~100 秒）；而 `with ThreadPoolExecutor`
   退出时会 join 所有线程，于是 UI 得干等到在飞的跑完才收尾——
   按钮一直是灰的、进度条不动，看起来就是卡死。

不联网、不花钱：错误提示走纯函数，调度用假 `do_one`。
"""
import os
import threading
import time

import pytest
from PIL import Image
from PySide6.QtWidgets import QMessageBox

from src.app.widgets.prompt_edit_page import _drive, PromptEditPage
from src.config.settings import SettingsManager
from src.core.ai.image_edit import _explain, _fail, _server_message

real_sleep = time.sleep


@pytest.fixture
def page(qapp):
    pg = PromptEditPage(SettingsManager())
    yield pg
    pg.stop_worker()


@pytest.fixture
def paths(tmp_path):
    return [str(tmp_path / f"p{i}.jpg") for i in range(4)]


class _FakeWorker:
    """`_on_finished` 靠 worker.stopped 判断是不是被叫停的（不启真线程）。"""

    def __init__(self, stopped=False):
        self.stopped = stopped

    def isRunning(self):
        return False


@pytest.fixture
def photo(tmp_path):
    p = tmp_path / "src.jpg"
    Image.new("RGB", (300, 200), (120, 90, 60)).save(p, quality=90)
    return str(p)


# ---------------- 一、失败原因是不是人话 ----------------

@pytest.mark.parametrize("detail", [
    "Too Many Requests",
    "rate limit reached",
    "429",
    "You have too many requests, please retry later",
])
def test_429_gets_chinese_hint(detail):
    """429 是最容易撞的错误（并发 3 路时），必须给出中文解释和下一步。"""
    msg = str(_fail(429, detail))
    assert "429" in msg
    assert "限流" in msg, f"429 只报英文「{detail}」，用户不知道该等还是该充值"


def test_invalid_key_says_where_to_fix():
    msg = str(_fail(401, "invalid api key"))
    assert "API Key" in msg
    assert "设置" in msg


def test_model_not_open_says_where_to_open():
    msg = str(_fail(404, "ModelNotOpen"))
    assert "开通" in msg


def test_unknown_error_keeps_server_text():
    """没见过的错误不许瞎编，但服务端原文必须留住（排查靠它）。"""
    msg = str(_fail(500, "internal gloom of the server"))
    assert "internal gloom of the server" in msg
    assert "500" in msg


def test_explain_empty_returns_empty():
    assert _explain("") == ""


def test_server_message_reads_both_error_shapes():
    """DashScope 是顶层 message，OpenAI/Ark 是 error.message，两种都得挖出来。"""

    class _E(Exception):
        def __init__(self, body):
            self._body = body

        def read(self):
            return self._body

    top = _E(b'{"message": "top level", "code": "X"}')
    nested = _E(b'{"error": {"message": "nested one"}}')
    assert _server_message(top) == "top level"
    assert _server_message(nested) == "nested one"


# ---------------- 二、取消要立刻生效 ----------------

def test_stop_returns_without_waiting_inflight(paths):
    """点了取消不该干等在飞的 2 张跑完（换成真 API = 两张各 ~100 秒）。

    模拟真实操作：任务跑到一半（0.3s）用户点「停止」，而每张要 1s 才回。
    旧实现 `with ThreadPoolExecutor` 退出时 join 所有线程 → 必须干等到 1s。
    """
    state = {"stop": False}

    def slow(p):
        # 0.3 秒后「用户点了停止」，此时这两张都还没跑完
        t = threading.Timer(0.3, lambda: state.__setitem__("stop", True))
        t.daemon = True
        t.start()
        real_sleep(1.0)
        return p + ".out"

    t0 = time.monotonic()
    _drive(paths, slow, workers=2, should_stop=lambda: state["stop"])
    cost = time.monotonic() - t0

    assert state["stop"], "定时器没触发，这个用例就没测到东西"
    assert cost < 0.7, (
        f"点了取消还卡了 {cost:.2f}s —— 在返回前干等在飞的任务跑完，"
        f"换成真 API（单张 ~100s）就是界面假死")
    real_sleep(1.0)      # 让后台残留线程跑完，别污染后面的计时用例


def test_progress_events_never_exceed_total(paths):
    """进度分子不许越过总数（取消时尤其容易算错）。"""
    seen = []
    _drive(paths, lambda p: p + ".out", workers=2,
           on_event=lambda k, p, x: seen.append(len(seen) + 1))
    assert seen == [1, 2, 3, 4]


# ---------------- 三、UI 收尾要说人话 ----------------

def test_cancel_does_not_fake_full_progress(page, paths):
    """取消后进度条不许被拉到 100%——那是假象，实际只做了 2 张。"""
    page.set_source(paths)
    page._progress.setRange(0, 4)
    page._on_progress(2, 4)
    page._worker = _FakeWorker(stopped=True)
    page._on_finished(2, [])
    assert page._progress.value() == 2, "取消后进度条被拉满，看着像全跑完了"


def test_finished_tells_user_it_was_stopped(page, paths):
    page.set_source(paths)
    page._on_progress(1, 4)
    page._worker = _FakeWorker(stopped=True)
    page._on_finished(1, [])
    assert "停止" in page._status.text() or "取消" in page._status.text(), (
        f"只写了「{page._status.text()}」，用户不知道自己点的取消生效没有")


def test_failed_photo_shows_in_result_list(page, photo):
    """失败的那张必须在列表里留痕——否则 10 张里挂了 3 张，根本看不出是哪 3 张。"""
    before = page._result_list.count()
    page._on_failed(photo, "接口返回 429：Too Many Requests")
    assert page._result_list.count() == before + 1
    texts = [page._result_list.item(i).text()
             for i in range(page._result_list.count())]
    assert any("src.jpg" in t for t in texts)


# ---------------- 四、收尾：线程停了还得把连接断掉 ----------------

def test_disconnect_worker_stops_late_signals(qapp):
    """线程停了 ≠ 收干净：队列里剩下的信号会在界面销毁后投递 → segfault。

    2026-10-13 实测：修图页出过一次结果，再进图库页跑事件循环，进程当场崩
    （稳定复现，不是偶发）。这类崩溃 try/except 拦不住，只能从源头断连。
    """
    from src.app.widgets.prompt_edit_page import PromptEditPage, _ThumbWorker
    w = _ThumbWorker([])
    got = []
    w.done.connect(lambda p, d: got.append(p))
    PromptEditPage._disconnect_worker(w)
    w.done.emit("late.jpg", b"")
    assert got == [], "收尾之后不该再有信号被投递"


def test_stop_worker_disconnects_result_thumbs(page, photo):
    """`stop_worker` 必须顺手断开结果缩略图线程，并清空登记。"""
    page._on_done(photo, photo)
    assert page._res_thumb_workers, "出结果后应该有一个缩略图线程在跑"
    assert page.stop_worker() is True
    assert page._res_thumb_workers == []


def test_failure_dialog_groups_same_reason(page, paths, monkeypatch):
    """10 张全是同一个 429 时，弹窗不许刷 10 行一样的字。"""
    captured = {}
    monkeypatch.setattr(
        QMessageBox, "warning",
        lambda *a, **k: captured.setdefault("text", a[2] if len(a) > 2 else ""))

    page.set_source(paths)
    failed = [(p, "接口返回 429：Too Many Requests") for p in paths]
    page._worker = None
    page._on_finished(0, failed)

    text = captured.get("text") or ""
    assert text.count("429") == 1, (
        f"同样的原因重复了 {text.count('429')} 次，应该按原因合并成一条")
    for p in paths:
        assert os.path.basename(p) in text
