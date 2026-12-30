"""集中式 AI 评分缓存。

分析完成后把每张照片的评分按 (绝对路径, mtime) 存档到应用数据目录，
图库页读取它来显示分数角标、按评分排序、筛选「已评分」。

- 用 mtime 做失效判断：照片被旋转/编辑后 mtime 变化，旧分数自动作废。
- 批量写：控制器在分析结束前一次性 dump，避免在并发线程里反复写同一文件。
- 纯标准库，无 PySide 依赖，可在工作线程安全调用（写入在控制器主线程收尾时）。
"""
import json
import os
import sys
import threading

_APP = "AI摄影管家"

_lock = threading.Lock()
_cache = None  # 延迟加载的 {abspath: {"mtime": float, "data": dict}}


def _store_path() -> str:
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.path.expanduser("~/.local/share")
    d = os.path.join(base, _APP)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "ai_scores.json")


def _load() -> dict:
    global _cache
    if _cache is not None:
        return _cache
    try:
        with open(_store_path(), "r", encoding="utf-8") as f:
            _cache = json.load(f)
    except Exception:
        _cache = {}
    return _cache


def load_all() -> dict:
    """读取全部历史评分（影像人格档案用）：{abspath: {"mtime", "data"}}。"""
    with _lock:
        return dict(_load())


def save_scores(scored: dict) -> None:
    """批量写入。scored: {path: (mtime: float, data: dict)}。线程安全。"""
    if not scored:
        return
    with _lock:
        store = _load()
        for path, (mtime, data) in scored.items():
            store[os.path.abspath(path)] = {"mtime": mtime, "data": data}
        try:
            with open(_store_path(), "w", encoding="utf-8") as f:
                json.dump(store, f, ensure_ascii=False)
        except Exception:
            pass


def load_score(path: str, mtime: float) -> dict | None:
    """读取某照片的缓存分数；mtime 不匹配（文件已变）返回 None。"""
    store = _load()
    entry = store.get(os.path.abspath(path))
    if not entry:
        return None
    if abs(float(entry.get("mtime", 0)) - float(mtime)) > 1.0:
        return None
    return entry.get("data")
