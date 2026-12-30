"""去重与相似检测。

- 精确去重：文件 MD5 完全一致。
- 相似检测：感知哈希（pHash）Hamming 距离，低于阈值视为同一场景的不同拍。
- 连拍合并：EXIF 拍摄时间相差不到 burst_window 秒的照片，用放宽（×2）的
  阈值再补一轮合并——pHash 抓不住的「同场景不同构图连拍」靠时间兜住，
  但时间近而画面完全不同的不并，避免误杀。

pHash 用纯 numpy 实现 DCT-II（与 imagehash.phash 算法一致），
避免引入 scipy / PyWavelets 依赖，显著减小打包体积。

档位语义化（每档 = pHash 阈值 + 连拍时间窗 的组合策略）：
    关闭        不做相似去重（MD5 精确去重仍执行）
    仅完全重复  阈值 3，无连拍窗口 —— 只并几乎逐位相同的图
    连拍精简    阈值 5 + 3 秒连拍窗 —— 主要用于清连拍
    同场景去重  阈值 8 + 3 秒连拍窗（默认）
    大扫除      阈值 12 + 5 秒连拍窗 —— 尽量把同场景都并起来
"""
import hashlib
from datetime import datetime

import numpy as np
from PIL import Image

from src.core.image_io import load_image
from src.core.preprocessing.multihash import record_multihash, weighted_distance

# 旧档位名 → 新档位名（旧版本设置里存的档位自动迁移，无需用户操作）
LEGACY_LEVEL_ALIASES = {
    "关闭": "关闭",
    "极严": "仅完全重复",
    "严格": "连拍精简",
    "标准": "同场景去重",
    "宽松": "大扫除",
    "极宽": "大扫除",
}

# 去重档位：键为 UI 展示名，值为 {pHash 阈值, 连拍时间窗(秒)}。
# 阈值越低越严格（只有极相似的才判重）；burst_window 为 0 表示不做连拍合并。
DEDUP_LEVELS = {
    "关闭": None,
    "仅完全重复": {"phash": 3, "burst_window": 0.0},
    "连拍精简": {"phash": 5, "burst_window": 3.0},
    "同场景去重": {"phash": 8, "burst_window": 3.0},
    "大扫除": {"phash": 12, "burst_window": 5.0},
}
DEFAULT_DEDUP_LEVEL = "同场景去重"

# 连拍窗口内的合并阈值 = pHash 阈值 × BURST_MULT（放宽，但不放松到无边）
BURST_MULT = 2.0

# EXIF DateTimeOriginal 的常见格式（Pillow / exifread 都按此产出）
_DATETIME_FORMATS = (
    "%Y:%m:%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
)


class PHash:
    """轻量感知哈希（替代 imagehash.ImageHash）。

    支持 -（Hamming 距离）、==、str()，算法与 imagehash.phash 一致。
    """
    __slots__ = ("_bits",)

    def __init__(self, bits):
        self._bits = np.asarray(bits, dtype=bool).flatten()

    def __sub__(self, other) -> int:
        return int(np.count_nonzero(self._bits != other._bits))

    def __eq__(self, other) -> bool:
        if not isinstance(other, PHash):
            return NotImplemented
        return self.__sub__(other) == 0

    def __hash__(self) -> int:
        return hash(self._bits.tobytes())

    def __str__(self) -> str:
        return "".join("1" if b else "0" for b in self._bits)


def _dct2(a: np.ndarray) -> np.ndarray:
    """2D DCT-II（未归一化），等价 scipy.fftpack.dct(type=2, norm=None)。"""
    n = a.shape[0]
    idx = np.arange(n)
    k = idx[:, None]
    c = 2.0 * np.cos(np.pi * k * (2 * idx + 1) / (2 * n))
    return c @ a @ c.T


def resolve_dedup_options(options: dict) -> dict | None:
    """从 options 解析去重策略；返回 None 表示不做相似去重。

    返回 {"phash": 阈值, "burst_window": 秒}。
    优先读 dedup_level（旧档位名自动迁移）；兼容旧的 phash_threshold 直填阈值。
    """
    level = options.get("dedup_level")
    if level is not None:
        level = LEGACY_LEVEL_ALIASES.get(level, level)
    if level is None:
        pt = options.get("phash_threshold")
        if pt is not None:
            return {"phash": int(pt), "burst_window": 0.0}
        level = DEFAULT_DEDUP_LEVEL
    cfg = DEDUP_LEVELS.get(level, DEDUP_LEVELS[DEFAULT_DEDUP_LEVEL])
    if cfg is None:
        return None
    return {"phash": int(cfg["phash"]), "burst_window": float(cfg["burst_window"])}


def resolve_dedup_threshold(options: dict) -> int | None:
    """兼容旧接口：只返回 pHash 阈值；None 表示不做相似去重。"""
    opts = resolve_dedup_options(options)
    return opts["phash"] if opts else None


def compute_md5(path: str, chunk: int = 65536) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def phash_from_image(im, hash_size: int = 8) -> PHash:
    """从已加载的 PIL 图像计算 pHash。

    与 compute_phash 算法完全一致，只是不负责读文件——供批量扫描复用，
    以便 RAW 直接传内嵌 JPEG 缩略图，省掉整幅解码（RAW 解码是秒级的）。
    """
    gray = im.convert("L").resize((hash_size * 4, hash_size * 4), Image.LANCZOS)
    pixels = np.asarray(gray, dtype=np.float64)
    dct = _dct2(pixels)
    low = dct[:hash_size, :hash_size]
    med = float(np.median(low))
    return PHash(low > med)


def compute_phash(path: str, hash_size: int = 8) -> PHash:
    """返回 PHash 对象（支持 - 运算符求 Hamming 距离）。

    与 imagehash.phash 算法一致：灰度 → 缩放到 (hash_size*4)² → DCT-II →
    取低频 hash_size² 系数与中位数比较成布尔位。
    像素加载统一走 image_io.load_image，RAW（NEF 等）也能正确计算。
    """
    im = load_image(path)
    try:
        return phash_from_image(im, hash_size)
    finally:
        im.close()


def _ceil_div(a: int, b: int) -> int:
    """向上取整的整数除法（参数均为正整数）。

    显式公式比 `-((-a) // b)` 更易读；分桶数量算错会直接导致漏判相似照片。
    """
    return (a + b - 1) // b


def _bits_array(phash) -> np.ndarray:
    """取出 PHash 的布尔位数组。"""
    return np.asarray(phash._bits, dtype=bool)


def _taken_timestamp(meta) -> float | None:
    """从 ImageMeta.exif 里解析拍摄时间 → Unix 秒；解析失败返回 None。"""
    try:
        raw = (meta.exif or {}).get("datetime_taken")
    except AttributeError:
        return None
    if not raw:
        return None
    s = str(raw).strip()
    for fmt in _DATETIME_FORMATS:
        try:
            return datetime.strptime(s, fmt).timestamp()
        except ValueError:
            continue
    return None


def find_groups(records, threshold: int = 8, burst_window: float = 0.0,
                burst_mult: float = BURST_MULT, orb_verify: bool = False):
    """对 records（含 'phash' PHash，可选 'ahash'/'dhash'）做相似聚类。

    返回若干分组，每组是 records 的下标列表。两图可进入同一组的基础是：
    - 多哈希加权距离 <= threshold（缺 ahash/dhash 时自动回退单 pHash Hamming），或
    - 拍摄时间相差 <= burst_window 秒 且加权距离 <= threshold×burst_mult（连拍判定）。

    orb_verify=True 时，对「哈希相近」的候选对再用 ORB+RANSAC 几何校验：几何不一致
    （False）则拆开（不并组），None（无法判定）不拆组，只减误并不增漏并。

    聚类语义：**完全连接（complete-linkage）**——最终每一组内的任意两图距离都
    <= threshold，不再像旧版单连接（并查集连通分量）那样因「a~b、b~c」就把
    a/b/c 强行并成一组（链式误并）。这对应 pianke-desktop 的「完整连接聚类」思路：
    同场景的多拍应能完全互相靠近，仅靠一张中间图搭桥、首尾其实很远的两张不应被误并。

    实现（三阶段）：
    1. 分桶剪枝（鸽巢原理，O(边)）：找出全部距离 <= threshold 的对，作为候选边。
    2. 单连接求连通分量：界定每个待精炼簇的范围（完全连接不会跨分量合并）。
    3. 在每个连通分量内跑完全连接凝聚：反复合并「簇间最大距离最小」且 <= threshold
       的两簇，直到不存在可合并对。结果是组内任一对都 <= threshold 的紧致分组。

    连拍合并作为第二阶段，在哈希聚类结果之上、对时间窗内且放宽阈值达标的两簇再做
    一次单连接合并（连拍本就是「放宽阈值的松弛」，沿用旧语义）。

    分桶剪枝原理见 _ceil_div / test_band_geometry_satisfies_pigeonhole：取
    B = threshold+1 个 band，距离 <= threshold 的两个哈希必共享至少一个 band，故只需
    在同 band 桶内两两比较，复杂度接近 O(n·桶内规模)。
    """
    valid = [i for i, r in enumerate(records) if getattr(r, "phash", None) is not None]
    if not valid:
        return []

    n_bits = int(_bits_array(records[valid[0]].phash).size)
    if threshold >= n_bits:
        # 阈值不小于位宽 → 任何两张图都同组，无需比较
        return [list(valid)]

    # 鸽巢原理（关键，务必按这个方向推导）：取 B = threshold + 1 个 band，宽度
    # w = ceil(n_bits / B)。若两个哈希在每个 band 都至少差 1 位，则总差异位 >= B =
    # threshold + 1 > threshold，与「距离 <= threshold」矛盾 → 必然存在某个 band 完全相同。
    # 反例（踩过的坑）：不能先定宽度 w >= threshold + 1，差异位可分散到所有 band 导致漏判。
    # 必须是 **band 数 > threshold**。用显式 _ceil_div 计算 band 宽度。
    n_bands = min(n_bits, threshold + 1)
    # 均匀切成 **恰好 n_bands 段**。原来用 ceil(n_bits/n_bands) 当宽度时，
    # 64 位 / 9 段 → 宽度 8 → 实际只有 8 个 band，鸽巢条件 8 > T=8 不成立。
    sizes = [n_bits // n_bands + (1 if i < n_bits % n_bands else 0)
             for i in range(n_bands)]
    bits = np.stack([_bits_array(records[i].phash) for i in valid])

    # 多哈希三元组；任一记录缺 ahash/dhash 时为 None，下方 _dist 回退到单 pHash。
    mhs = [record_multihash(records[i]) for i in valid]

    def _dist(k: int, other: int) -> float:
        """两记间的距离：三哈希加权（0..64 尺度），缺字段则单 pHash Hamming 回退。"""
        mk, mo = mhs[k], mhs[other]
        if mk is not None and mo is not None:
            return weighted_distance(mk, mo)
        return float(int(np.count_nonzero(bits[k] != bits[other])))

    if orb_verify:
        from src.core.preprocessing.geo_verify import orb_consistent

        def _orb_allows(k: int, other: int) -> bool:
            pa = getattr(records[valid[k]], "path", None)
            pb = getattr(records[valid[other]], "path", None)
            if not pa or not pb:
                return True
            return orb_consistent(pa, pb) is not False
    else:
        def _orb_allows(k: int, other: int) -> bool:
            return True

    INF = float("inf")

    # ---- 第一阶段：分桶剪枝收集全部 <= threshold 的候选边（含 ORB 门控）----
    # 判定用的是**三哈希加权距离**，所以三个哈希都要参与分桶。
    # 鸽巢证明：若某对在三个哈希的所有 n_bands 个 band 上都不同，则
    # d_p, d_a, d_d 各 >= n_bands，加权距离 >= (0.5+0.2+0.3)*n_bands
    # = n_bands > threshold，与「该并组」矛盾 → 至少共享一个 (哈希, band)。
    # 只按 pHash 分桶会漏掉「aHash/dHash 相同、pHash 各差 1 位」这类对。
    # 记录缺 ahash/dhash 时 mhs 为 None，_dist 回退单 pHash，只留 pHash 一份。
    bit_sets = [bits]
    for slot in (1, 2):
        arrs = []
        for k in range(len(valid)):
            mh = mhs[k]
            if mh is None:
                arrs = None
                break
            arrs.append(_bits_array(mh[slot]))
        if arrs is not None:
            bit_sets.append(np.stack(arrs))

    edges: dict = {}
    tested: set = set()
    for arr in bit_sets:
        lo = 0
        for size in sizes:
            hi = lo + size
            buckets: dict = {}
            for k in range(len(valid)):
                key = arr[k, lo:hi].tobytes()
                bucket = buckets.setdefault(key, [])
                for other in bucket:
                    a, b = (k, other) if k < other else (other, k)
                    if (a, b) in tested:
                        continue
                    tested.add((a, b))
                    d = _dist(a, b)
                    if d <= threshold and _orb_allows(a, b):
                        edges[(a, b)] = d
                bucket.append(k)
            lo = hi

    # ---- 第二阶段：单连接连通分量，界定每个待精炼簇的范围 ----
    parent = list(range(len(valid)))

    def find(x: int) -> int:
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:               # 路径压缩
            parent[x], x = root, parent[x]
        return root

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)   # 小下标为根，保证组内顺序稳定

    for (i, j) in edges:
        union(i, j)

    comps: dict = {}
    for k in range(len(valid)):
        comps.setdefault(find(k), []).append(k)

    # ---- 第三阶段：每个连通分量内跑完全连接凝聚 ----
    result = []
    for members in comps.values():
        m = len(members)
        if m <= 1:
            result.append([valid[members[0]]])
            continue
        local = {g: idx for idx, g in enumerate(members)}
        # 成员间距离矩阵；无边 = INF（距离 > threshold，正确排除）
        D = [[INF] * m for _ in range(m)]
        for k in range(m):
            D[k][k] = 0.0
        for (i, j), d in edges.items():
            if i in local and j in local:
                a, b = local[i], local[j]
                D[a][b] = D[b][a] = d
        # 已经是完全图（组内任一对都 <= threshold）→ 直接成一组，省去凝聚
        is_clique = all(D[a][b] <= threshold for a in range(m) for b in range(m) if a != b)
        if is_clique:
            result.append(sorted(valid[g] for g in members))
            continue
        # 完全连接凝聚：反复合并「簇间最大距离最小」且 <= threshold 的两簇。
        # 簇间距离 = 两簇成员距离的最大值（complete-linkage 更新规则）。
        clusters = [[k] for k in range(m)]
        C = [row[:] for row in D]              # 簇间距离矩阵，初始 = D
        active = list(range(m))
        while len(active) > 1:
            bi = bj = None
            best = INF
            for x in range(len(active)):
                ci = active[x]
                for y in range(x + 1, len(active)):
                    cj = active[y]
                    if C[ci][cj] < best:
                        best = C[ci][cj]
                        bi, bj = ci, cj
            if best > threshold:
                break
            for k in active:
                if k != bi and k != bj:
                    C[bi][k] = C[k][bi] = max(C[bi][k], C[bj][k])
            clusters[bi].extend(clusters[bj])
            clusters[bj] = []
            active.remove(bj)
        for cl in clusters:
            if cl:
                result.append(sorted(valid[members[k]] for k in cl))

    if burst_window and burst_window > 0:
        result = _burst_merge(result, valid, records, n_bits, threshold,
                              burst_window, burst_mult, _dist)

    return sorted(result, key=lambda g: g[0])


def _burst_merge(groups, valid, records, n_bits, threshold, burst_window,
                burst_mult, dist_fn):
    """连拍合并（第二阶段）：在已有哈希聚类结果之上，对时间窗内、放宽阈值达标的两簇
    再做一次单连接合并。

    连拍本就是「放宽阈值的松弛」——同一场景不同构图的连拍靠时间窗兜底合并，但时间近
    而画面差异超过放宽阈值的绝不并，避免误杀。沿用旧的连拍语义。
    """
    burst_thr = min(n_bits, int(round(threshold * burst_mult)))
    times = {}
    for vi in valid:
        t = _taken_timestamp(getattr(records[vi], "meta", None))
        if t is not None:
            times[vi] = t
    if not times:
        return groups
    v2g = {}
    for gi, g in enumerate(groups):
        for vi in g:
            v2g[vi] = gi
    ng = len(groups)
    parent = list(range(ng))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    tl = sorted(times.items(), key=lambda kv: kv[1])   # (vi, t)，按时间排序
    for a in range(len(tl)):
        va, ta = tl[a]
        ga = v2g[va]
        for b in range(a + 1, len(tl)):
            vb, tb = tl[b]
            if tb - ta > burst_window:
                break
            gb = v2g[vb]
            if ga == gb:
                continue
            if dist_fn(va, vb) <= burst_thr:
                union(ga, gb)
    merged = {}
    for gi, g in enumerate(groups):
        merged.setdefault(find(gi), []).extend(g)
    return [sorted(v) for v in merged.values()]
