# -*- coding: utf-8 -*-
"""自建相册（虚拟相册）存储层：跨目录挑照片组一册，只记路径、不动文件。"""
import json

import pytest

from src.core import virtual_albums as va


@pytest.fixture
def store(tmp_path):
    f = tmp_path / "virtual_albums.json"
    va._store_path = lambda: str(f)
    va.reset_cache_for_tests()
    yield str(f)
    va.reset_cache_for_tests()


def test_create_and_list(store):
    assert va.create("2026 夏天") is True
    assert va.create("2026 夏天") is False, "重名不该再建一本"
    assert va.create("   ") is False, "空名不算一本册"
    assert va.names() == ["2026 夏天"]
    assert va.get("2026 夏天")["paths"] == []
    assert va.get("不存在") is None


def test_add_paths_dedupes(store, tmp_path):
    a = str(tmp_path / "a.jpg")
    b = str(tmp_path / "b.jpg")
    va.create("册")
    assert va.add_paths("册", [a, b, a]) == 2, "同一张重复传入只算一次"
    assert va.add_paths("册", [a]) == 0, "已在册里不再新增"
    assert va.add_paths("册", [a, b, a]) == 0
    assert va.get("册")["paths"] == [a, b]
    assert va.add_paths("没有这本册", [a]) == 0


def test_persisted_to_disk(store, tmp_path):
    a = str(tmp_path / "a.jpg")
    va.create("册")
    va.add_paths("册", [a])
    with open(store, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data[0]["name"] == "册" and data[0]["paths"] == [a]
    va.reset_cache_for_tests()
    assert va.get("册")["paths"] == [a], "重开（新进程）也要读得到"


def test_rename_and_delete(store):
    va.create("甲")
    va.create("乙")
    assert va.rename("甲", "丙") is True
    assert va.names() == ["丙", "乙"]
    assert va.rename("丙", "乙") is False, "改名撞车要拒绝"
    assert va.rename("丙", "") is False
    assert va.rename("不存在", "x") is False
    assert va.delete("丙") is True
    assert va.delete("丙") is False
    assert va.names() == ["乙"]


def test_remove_paths_and_cover_reset(store, tmp_path):
    a, b = str(tmp_path / "a.jpg"), str(tmp_path / "b.jpg")
    va.create("册")
    va.add_paths("册", [a, b])
    va.set_cover("册", a)
    assert va.get("册")["cover"] == a
    assert va.remove_paths("册", [a]) == 1
    assert va.get("册")["paths"] == [b]
    assert va.get("册")["cover"] == "", "封面被移出 → 回到自动挑"
    assert va.remove_paths("册", [a]) == 0, "已经不在册里了"


def test_pin_and_move(store):
    for n in ("A", "B", "C"):
        va.create(n)
    assert va.set_pinned("C", True) is True
    assert va.get("C")["pinned"] is True
    assert va.move("C", -1) is True
    assert va.names() == ["A", "C", "B"]
    assert va.move("A", -1) is True and va.names() == ["A", "C", "B"], "已在最前 → 不动"
    assert va.move("B", +1) is True and va.names() == ["A", "C", "B"], "已在最后 → 不动"
    assert va.move("不存在", -1) is False


def test_existing_paths_filters_missing(store, tmp_path):
    """盘没挂/文件被删 → 不列出来；但存档不动，盘挂回来照片自己回来。"""
    real = tmp_path / "real.jpg"
    real.write_bytes(b"x")
    ghost = str(tmp_path / "gone.jpg")
    va.create("册")
    va.add_paths("册", [str(real), ghost])
    assert va.existing_paths("册") == [str(real)]
    assert va.get("册")["paths"] == [str(real), ghost], "存档保留，不做破坏性清理"


def test_broken_json_is_ignored(store):
    with open(store, "w", encoding="utf-8") as f:
        f.write("{不是列表}")
    assert va.list_albums() == []
    with open(store, "w", encoding="utf-8") as f:
        f.write(json.dumps([{"paths": ["/x.jpg"]},            # 缺 name → 丢
                            "字符串条目",                       # 非字典 → 丢
                            {"name": "好册", "paths": ["/a.jpg", "/a.jpg", 5]}]))
    va.reset_cache_for_tests()
    albums = va.list_albums()
    assert [e["name"] for e in albums] == ["好册"]
    assert albums[0]["paths"] == ["/a.jpg"], "册内去重 + 非字符串路径丢掉"
    assert albums[0]["pinned"] is False and albums[0]["cover"] == ""
