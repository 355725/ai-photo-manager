"""ORB + RANSAC 几何一致性校验单元测试。

核心不变量：orb_consistent 只在「哈希相近、几何却不像」时返回 False（拆组），
其余一律 None（不拆组），绝不主动并组。用噪声图（特征充足）验证 True/False/None
三种结果都能稳定产出且不崩溃。
"""
import os
import shutil
import tempfile

import numpy as np
import pytest
from PIL import Image

from src.core.preprocessing.geo_verify import orb_consistent


@pytest.fixture
def tmp():
    d = tempfile.mkdtemp()
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _noise(path, seed, size=(300, 220)):
    rng = np.random.RandomState(seed)
    arr = rng.randint(0, 255, (size[1], size[0], 3), dtype=np.uint8)
    Image.fromarray(arr).save(path)  # PNG 无损，保证两张「相同」图像素一致


def test_identical_images_consistent(tmp):
    """两张完全相同的噪声图：ORB 应有大量几何一致匹配 → True。"""
    p1 = os.path.join(tmp, "n1.png")
    p2 = os.path.join(tmp, "n2.png")
    _noise(p1, seed=1)
    _noise(p2, seed=1)
    assert orb_consistent(p1, p2) is True


def test_different_images_not_consistent(tmp):
    """不同噪声图：即便某些特征偶合，也不该被判为同一场景（返回 None 或 False）。"""
    p1 = os.path.join(tmp, "n1.png")
    p2 = os.path.join(tmp, "n2.png")
    _noise(p1, seed=1)
    _noise(p2, seed=999)
    res = orb_consistent(p1, p2)
    assert res is not True, f"不同图不该被判几何一致，实际 {res}"


def test_tiny_image_inconclusive(tmp):
    """短边 < 64px 的图特征太少 → None（不拆组、不崩溃）。"""
    p = os.path.join(tmp, "tiny.png")
    arr = np.random.RandomState(2).randint(0, 255, (32, 48, 3), dtype=np.uint8)
    Image.fromarray(arr).save(p)
    assert orb_consistent(p, p) is None


def test_missing_path_inconclusive():
    """路径不存在：返回 None 而非抛异常。"""
    assert orb_consistent("/no/such/a.png", "/no/such/b.png") is None


def test_result_is_cached_and_stable(tmp):
    """同输入多次调用结果一致（含缓存命中路径）。"""
    p1 = os.path.join(tmp, "n1.png")
    p2 = os.path.join(tmp, "n2.png")
    _noise(p1, seed=1)
    _noise(p2, seed=1)
    r1 = orb_consistent(p1, p2)
    r2 = orb_consistent(p1, p2)
    assert r1 is r2 is True
