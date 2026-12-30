"""多哈希感知相似度（借鉴 pianke-desktop 的「多哈希加权」思路）。

单 pHash 对「颜色/构图相近但内容不同」的图容易误判相似（反之亦然）。
改用 pHash + aHash + dHash 三哈希加权，比任意单哈希更稳：
- pHash：DCT 低频，对压缩/缩放/微调最鲁棒（权重最高）。
- dHash：相邻列梯度，对结构/边缘敏感，能抓构图差异。
- aHash：整图均值，速度快、对全局色调变化敏感。

三哈希都从同一张（已缩放的灰度）图算出，**只解码一次**；全部纯 numpy/PIL，
不引入 scipy / PyWavelets / imagehash —— 否则打包体积会多出约 30MB，
`check_bundle_deps.py` 守卫会直接判失败。（pianke 用的是 4 哈希，其中小波哈希
需要 PyWavelets，本机被守卫禁止，故只取纯 numpy 可实现的三种。）

加权距离刻意保持在 0..64 尺度（与单 pHash Hamming 一致），这样
`deduplication.DEDUP_LEVELS` 里的阈值（3/5/8/12）无需重标就能直接套用。
"""
from io import BytesIO

import numpy as np
from PIL import Image

from src.core.image_io import load_image, make_thumbnail

# 注意：PHash / phash_from_image 改在用到它们的函数内部惰性 import，避免与
# deduplication（它又 import 本模块）形成循环依赖。

DEFAULT_HASH_SIZE = 8
N_BITS = DEFAULT_HASH_SIZE * DEFAULT_HASH_SIZE  # 64

# 权重和为 1；pHash 鲁棒性最高给最大权重
WEIGHTS = {"phash": 0.5, "ahash": 0.2, "dhash": 0.3}


def ahash_from_image(im, hash_size: int = DEFAULT_HASH_SIZE):
    """平均哈希：缩到 hash_size² 灰度图，逐像素与整体均值比较。"""
    from src.core.preprocessing.deduplication import PHash
    gray = im.convert("L").resize((hash_size, hash_size), Image.BILINEAR)
    arr = np.asarray(gray, dtype=np.float64)
    return PHash(arr > arr.mean())


def dhash_from_image(im, hash_size: int = DEFAULT_HASH_SIZE):
    """差异哈希：缩到 (hash_size+1)×hash_size 灰度图，相邻列比较生成 hash_size² 位。"""
    from src.core.preprocessing.deduplication import PHash
    gray = im.convert("L").resize((hash_size + 1, hash_size), Image.BILINEAR)
    arr = np.asarray(gray, dtype=np.float64)
    # 相邻列逐像素比较（水平梯度），比「行比较」更贴合常见构图差异
    diff = arr[:, 1:] > arr[:, :-1]
    return PHash(diff.flatten())


def multihash_from_image(im, hash_size: int = DEFAULT_HASH_SIZE):
    """从已加载 PIL 图一次性算三哈希，返回 (phash, ahash, dhash)。"""
    from src.core.preprocessing.deduplication import phash_from_image
    return (phash_from_image(im, hash_size),
            ahash_from_image(im, hash_size),
            dhash_from_image(im, hash_size))


def compute_multihash(path: str, hash_size: int = DEFAULT_HASH_SIZE):
    """读文件一次，算三哈希；失败抛异常（由调用方兜底）。"""
    im = load_image(path)
    try:
        return multihash_from_image(im, hash_size)
    finally:
        im.close()


def multihash_fast(path: str, hash_size: int = DEFAULT_HASH_SIZE):
    """优先用内嵌缩略图算三哈希（RAW 快 1~2 个数量级），失败再整幅解码。

    与 culling/session._phash_fast 同理：RAW 的 EXIF 缩略图足够算感知哈希，
    不必解码全分辨率。返回 (phash, ahash, dhash)；任何一步失败都回落到整幅解码。
    """
    try:
        data = make_thumbnail(path, size=128)
    except Exception:
        data = None
    if data:
        try:
            with Image.open(BytesIO(data)) as im:
                return multihash_from_image(im, hash_size)
        except Exception:
            pass
    return compute_multihash(path, hash_size)


def weighted_distance(mh_a, mh_b) -> float:
    """三哈希加权 Hamming 距离，落在 0..64 尺度（与单 pHash 阈值语义兼容）。

    mh_a / mh_b 均为 (phash, ahash, dhash) 三元组（PHash 对象）。
    每个 (x - y) 是 0..64 的整数 Hamming，加权求和后仍是 0..64（浮点）。
    """
    pa, aa, da = mh_a
    pb, ab, db = mh_b
    return (WEIGHTS["phash"] * (pa - pb)
            + WEIGHTS["ahash"] * (aa - ab)
            + WEIGHTS["dhash"] * (da - db))


def record_multihash(rec) -> tuple | None:
    """从 PhotoRecord 取出三哈希三元组；任一缺失返回 None（交由调用方回退单 pHash）。

    用 getattr 而非属性访问，确保旧记录/测试桩（只设了 phash）不会因缺字段而崩。
    """
    a = getattr(rec, "ahash", None)
    b = getattr(rec, "dhash", None)
    if rec.phash is not None and a is not None and b is not None:
        return (rec.phash, a, b)
    return None
