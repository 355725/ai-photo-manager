"""标签层级树单测：祖先/后代、选中展开、成树、持久化、防自环。"""
import json

import pytest

from src.core import keyword_tree as kt


PARENTS = {"旅行": "", "江西": "旅行", "庐山": "江西", "海": "旅行"}


def test_descendants_and_ancestors():
    assert kt.descendants("旅行", PARENTS) == {"江西", "庐山", "海"}
    assert kt.descendants("江西", PARENTS) == {"庐山"}
    assert kt.ancestors("庐山", PARENTS) == ["江西", "旅行"]


def test_expand_includes_self_and_descendants():
    assert kt.expand(["旅行"], PARENTS) == {"旅行", "江西", "庐山", "海"}
    assert kt.expand(["江西"], PARENTS) == {"江西", "庐山"}


def test_to_tree_nesting():
    tree = kt.to_tree(PARENTS)
    assert len(tree) == 1
    root = tree[0]
    assert root["name"] == "旅行"
    kids = {c["name"] for c in root["children"]}
    assert kids == {"江西", "海"}
    jx = next(c for c in root["children"] if c["name"] == "江西")
    assert [c["name"] for c in jx["children"]] == ["庐山"]


def test_cycle_is_bounded():
    cyclic = {"a": "b", "b": "a"}
    assert kt.ancestors("a", cyclic) == ["b"]
    assert "a" in kt.descendants("b", cyclic)


@pytest.fixture
def tmp_store(tmp_path):
    f = tmp_path / "keyword_tree.json"
    kt._store_path = lambda: str(f)
    kt.reset_cache_for_tests()
    yield str(f)
    kt.reset_cache_for_tests()


def test_set_get_parent_persists(tmp_store):
    kt.set_parent("江西", "旅行")
    assert kt.get_parent("江西") == "旅行"
    with open(tmp_store, "r", encoding="utf-8") as fh:
        assert json.load(fh)["江西"] == "旅行"
    kt.reset_cache_for_tests()
    assert kt.get_parent("江西") == "旅行"


def test_self_parent_rejected(tmp_store):
    kt.set_parent("旅行", "旅行")
    assert kt.get_parent("旅行") == ""


def test_expand_defaults_to_store(tmp_store):
    kt.set_parent("江西", "旅行")
    kt.set_parent("庐山", "江西")
    assert kt.expand(["旅行"]) == {"旅行", "江西", "庐山"}
