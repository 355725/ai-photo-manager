"""ORB + RANSAC 几何一致性校验（借鉴 pianke-desktop 的「几何校验」思路）。

多哈希加权解决「颜色/构图相近但内容不同」的误判，但还差一步：两图哈希相近
只说明「像素统计像」，未必是「同一个场景」。ORB 抽取关键点 + 描述子，用
RANSAC 估单应矩阵（homography）——若两图能找到足够多的**几何一致**匹配点，
才确认是同一场景；否则即便哈希相近也只是「像」，应拆开（这正是 pianke 用几何
校验挡住的误并）。

保守原则：本函数只会在「哈希说相似、几何说不像」时返回 False（拆组），
其余情况（无法取特征 / 图太小 / 解码失败）一律返回 None，交由哈希决定，
绝不主动并组。这样几何校验只会**减少误并**，不会**制造漏并**，召回率有保障。

仅对真实存在、尺寸足够的图生效；RAW/极小图返回 None（不拆组）。
"""
from collections import OrderedDict
from PIL import Image
from typing import Optional

import numpy as np

try:
    import cv2
except ImportError:  # 极少数无 cv2 的环境：降级为「不校验」，不影响去重主流程
    cv2 = None

_CACHE_MAX = 4096
_MISSING = object()
_cache = OrderedDict()

_MIN_DIM = 64          # 短边小于此值的图特征太少，几何校验无意义 → None
_NFEATURES = 500      # ORB 取点上限，平衡精度与速度
_RATIO = 0.75         # Lowe 比率测试阈值
_RANSAC_REPROJ = 5.0  # RANSAC 重投影误差阈值（像素）


def _cache_get(key):
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    return _MISSING


def _cache_put(key, val) -> None:
    _cache[key] = val
    _cache.move_to_end(key)
    while len(_cache) > _CACHE_MAX:
        _cache.pop(next(iter(_cache)))


def _load_gray(path: str) -> Optional[np.ndarray]:
    """用 PIL 解码（兼容 RAW 内嵌缩略图等），转灰度并缩到最长边 <=512。

    返回 uint8 灰度数组；任何失败返回 None。ORB 在 512px 上已足够稳，
    不必解码全分辨率（RAW 全解码是秒级的）。
    """
    from src.core.image_io import load_image
    try:
        with load_image(path) as im:
            g = im.convert("L")
            w, h = g.size
            longest = max(w, h)
            if longest > 512:
                scale = 512.0 / longest
                g = g.resize((max(1, int(w * scale)), max(1, int(h * scale))),
                             Image.LANCZOS)
            return np.asarray(g, dtype=np.uint8)
    except Exception:
        return None


def orb_consistent(a: str, b: str, *,
                   min_inliers: int = 10,
                   min_match_ratio: float = 0.3) -> Optional[bool]:
    """两图是否同一场景（几何一致）。返回 True/False/None（None=无法判定，不拆组）。

    a, b 为图片路径。判定：
    - ORB 好匹配点 < min_inliers → None（特征不足，无法几何判定）。
    - 好匹配够多但 RANSAC 内点 < max(min_inliers, 比例*好匹配数) → False（拆组）。
    - 内点达标 → True。
    """
    if cv2 is None:
        return None
    import os
    ka, kb = os.path.abspath(a), os.path.abspath(b)
    key = (ka, kb) if ka <= kb else (kb, ka)
    cached = _cache_get(key)
    if cached is not _MISSING:
        return cached

    g1, g2 = _load_gray(a), _load_gray(b)
    if g1 is None or g2 is None:
        _cache_put(key, None)
        return None
    if min(g1.shape) < _MIN_DIM or min(g2.shape) < _MIN_DIM:
        _cache_put(key, None)
        return None

    try:
        orb = cv2.ORB_create(nfeatures=_NFEATURES)
        kp1, des1 = orb.detectAndCompute(g1, None)
        kp2, des2 = orb.detectAndCompute(g2, None)
    except Exception:
        _cache_put(key, None)
        return None
    if des1 is None or des2 is None or len(des1) < 2 or len(des2) < 2:
        _cache_put(key, None)
        return None

    try:
        bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
        matches = bf.knnMatch(des1, des2, k=2)
    except Exception:
        _cache_put(key, None)
        return None

    # knnMatch(k=2) 并不保证每个查询都有 2 个邻居（特征太少 / 描述子重复时
    # 可能返回 0 或 1 个）。裸解包 `for m, n in matches` 会抛 ValueError，
    # 直接把调用它的 find_groups / 去重流程打断。
    good = []
    for pair in matches:
        if len(pair) < 2:
            continue
        m, n = pair
        if m.distance < _RATIO * n.distance:
            good.append(m)
    if len(good) < min_inliers:
        # 能匹配的点太少：不足以支撑几何判定，保守不拆组（保召回）
        _cache_put(key, None)
        return None

    src = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    try:
        M, mask = cv2.findHomography(src, dst, cv2.RANSAC, _RANSAC_REPROJ)
    except Exception:
        _cache_put(key, None)
        return None
    if M is None or mask is None:
        _cache_put(key, False)
        return False

    inliers = int(np.sum(mask))
    need = max(min_inliers, int(round(min_match_ratio * len(good))))
    result = inliers >= need
    _cache_put(key, result)
    return result
