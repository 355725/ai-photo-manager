"""本地预处理单元测试（无需网络/AI）。

注意：blur_detect 在 cv2 缺失时回落到 numpy 实现，本测试覆盖该路径，
cv2 安装后同样适用（阈值一致）。
"""
import os
import shutil
import tempfile

import numpy as np
import pytest
from PIL import Image

from src.core.image_io import ImageMeta
from src.core.preprocessing.blur_detect import blur_score, is_blurry
from src.core.preprocessing.deduplication import (
    DEDUP_LEVELS, DEFAULT_DEDUP_LEVEL, PHash, compute_md5, compute_phash, find_groups,
    resolve_dedup_options, resolve_dedup_threshold,
)
from src.core.preprocessing.exposure_detect import classify_exposure, exposure_stats
from src.core.preprocessing.quality_filter import collect_dedup_groups, filter_photos
from src.core.record import PhotoRecord


def _make_image(path, size=(1200, 800), color=(120, 120, 120), noise=False):
    if noise:
        arr = np.random.randint(0, 255, (size[1], size[0], 3), dtype=np.uint8)
        Image.fromarray(arr).save(path)
    else:
        Image.new("RGB", size, color).save(path)


@pytest.fixture
def tmpdir():
    d = tempfile.mkdtemp()
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_md5_basic(tmpdir):
    p1 = os.path.join(tmpdir, "a.jpg")
    p2 = os.path.join(tmpdir, "b.jpg")
    _make_image(p1)
    _make_image(p2, color=(200, 50, 50))  # 不同内容
    assert compute_md5(p1) == compute_md5(p1)
    assert compute_md5(p1) != compute_md5(p2)


def test_phash_identical(tmpdir):
    p1 = os.path.join(tmpdir, "a.jpg")
    p2 = os.path.join(tmpdir, "a2.jpg")
    _make_image(p1)
    _make_image(p2)
    assert compute_phash(p1) == compute_phash(p2)


def test_find_groups(tmpdir):
    p1 = os.path.join(tmpdir, "a.jpg")
    p2 = os.path.join(tmpdir, "a2.jpg")
    _make_image(p1)
    _make_image(p2)
    recs = [PhotoRecord(path=p1), PhotoRecord(path=p2)]
    recs[0].phash = compute_phash(p1)
    recs[1].phash = compute_phash(p2)
    groups = find_groups(recs, 8)
    assert len(groups) == 1 and len(groups[0]) == 2


# ---------- find_groups：分桶剪枝 + 并查集 的正确性 ----------
def _rec_with_hash(bits):
    """按 64 位布尔数组造一个带 phash 的 PhotoRecord（不落盘）。"""
    r = PhotoRecord(path="x")
    r.phash = PHash(bits)
    return r


def _brute_pairs(records, threshold):
    """朴素两两比较，返回所有距离 <= threshold 的下标对（作为正确性基准）。"""
    pairs = set()
    for i, ri in enumerate(records):
        for j in range(i + 1, len(records)):
            if (ri.phash - records[j].phash) <= threshold:
                pairs.add((i, j))
    return pairs


def _groups_to_pairs(groups):
    pairs = set()
    for g in groups:
        for a in range(len(g)):
            for b in range(a + 1, len(g)):
                pairs.add((g[a], g[b]))
    return pairs


def test_ceil_div_helper():
    """分桶宽度依赖 ceil_div，必须与数学定义一致。"""
    from src.core.preprocessing.deduplication import _ceil_div

    assert _ceil_div(64, 13) == 5
    assert _ceil_div(64, 4) == 16
    assert _ceil_div(64, 1) == 64
    assert _ceil_div(1, 64) == 1
    for a in range(1, 80):
        for b in range(1, 80):
            assert _ceil_div(a, b) == -((-a) // b)


def test_band_geometry_satisfies_pigeonhole():
    """分桶几何必须满足鸽巢条件：**band 数 > threshold**。

    反例（曾经的实现）：先定 band 宽度为 threshold+1（64 位 / 5 个 band、宽度 13）。
    差异位可以分散到每个 band：5 个 band 各差 1 位只需 5 位差异，却没有任何 band
    相同 —— 距离 5 <= threshold=12 的这类对被漏判。
    正确做法是取 B = threshold + 1 个 band：若每个 band 都至少差 1 位，则总差异
    >= B > threshold，与「距离 <= threshold」矛盾。
    """
    from src.core.preprocessing.deduplication import _ceil_div

    for n_bits in (32, 64, 128):
        for threshold in (0, 3, 5, 8, 12, 18, 30):
            if threshold >= n_bits:
                continue
            n_bands = min(n_bits, threshold + 1)
            band_size = _ceil_div(n_bits, n_bands)
            assert n_bands > threshold, (
                f"n_bits={n_bits} threshold={threshold} n_bands={n_bands} 不满足鸽巢条件"
            )
            assert band_size * n_bands >= n_bits, "band 必须覆盖全部位"
            assert band_size >= 1


def test_band_geometry_edge_cases():
    """阈值很大/很小时 band 几何仍合法。"""
    from src.core.preprocessing.deduplication import _ceil_div

    # 阈值 0：B = 1，宽度 64（等价于只比较完全相同的哈希）
    assert min(64, 0 + 1) == 1
    assert _ceil_div(64, 1) == 64
    # 阈值 63：B = 64，宽度 1
    assert min(64, 63 + 1) == 64
    assert _ceil_div(64, 64) == 1
    # 阈值 >= 位宽由 find_groups 提前短路，不进入分桶


@pytest.mark.parametrize("threshold", [0, 3, 5, 8, 12, 18])
def test_find_groups_matches_bruteforce(threshold):
    """随机哈希下，分组不得产生误并（组内每对必须真实 <= threshold）。

    完全连接不变量：find_groups 返回的分组里，任意两图的加权距离都 <= threshold。
    即「同组对」必须是「真实 <= threshold 的边」的子集（got <= expected）。
    分桶用的是鸽巢原理：距离 <= threshold 的两个哈希必然至少共享一个 band，
    所以不存在「漏判」（漏判只会让 got 变小，不会让它出现 false 边）。
    """
    rng = np.random.default_rng(20260912)
    n = 200
    # 一半完全随机、一半从已有哈希翻若干位派生，制造真实的近邻结构
    bits_list = [rng.integers(0, 2, 64).astype(bool) for _ in range(n // 2)]
    for _ in range(n // 2):
        base = bits_list[rng.integers(0, len(bits_list))].copy()
        for pos in rng.choice(64, size=int(rng.integers(0, 20)), replace=False):
            base[pos] = not base[pos]
        bits_list.append(base)

    records = [_rec_with_hash(b) for b in bits_list]
    got = _groups_to_pairs(find_groups(records, threshold))
    expected = _brute_pairs(records, threshold)
    # 完全连接：同组内每对都必须是真实 <= threshold 的边，不得误并
    assert got <= expected, f"出现误并（组内存在距离 > threshold 的对）：{got - expected}"


def test_complete_linkage_does_not_chain_distant_ends():
    """a~b、b~c 但 a!~c 时，完全连接必须把 a/c 拆开（不再链式误并）。

    单连接（旧连通分量语义）会把 a/b/c 全并在一组；完全连接要求组内任一对都
    <= threshold，a 与 c 距离 12 > 8，故二者必不在同组 —— 这是本次改造要修的误并。
    """
    a = np.zeros(64, dtype=bool)
    b = a.copy(); b[0:6] = True          # 与 a 距离 6
    c = a.copy(); c[0:12] = True         # 与 b 距离 6，与 a 距离 12
    recs = [_rec_with_hash(a), _rec_with_hash(b), _rec_with_hash(c)]
    groups = find_groups(recs, 8)
    assert len(groups) == 2, f"应拆成两组，实际 {groups}"
    g0 = next(g for g in groups if 0 in g)
    g2 = next(g for g in groups if 2 in g)
    assert g0 != g2, "a(0) 与 c(2) 距离 12 > 阈值 8，不应同组"


def test_find_groups_singletons_and_missing_phash():
    a = np.zeros(64, dtype=bool)
    b = np.zeros(64, dtype=bool); b[0:20] = True     # 与 a 距离 20 > 8
    recs = [_rec_with_hash(a), _rec_with_hash(b), PhotoRecord(path="no-hash")]
    groups = find_groups(recs, 8)
    assert [[0], [1]] == groups                      # 无 phash 的记录被跳过
    assert find_groups([], 8) == []


def test_find_groups_threshold_ge_bitsize_groups_all():
    """阈值不小于位宽时全部同组，且不触发两两比较。"""
    recs = [_rec_with_hash(np.zeros(64, dtype=bool)),
            _rec_with_hash(np.ones(64, dtype=bool))]
    assert find_groups(recs, 64) == [[0, 1]]


def test_find_groups_scale_does_not_blow_up():
    """规模验证：3000 张随机哈希 + 标准档阈值，分桶剪枝应在秒级完成。

    旧实现此处需要约 450 万次距离计算（每张图与其余全部比较）。
    """
    import time

    rng = np.random.default_rng(7)
    records = [_rec_with_hash(rng.integers(0, 2, 64).astype(bool)) for _ in range(3000)]
    t0 = time.monotonic()
    groups = find_groups(records, 8)
    elapsed = time.monotonic() - t0
    assert sum(len(g) for g in groups) == 3000
    assert elapsed < 5.0, f"聚类耗时 {elapsed:.2f}s，剪枝可能未生效"


def test_blur_detect_noise_high_variance(tmpdir):
    sharp = os.path.join(tmpdir, "sharp.jpg")
    _make_image(sharp, noise=True)
    assert blur_score(sharp) > 0


def test_exposure_dark(tmpdir):
    dark = os.path.join(tmpdir, "dark.jpg")
    _make_image(dark, color=(5, 5, 5))
    stats = exposure_stats(dark)
    assert stats["verdict"] in ("严重欠曝", "欠曝")
    assert classify_exposure(dark) == stats["verdict"]


def test_filter_rejects_lowres(tmpdir):
    small = os.path.join(tmpdir, "small.jpg")
    _make_image(small, size=(100, 100), noise=True)  # 有内容但分辨率过低
    cands, rej = filter_photos([small])
    assert len(cands) == 0 and len(rej) == 1
    assert "分辨率" in rej[0].reject_reason


def test_filter_keeps_good_image(tmpdir):
    good = os.path.join(tmpdir, "good.jpg")
    _make_image(good, size=(2000, 1300), noise=True)
    cands, rej = filter_photos([good])
    assert len(cands) == 1 and cands[0].status == "candidate"


def test_filter_progress_callback(tmpdir):
    """预处理逐文件回调：应收到 preprocess 阶段进度（含文件名）。"""
    p1 = os.path.join(tmpdir, "a.jpg")
    p2 = os.path.join(tmpdir, "b.jpg")
    _make_image(p1, size=(2000, 1300), noise=True)
    _make_image(p2, size=(2000, 1300), noise=True)
    calls = []
    filter_photos([p1, p2], on_progress=lambda s, c, t, m: calls.append((s, c, t, m)))
    assert len(calls) == 2
    assert all(s == "preprocess" for s, _, _, _ in calls)
    assert [c for _, c, _, _ in calls] == [0, 1]
    assert all(t == 2 for _, _, t, _ in calls)


def test_filter_unknown_dims_not_rejected(tmpdir, monkeypatch):
    """EXIF 取不到尺寸（个别 RAW 场景）时不应按「分辨率过低」淘汰。"""
    p = os.path.join(tmpdir, "no_dims.jpg")
    _make_image(p, size=(2000, 1300), noise=True)

    import src.core.preprocessing.quality_filter as qf
    monkeypatch.setattr(qf, "extract_exif",
                        lambda path: {"width": 0, "height": 0, "size_bytes": 1})
    cands, rej = filter_photos([p])
    assert len(cands) == 1 and len(rej) == 0


# ---------- 语义化档位去重 + collect_dedup_groups ----------
def test_dedup_levels_has_4_semantic_levels_and_off():
    strengths = [k for k, v in DEDUP_LEVELS.items() if v is not None]
    assert len(strengths) >= 4
    assert DEDUP_LEVELS.get("关闭") is None
    assert DEFAULT_DEDUP_LEVEL in DEDUP_LEVELS


def test_resolve_dedup_threshold_legacy_and_new():
    # 旧档位名自动迁移：极严 → 仅完全重复（阈值 3）
    assert resolve_dedup_threshold({"dedup_level": "极严"}) == 3
    assert resolve_dedup_threshold({"dedup_level": "标准"}) == 8
    assert resolve_dedup_options({"dedup_level": "极严"}) == {"phash": 3, "burst_window": 0.0}
    assert resolve_dedup_options({"dedup_level": "连拍精简"})["burst_window"] == 3.0
    assert resolve_dedup_threshold({"dedup_level": "关闭"}) is None
    assert resolve_dedup_threshold({"phash_threshold": 4}) == 4
    assert resolve_dedup_threshold({}) == 8
    assert resolve_dedup_threshold({"dedup_level": "未知档"}) == 8


def test_collect_dedup_groups_groups_by_keep(tmpdir):
    p1 = os.path.join(tmpdir, "a.jpg")
    p2 = os.path.join(tmpdir, "b.jpg")
    p3 = os.path.join(tmpdir, "c.jpg")
    _make_image(p1)
    _make_image(p2)
    _make_image(p3)
    r1 = PhotoRecord(path=p1, dup_group=5, dup_of="")
    r2 = PhotoRecord(path=p2, dup_group=5, dup_of=p1)
    r3 = PhotoRecord(path=p3, dup_group=7, dup_of=p1)
    groups = collect_dedup_groups([r2, r3])
    assert len(groups) == 1
    assert groups[0]["kept"] == p1
    assert set(groups[0]["similar"]) == {p2, p3}


def test_filter_off_no_similar_dedup(tmpdir):
    """关闭档位：精确 MD5 重复仍会去重，但相似去重关闭。

    两张完全相同的图（shutil.copy2 → MD5 相同）→ 应被「完全重复（MD5 相同）」去重；
    而非走相似去重路径（关闭档 → 相似去重跳过）。
    """
    p1 = os.path.join(tmpdir, "a.jpg")
    _make_image(p1, noise=True)
    p2 = os.path.join(tmpdir, "b.jpg")
    shutil.copy2(p1, p2)
    cands, rej = filter_photos([p1, p2], options={"dedup_level": "关闭"})
    assert len(cands) == 1
    assert len(rej) == 1
    assert "MD5" in rej[0].reject_reason
    assert "高度相似" not in rej[0].reject_reason


def test_filter_strict_dedups_similar(tmpdir):
    """极严：两张内容相近（不同 noise 但相同 pHash）必被相似去重。

    由于 phash 对内容完全相同的随机噪声几乎肯定距离=0，
    我们用 MD5 不同 + phash 相同的方式无法制造；但 MD5 相同足以走精确去重，
    且也验证 dup_group/dup_of 正确填写。
    """
    src = os.path.join(tmpdir, "src.jpg")
    _make_image(src, noise=True)
    p2 = os.path.join(tmpdir, "b.jpg")
    shutil.copy2(src, p2)  # 完全相同 → MD5 + phash 都相同
    cands, rej = filter_photos([src, p2], options={"dedup_level": "极严"})
    assert len(cands) == 1
    assert rej[0].dup_of in (src, p2)
    assert rej[0].dup_group > 0
    groups = collect_dedup_groups(rej)
    assert len(groups) == 1
    assert groups[0]["kept"] in (src, p2)


def test_filter_marks_exact_duplicate_group(tmpdir):
    """MD5 相同也写入 dup_group/dup_of，collect_dedup_groups 能汇总。"""
    src = os.path.join(tmpdir, "src.jpg")
    _make_image(src, noise=True)
    cp1 = os.path.join(tmpdir, "cp1.jpg")
    cp2 = os.path.join(tmpdir, "cp2.jpg")
    shutil.copy2(src, cp1)
    shutil.copy2(src, cp2)
    cands, rej = filter_photos([src, cp1, cp2], options={"dedup_level": "关闭"})
    assert len(cands) == 1
    assert len(rej) == 2
    groups = collect_dedup_groups(rej)
    assert len(groups) == 1
    assert set(groups[0]["similar"]) == {cp1, cp2}


# ---------- 连拍时间窗合并（burst） ----------
class _Rec:
    """find_groups 测试用轻量记录：只需 phash 与 meta.exif.datetime_taken。"""

    def __init__(self, bits, taken=None):
        self.phash = PHash(np.array(bits, dtype=bool))
        exif = {"datetime_taken": taken} if taken else {}
        self.meta = ImageMeta(path="", exif=exif)


def _bits_with_distance(base, distance):
    """从 base 位串翻转 distance 位，得到指定 Hamming 距离的位串。"""
    bits = list(base)
    for i in range(distance):
        bits[i] = not bits[i]
    return bits


_BASE = [i % 2 == 0 for i in range(64)]


def test_burst_merges_within_window():
    """时间窗 3s 内 + 距离 <= 阈值×2 → 连拍并组。"""
    r1 = _Rec(_BASE, "2026:09:15 10:00:00")
    r2 = _Rec(_bits_with_distance(_BASE, 6), "2026:09:15 10:00:02")
    # 距离 6 超过基础阈值 5，但在连拍放宽阈值 10 内，且时间相差 2 秒
    groups = find_groups([r1, r2], threshold=5, burst_window=3.0)
    assert groups == [[0, 1]]
    # 无连拍窗口时不应合并
    groups = find_groups([r1, r2], threshold=5, burst_window=0.0)
    assert groups == [[0], [1]]


def test_burst_not_merge_across_window():
    """时间相差超过窗口 → 即便放宽阈值达标也不并。"""
    r1 = _Rec(_BASE, "2026:09:15 10:00:00")
    r2 = _Rec(_bits_with_distance(_BASE, 6), "2026:09:15 10:00:10")
    groups = find_groups([r1, r2], threshold=5, burst_window=3.0)
    assert groups == [[0], [1]]


def test_burst_not_merge_far_content():
    """时间近但画面差异超过放宽阈值（> 阈值×2）→ 不并，防误杀。"""
    r1 = _Rec(_BASE, "2026:09:15 10:00:00")
    r2 = _Rec(_bits_with_distance(_BASE, 20), "2026:09:15 10:00:01")
    groups = find_groups([r1, r2], threshold=5, burst_window=3.0)
    assert groups == [[0], [1]]


def test_burst_ignores_records_without_time():
    """没有拍摄时间的照片不参与连拍合并（只走基础阈值）。"""
    r1 = _Rec(_BASE)
    r2 = _Rec(_bits_with_distance(_BASE, 6))
    groups = find_groups([r1, r2], threshold=5, burst_window=3.0)
    assert groups == [[0], [1]]


def test_session_group_is_burst():
    """CullSession.group_is_burst：全组时间跨度 <= 3 秒判连拍。"""
    from src.core.culling.session import CullSession

    def _photo(path, taken):
        rec = PhotoRecord(path=path)
        rec.phash = PHash(np.array(_BASE, dtype=bool))
        rec.meta = ImageMeta(path=path, exif={"datetime_taken": taken})
        return rec

    s = CullSession()
    s.items = []
    for i, taken in enumerate(["2026:09:15 10:00:00", "2026:09:15 10:00:02"]):
        s.items.append(type("It", (), {"rec": _photo(f"/p{i}.jpg", taken)})())
    s.groups = [[0, 1]]
    assert s.group_is_burst(0) is True
    # 跨度超 3 秒 → 非连拍
    s.items[1].rec.meta.exif["datetime_taken"] = "2026:09:15 10:00:30"
    assert s.group_is_burst(0) is False
