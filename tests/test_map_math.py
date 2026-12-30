"""地图瓦片坐标数学离线测试（纯函数，不联网）。"""
import math

from src.app.widgets.map_picker import deg2num, num2deg


def test_origin_at_z0():
    x, y = deg2num(0.0, 0.0, 0)
    assert abs(x - 0.5) < 1e-9
    assert abs(y - 0.5) < 1e-9


def test_roundtrip_various():
    for lat in (-60.0, -10.123, 0.0, 35.681, 78.0):
        for lon in (-170.0, -33.3, 0.0, 116.4, 150.0):
            for z in (3, 8, 12, 18):
                x, y = deg2num(lat, lon, z)
                rlat, rlon = num2deg(x, y, z)
                assert abs(rlat - lat) < 1e-6, (lat, lon, z, rlat)
                assert abs(rlon - lon) < 1e-6, (lat, lon, z, rlon)


def test_known_beijing():
    # 北京天安门约 (39.9087, 116.3975) 在 z=12 应落在正确的瓦片坐标区间
    x, y = deg2num(39.9087, 116.3975, 12)
    assert 3300 < x < 3450
    assert 1500 < y < 1650


def test_zoom_doubles_resolution():
    x0, y0 = deg2num(30.0, 104.0, 5)
    x1, y1 = deg2num(30.0, 104.0, 6)
    assert abs(x1 - 2 * x0) < 1e-9
    assert abs(y1 - 2 * y0) < 1e-9
