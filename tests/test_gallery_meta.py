"""智能相册数据层测试：GPS 解析、坐标格式、类别提取。"""
from src.core.gallery_meta import (
    _dms_to_deg, category_of, coord_text, has_gps_value, map_url,
)


def test_dms_to_deg_basic():
    # 39°54.5′ → 39.9083…，N 为正
    v = [(39, 1), (54, 1), (30, 1)] if False else [(39, 1), (54, 1), (30, 1)]
    assert abs(_dms_to_deg([(39, 1), (54, 1), (30, 1)], "N") - 39.908333) < 1e-4


def test_dms_to_deg_south_west_negative():
    assert _dms_to_deg([(116, 1), (23, 1), (29, 1)], "W") < 0
    assert _dms_to_deg([(33, 1), (0, 1), (0, 1)], "S") < 0


def test_dms_to_deg_garbage_returns_none():
    assert _dms_to_deg("x", "N") is None
    assert _dms_to_deg([(999, 1)], "N") is None   # 越界


def test_has_gps_value():
    assert has_gps_value((39.9, 116.4))
    assert not has_gps_value("")
    assert not has_gps_value(None)


def test_coord_text_and_map_url():
    assert "N" in coord_text(39.9042, 116.4074)
    url = map_url(39.9042, 116.4074)
    assert "lat=39.9042" in url and "lng=116.4074" in url


def test_category_of_handles_garbage():
    assert category_of({"category": "人像"}) == "人像"
    assert category_of({"category": None}) == ""
    assert category_of(None) == ""
