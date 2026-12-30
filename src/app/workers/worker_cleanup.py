"""线程收尾：wait() 完还要把信号断掉。

2026-10-13 实测过一次稳定 segfault：缩略图线程结束后，队列里剩下的
done 信号在**界面销毁之后**才被投递，槽去碰已删除的 C++ 控件 → 进程直接崩
（不是抛异常，try/except 拦不住）。收尾函数必须顺手 disconnect。
"""
import warnings

_SIGNALS = ("done", "done_one", "failed", "failed_one", "progress",
            "progressed", "finished_all", "finished", "error", "ok")


def disconnect_signals(worker) -> None:
    """在 `wait()` 之后调用；worker 为 None 或已被回收时安全跳过。"""
    if worker is None:
        return
    try:
        with warnings.catch_warnings():
            # 没连过的信号调用 disconnect() 会发 RuntimeWarning，不算问题
            warnings.simplefilter("ignore")
            for name in _SIGNALS:
                sig = getattr(worker, name, None)
                if sig is None:
                    continue
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError, AttributeError):
                    pass
    except RuntimeError:
        return      # C++ 对象已被 deleteLater 回收
