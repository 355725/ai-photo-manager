"""标签层级树（仿 Lightroom 的 AgLibraryKeyword：parent + 同义/继承）。

AI 打出来的标签是扁平的（山、海、城市…），但人检索时想按「旅行 > 江西 > 庐山」
这样的层级点选。本模块在扁平标签之上维护一层父子关系：
- 选中父级＝命中它所有后代（LR 的 includeParents 反向用法）；
- 树可持久化到应用数据目录，随标签库一起沉淀。

纯函数部分（ancestors / descendants / expand / to_tree）不读盘，便于单测。
"""
import json
import os
import threading
from typing import Dict, Iterable, List, Optional, Set

from src.utils.logger import get_logger

logger = get_logger()

_APP = "AI摄影管家"
_STORE_NAME = "keyword_tree.json"
SEP = "/"

_lock = threading.Lock()
_store: Optional[Dict[str, str]] = None      # {tag: parent}


def _store_path() -> str:
    if os.sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.path.expanduser("~/.local/share")
    d = os.path.join(base, _APP)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, _STORE_NAME)


def _load() -> Dict[str, str]:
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
    try:
        with open(_store_path(), "w", encoding="utf-8") as f:
            json.dump(_load(), f, ensure_ascii=False, indent=2)
    except Exception as exc:
        logger.warning("标签树保存失败：%s", exc)


# ------------------------------ 纯函数 ------------------------------
def ancestors(tag: str, parents: Dict[str, str]) -> List[str]:
    """逐级向上取祖先名（不含自己），最深 10 层防环。"""
    out: List[str] = []
    cur = parents.get(tag) or ""
    for _ in range(10):
        if not cur or cur == tag or cur in out:
            break
        out.append(cur)
        cur = parents.get(cur) or ""
    return out


def descendants(tag: str, parents: Dict[str, str]) -> Set[str]:
    """取全部后代（不含自己）。"""
    out: Set[str] = set()
    frontier = [tag]
    for _ in range(10):
        nxt: List[str] = []
        for parent in frontier:
            for child, p in parents.items():
                if p == parent and child not in out and child != tag:
                    out.add(child)
                    nxt.append(child)
        if not nxt:
            break
        frontier = nxt
    return out


def expand(selected: Iterable[str], parents: Optional[Dict[str, str]] = None) -> Set[str]:
    """把选中的标签展开为「自身 + 全部后代」，用于命中判定。"""
    p = _load() if parents is None else parents
    out: Set[str] = set()
    for s in selected:
        s = str(s).strip()
        if not s:
            continue
        out.add(s)
        out |= descendants(s, p)
    return out


def to_tree(parents: Optional[Dict[str, str]] = None) -> List[dict]:
    """转成嵌套结构 [{name, children:[...]}]，供界面树控件直接渲染。"""
    p = _load() if parents is None else parents
    nodes: Dict[str, dict] = {}

    def node(name: str) -> dict:
        if name not in nodes:
            nodes[name] = {"name": name, "children": []}
        return nodes[name]

    for child, parent in p.items():
        node(child)
        if parent:
            node(parent)
    roots = []
    for name, _n in nodes.items():
        parent = p.get(name) or ""
        if parent and parent in nodes:
            nodes[parent]["children"].append(_n)
        else:
            roots.append(_n)
    return roots


# ------------------------------ 持久化 ------------------------------
def set_parent(tag: str, parent: str = "") -> None:
    """设置标签的父级（parent 为空表示挂到根）。"""
    with _lock:
        tag = str(tag or "").strip()
        if not tag:
            return
        parent = str(parent or "").strip()
        if parent == tag:     # 自环直接拒绝
            return
        _load()[tag] = parent
        _save()


def get_parent(tag: str) -> str:
    with _lock:
        return _load().get(str(tag), "")


def all_relations() -> Dict[str, str]:
    with _lock:
        return dict(_load())


def reset_cache_for_tests() -> None:
    global _store
    with _lock:
        _store = None
