# -*- coding: utf-8 -*-
"""整体检查：多哈希加权距离 与 pHash 分桶剪枝是否自洽。

`find_groups` 第一阶段按 **pHash 位** 分桶（鸽巢原理：band 数 > threshold
时，pHash 距离 <= threshold 的两图必共享某个 band）。但真正判定用的是
**三哈希加权距离** = 0.5*d_p + 0.2*d_a + 0.3*d_d。

于是存在这种情况：aHash/dHash 完全一致、pHash 每个 band 各差 1 位，
加权距离只有 0.5*8 = 4（<= threshold 8，应该并组），却因为没有任何
pHash band 相同而根本不进入比较 —— 漏并。
"""
from types import SimpleNamespace

import numpy as np

from src.core.preprocessing.deduplication import PHash, find_groups
from src.core.preprocessing.multihash import weighted_distance


def _rec(phash, ahash, dhash):
    return SimpleNamespace(phash=phash, ahash=ahash, dhash=dhash, path="x.jpg")


def test_multihash_weighted_pair_not_lost_by_phash_bucketing():
    zero = PHash(np.zeros(64, dtype=bool))
    bits = np.zeros(64, dtype=bool)
    for lo in range(0, 64, 8):      # threshold=8 → band_size=8，共 8 个 band
        bits[lo] = True             # 每个 band 恰好差 1 位
    other = PHash(bits)

    a, b = _rec(zero, zero, zero), _rec(other, zero, zero)
    assert weighted_distance((a.phash, a.ahash, a.dhash),
                             (b.phash, b.ahash, b.dhash)) == 4.0

    groups = find_groups([a, b], threshold=8)
    assert groups == [[0, 1]], (
        f"加权距离 4 <= 8 却分成 {groups}：pHash 分桶把这对筛掉了")
