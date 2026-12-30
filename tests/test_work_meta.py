"""作品元数据数据层离线测试（不联网、不污染真实数据目录）。"""
import os

import pytest

from src.core import work_meta


@pytest.fixture
def tmp_store(tmp_path):
    f = tmp_path / "work_meta.json"
    work_meta._store_path = lambda: str(f)
    work_meta.reset_cache_for_tests()
    yield str(f)
    work_meta.reset_cache_for_tests()


def test_set_get_title_description(tmp_store):
    p = "/tmp/photo_a.jpg"
    assert work_meta.get_title(p) == ""
    work_meta.set_title(p, "晨雾山脊")
    work_meta.set_description(p, "日出前拍的")
    assert work_meta.get_title(p) == "晨雾山脊"
    assert work_meta.get_description(p) == "日出前拍的"


def test_location_roundtrip(tmp_store):
    p = "/tmp/photo_b.jpg"
    work_meta.set_location(p, 30.0, 104.0, "成都")
    loc = work_meta.get_location(p)
    assert loc == (30.0, 104.0, "成都")
    work_meta.clear_location(p)
    assert work_meta.get_location(p) is None


def test_set_location_invalid_raises(tmp_store):
    p = "/tmp/photo_c.jpg"
    with pytest.raises(ValueError):
        work_meta.set_location(p, 999.0, 0.0)
    with pytest.raises(ValueError):
        work_meta.set_location(p, 0.0, 999.0)


def test_has_work(tmp_store):
    p = "/tmp/photo_d.jpg"
    assert not work_meta.has_work(p)
    work_meta.set_title(p, "x")
    assert work_meta.has_work(p)
    work_meta.set_title(p, "  ")
    assert not work_meta.has_work(p)
    work_meta.set_description(p, "y")
    assert work_meta.has_work(p)


def test_persistence_across_cache_reset(tmp_store):
    p = "/tmp/photo_e.jpg"
    work_meta.set_title(p, "持久标题")
    work_meta.set_location(p, 25.0, 102.0, "云南")
    # 模拟进程重启：清空内存缓存，应从磁盘读回
    work_meta.reset_cache_for_tests()
    assert work_meta.get_title(p) == "持久标题"
    loc = work_meta.get_location(p)
    assert loc[0] == 25.0 and loc[1] == 102.0 and loc[2] == "云南"
    assert os.path.isfile(tmp_store)


def test_set_work_batch(tmp_store):
    p = "/tmp/photo_f.jpg"
    work_meta.set_work(p, title="T", description="D", location={"lat": 1.0, "lon": 2.0})
    m = work_meta.get(p)
    assert m["title"] == "T" and m["description"] == "D"
    assert m["location"]["lat"] == 1.0
    # 只更新部分字段应保留其余
    work_meta.set_work(p, title="T2")
    m = work_meta.get(p)
    assert m["title"] == "T2" and m["description"] == "D"


def test_all_with_location(tmp_store):
    work_meta.set_location("/tmp/x1.jpg", 10.0, 20.0, "A")
    work_meta.set_location("/tmp/x2.jpg", 30.0, 40.0, "B")
    rows = work_meta.all_with_location()
    assert len(rows) == 2
    assert {r[3] for r in rows} == {"A", "B"}
