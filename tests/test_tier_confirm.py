"""「精选确认制」测试：归档前用户勾选决定精选，控制器按勾选过滤 tier1。"""
from src.app.controllers.analysis_controller import _filter_tier1_by_confirm
from src.core.record import PhotoRecord


def _rec(path, score):
    return PhotoRecord(path=path, total_score=score, ai={"category": "风景"})


def test_none_keeps_ai_default():
    """picked=None = 跳过确认 → tier1 原样（按 AI 推荐）。"""
    a, b = _rec("/p/a.jpg", 90.0), _rec("/p/b.jpg", 80.0)
    assert _filter_tier1_by_confirm([a, b], None) == [a, b]


def test_unchecked_records_are_dropped():
    """取消勾选的记录被剔除，保留项的顺序不变。"""
    a, b, c = _rec("/p/a.jpg", 90.0), _rec("/p/b.jpg", 80.0), _rec("/p/c.jpg", 70.0)
    out = _filter_tier1_by_confirm([a, b, c], ["/p/b.jpg", "/p/c.jpg"])
    assert out == [b, c]


def test_empty_selection_clears_tier1():
    """全不选 → 精选为空（用户有权一张都不选，归档不写精选目录内容）。"""
    a = _rec("/p/a.jpg", 90.0)
    assert _filter_tier1_by_confirm([a], []) == []


def test_identity_not_equality():
    """字段相同但路径不同的记录互不误伤（按 path 过滤，不按 dataclass 相等）。"""
    a = _rec("/p/a.jpg", 90.0)
    twin = _rec("/p/twin.jpg", 90.0)   # 与 a 全字段相同
    out = _filter_tier1_by_confirm([a, twin], ["/p/twin.jpg"])
    assert out == [twin]
