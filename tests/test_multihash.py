"""多哈希（pHash + aHash + dHash）加权相似度单元测试。

验证：三哈希算法正确、加权距离落在 0..64 尺度、记录缺字段时 record_multihash 返回 None、
find_groups 在带/不带多哈希时都能正确聚类（向后兼容）。
"""
import os
import shutil
import tempfile

import numpy as np
import pytest
from PIL import Image

from src.core.preprocessing.deduplication import PHash, find_groups
from src.core.preprocessing.multihash import (
    N_BITS, WEIGHTS, compute_multihash, record_multihash, weighted_distance,
)
from src.core.record import PhotoRecord


def _mk(path, color=(120, 120, 120), noise=False, size=(200, 150)):
    if noise:
        arr = np.random.RandomState(1).randint(0, 255, (size[1], size[0], 3), dtype=np.uint8)
        Image.fromarray(arr).save(path)
    else:
        Image.new("RGB", size, color).save(path)


@pytest.fixture
def tmp():
    d = tempfile.mkdtemp()
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _mkrec(path):
    r = PhotoRecord(path=path)
    r.phash, r.ahash, r.dhash = compute_multihash(path)
    return r


def _noise(path, seed, size=(200, 150)):
    """带纹理的噪声图（pHash 对纯色图会塌成全 0，必须用纹理图才有区分度）。"""
    rng = np.random.RandomState(seed)
    arr = rng.randint(0, 255, (size[1], size[0], 3), dtype=np.uint8)
    Image.fromarray(arr).save(path)


def test_identical_images_all_three_hashes_equal(tmp):
    """同一张图（两份）三哈希完全一致 → 加权距离 0。"""
    p1 = os.path.join(tmp, "a.jpg")
    p2 = os.path.join(tmp, "a2.jpg")
    _mk(p1)
    _mk(p2)
    m1 = compute_multihash(p1)
    m2 = compute_multihash(p2)
    assert all(x - y == 0 for x, y in zip(m1, m2))
    assert weighted_distance(m1, m2) == 0.0


def test_compute_returns_three_64bit_hashes(tmp):
    p = os.path.join(tmp, "a.jpg")
    _mk(p)
    ph, ah, dh = compute_multihash(p)
    assert len(ph._bits) == N_BITS
    assert len(ah._bits) == N_BITS
    assert len(dh._bits) == N_BITS


def test_different_images_far_apart(tmp):
    """纯色图 vs 随机噪声图：三哈希加权距离应明显偏大。"""
    p1 = os.path.join(tmp, "solid.jpg")
    p2 = os.path.join(tmp, "noise.jpg")
    _mk(p1, color=(10, 200, 30))
    _mk(p2, noise=True)
    d = weighted_distance(compute_multihash(p1), compute_multihash(p2))
    assert d > 20.0, f"不同图距离应很大，实际 {d}"


def test_weighted_distance_bounds_and_weights():
    """加权距离在 0..64，且权重和为 1。"""
    assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9
    zero = PHash(np.zeros(N_BITS, dtype=bool))
    ones = PHash(np.ones(N_BITS, dtype=bool))
    assert weighted_distance((zero, zero, zero), (ones, ones, ones)) == N_BITS
    # 仅 pHash 差 10 位、其余相同 → 距离 = 0.5 * 10 = 5
    ten = PHash(np.zeros(N_BITS, dtype=bool))
    ten._bits[0:10] = True
    d = weighted_distance((ten, zero, zero), (zero, zero, zero))
    assert abs(d - (WEIGHTS["phash"] * 10)) < 1e-9


def test_record_multihash_fallback_when_missing():
    """记录缺 ahash/dhash 时 record_multihash 返回 None（交由 find_groups 回退）。"""

    class _R:
        phash = None
        ahash = None
        dhash = None

    assert record_multihash(_R()) is None
    r = _R()
    r.phash = PHash(np.zeros(N_BITS, dtype=bool))
    assert record_multihash(r) is None          # 只设了 phash，仍缺多哈希
    r.ahash = PHash(np.zeros(N_BITS, dtype=bool))
    r.dhash = PHash(np.zeros(N_BITS, dtype=bool))
    assert record_multihash(r) is not None


def test_find_groups_uses_multihash_when_present(tmp):
    """带多哈希的记录：相同图归一组、不同图不并（多哈希路径）。

    注意用噪声图而非纯色图：pHash/aHash/dHash 对纯色图都会塌成全 0，
    任何两张纯色图哈希距离都是 0，无法区分——这是感知哈希的固有性质。
    """
    p1 = os.path.join(tmp, "a.png")
    p2 = os.path.join(tmp, "a2.png")
    p3 = os.path.join(tmp, "diff.png")
    _noise(p1, seed=1)
    _noise(p2, seed=1)   # 与 p1 完全相同
    _noise(p3, seed=2)   # 不同纹理
    recs = [_mkrec(p1), _mkrec(p2), _mkrec(p3)]
    groups = find_groups(recs, 8)
    pair = [g for g in groups if 0 in g and 1 in g]
    assert pair, "相同图（同种子）应归同组"
    assert 2 not in pair[0], "不同噪声图不应并入同组"


def test_find_groups_multihash_matches_bruteforce():
    """随机三哈希下，分桶剪枝必须覆盖全部达标对（不得漏判）。"""
    rng = np.random.default_rng(20261014)
    recs = []
    for _ in range(150):
        arr = rng.integers(0, 2, N_BITS).astype(bool)
        r = PhotoRecord(path="x")
        ph = PHash(arr)
        r.phash = ph
        # 派生 ahash/dhash：翻若干位制造近邻结构
        a = arr.copy(); d = arr.copy()
        for pos in rng.choice(N_BITS, size=int(rng.integers(0, 16)), replace=False):
            a[pos] = not a[pos]
        for pos in rng.choice(N_BITS, size=int(rng.integers(0, 16)), replace=False):
            d[pos] = not d[pos]
        r.ahash = PHash(a); r.dhash = PHash(d)
        recs.append(r)

    def brute():
        pairs = set()
        for i in range(len(recs)):
            for j in range(i + 1, len(recs)):
                if weighted_distance(record_multihash(recs[i]),
                                     record_multihash(recs[j])) <= 8:
                    pairs.add((i, j))
        return pairs

    got = set()
    for g in find_groups(recs, 8):
        for a in range(len(g)):
            for b in range(a + 1, len(g)):
                got.add((g[a], g[b]))
    # 完全连接不变量：同组内每对都必须真实 <= threshold（不得误并）
    assert got <= brute(), f"出现误并（组内存在距离 > threshold 的对）：{got - brute()}"


def test_find_groups_fallback_without_multihash_still_works():
    """记录只带 phash（无 ahash/dhash）时回退单 pHash，行为不变。"""
    a = PHash(np.zeros(N_BITS, dtype=bool))
    b = a  # 完全相同 → 距离 0
    recs = [PhotoRecord(path="x"), PhotoRecord(path="y")]
    recs[0].phash = a
    recs[1].phash = b
    assert find_groups(recs, 8) == [[0, 1]]


def test_orb_gate_splits_when_geo_inconsistent(tmp, monkeypatch):
    """orb_verify=True 且几何校验判 False（不像同一场景）→ 即便哈希完全相同也拆开。"""
    import src.core.preprocessing.geo_verify as gv
    p1 = os.path.join(tmp, "a.png")
    p2 = os.path.join(tmp, "a2.png")
    _noise(p1, 1)
    _noise(p2, 1)
    recs = [_mkrec(p1), _mkrec(p2)]
    monkeypatch.setattr(gv, "orb_consistent", lambda a, b: False)
    groups = find_groups(recs, 8, orb_verify=True)
    assert groups == [[0], [1]], "几何不一致必须拆组（只减误并）"


def test_orb_gate_merges_when_inconclusive(tmp, monkeypatch):
    """orb_verify=True 但几何校验返回 None（无法判定）→ 不拆组，按哈希并。"""
    import src.core.preprocessing.geo_verify as gv
    p1 = os.path.join(tmp, "a.png")
    p2 = os.path.join(tmp, "a2.png")
    _noise(p1, 1)
    _noise(p2, 1)
    recs = [_mkrec(p1), _mkrec(p2)]
    monkeypatch.setattr(gv, "orb_consistent", lambda a, b: None)
    groups = find_groups(recs, 8, orb_verify=True)
    assert groups == [[0, 1]], "无法判定时应保召回、不拆组"
