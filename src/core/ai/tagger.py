"""AI 标签引擎：给照片打语义标签，构建图库的「语义索引」。

为什么单独一层
--------------
手机相册能按「海/山/城市/宠物/食物/夜景」检索，靠的是对**每一张**做过内容理解。
本模块用**视觉模型**逐张产出多标签（不走评分用的 8 维 JSON 解析器，改用
`respond_text` 拿原始文本），结果缓存到应用数据目录（mtime 失效）：
- 打标一次，永久可用（换目录/重开 app 不再重复烧额度）；
- 批量在后台跑，可随时停止；
- 标签沉淀成「标签库」，图库侧栏/搜索都基于它。

输出字段：tags（多个短标签）、scene（场景一句话）、mood（情绪词）、caption（一句话图说）。
"""
import json
import os
import re
import sys
import threading
from typing import Callable, Dict, Iterable, List, Optional

from src.utils.logger import get_logger

logger = get_logger()

_APP = "AI摄影管家"
_STORE_NAME = "ai_tags.json"

TAG_PROMPT = (
    "看图，只输出一个 JSON 对象，不要任何解释文字：\n"
    '{"tags": ["标签1", "标签2"], "scene": "一句话说明这是哪里/什么场景", '
    '"mood": "一个情绪词", "caption": "一句话图说（12 字内）"}\n'
    "标签要求：\n"
    "1. 3-6 个，每个 2-4 个汉字，来自：海边/山/城市/街道/建筑/夜景/日落/清晨/雪/雨/雾/"
    "森林/花/宠物/猫/狗/人/人像/儿童/食物/咖啡/车/飞机/星空/水面/倒影/街头/室内/婚礼/"
    "运动/舞台/展览/花火/雪景/沙漠/田野/桥梁/窗户/光斑/剪影/黑白/微距/航拍/合影/自拍 等；"
    "确实都不合适可自造，但必须是画面里真实存在的元素。\n"
    "2. 不要输出与画面无关的词，不要输出「照片」「图片」这类无信息量的词。\n"
    "3. 若这是截图/界面/文档/图表/纯文字图：tags 填 [\"截图\"]，scene 填「非摄影作品」。"
)

_lock = threading.Lock()
_memo: Dict[tuple, dict] = {}        # (abspath, mtime) -> 标签 dict
_store: Optional[dict] = None        # {abspath: {"mtime": float, "data": dict}}


def _store_path() -> str:
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.path.expanduser("~/.local/share")
    d = os.path.join(base, _APP)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, _STORE_NAME)


def _load() -> dict:
    global _store
    if _store is not None:
        return _store
    try:
        with open(_store_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        _store = data if isinstance(data, dict) else {}
    except Exception:
        _store = {}
    return _store


def _save() -> None:
    with _lock:
        try:
            with open(_store_path(), "w", encoding="utf-8") as f:
                json.dump(_load(), f, ensure_ascii=False)
        except Exception:
            pass


def _mtime_of(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def parse_tags_response(text: str) -> dict:
    """解析模型输出：容忍前后废话/代码块；标签做清洗与去重。"""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("AI 没有返回 JSON")
    data = json.loads(m.group(0))
    if not isinstance(data, dict):
        raise ValueError("AI 返回的 JSON 不是对象")
    tags, seen = [], set()
    for t in data.get("tags") or []:
        t = str(t).strip()
        if 0 < len(t) <= 8 and t not in seen:
            seen.add(t)
            tags.append(t)
    return {
        "tags": tags[:8],
        "scene": str(data.get("scene", "")).strip()[:40],
        "mood": str(data.get("mood", "")).strip()[:10],
        "caption": str(data.get("caption", "")).strip()[:40],
    }


def read_tags(path: str, vision_model) -> dict:
    """直接调视觉模型打标（不经缓存）。异常向上抛，由批量流程记录失败。"""
    raw = vision_model.respond_text(path, TAG_PROMPT, max_tokens=400)
    return parse_tags_response(raw)


def cached(path: str, mtime: Optional[float] = None) -> Optional[dict]:
    abspath = os.path.abspath(path)
    mt = _mtime_of(path) if mtime is None else mtime
    hit = _memo.get((abspath, mt))
    if hit is not None:
        return hit
    entry = _load().get(abspath)
    if entry and abs(float(entry.get("mtime", 0)) - float(mt)) <= 1.0:
        v = entry.get("data") or {}
        _memo[(abspath, mt)] = v
        return v
    return None


def get(path: str, vision_model, mtime: Optional[float] = None) -> dict:
    mt = _mtime_of(path) if mtime is None else mtime
    hit = cached(path, mt)
    if hit:
        return hit
    v = read_tags(path, vision_model)
    with _lock:
        _memo[(os.path.abspath(path), mt)] = v
        _load()[os.path.abspath(path)] = {"mtime": float(mt), "data": v}
    return v


def cached_many(paths: Iterable[str]) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for p in paths:
        v = cached(p)
        if v:
            out[p] = v
    return out


def all_tags(limit: int = 40) -> List[tuple]:
    """已沉淀的全部标签（按出现次数降序），供界面做标签云/下拉。"""
    counter: Dict[str, int] = {}
    for entry in _load().values():
        for t in (entry.get("data") or {}).get("tags", []) or []:
            counter[t] = counter.get(t, 0) + 1
    return sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]


def warm(paths: List[str], model_factory, progress_cb: Optional[Callable[[int, int, str], None]] = None,
         should_stop: Optional[Callable[[], bool]] = None) -> Dict[str, dict]:
    """批量打标：只跑未缓存的；返回全部（含缓存命中）。

    model_factory: () -> vision model（在工作线程里创建，避免跨线程复用 client）
    """
    total = len(paths)
    out: Dict[str, dict] = {}
    dirty = False
    model = None
    for i, p in enumerate(paths):
        if should_stop and should_stop():
            break
        mt = _mtime_of(p)
        v = cached(p, mt)
        if v is None:
            try:
                if model is None:
                    model = model_factory()
                v = get(p, model, mt)
                dirty = True
            except Exception as exc:      # 单张失败不影响整批
                logger.warning("打标失败 %s: %s", p, exc)
                v = {}
        out[p] = v
        if progress_cb:
            progress_cb(i + 1, total, p)
    if dirty:
        _save()
    return out


def reset_cache_for_tests() -> None:
    global _store
    with _lock:
        _memo.clear()
        _store = None
