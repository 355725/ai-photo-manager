"""相似分组 → 组内选优（culling 思路）。

全局按总分取前 N 会让同一场景/连拍霸榜：一个角度拍了 20 张，精选里可能全是它。
改为先分组（拍摄时间相邻，或感知哈希相近），再在组内挑代表，最后轮转补齐名额——
每组最多出 keep_per_group 张，兼顾多样性与质量。

参数量级参考专业选片工具：连拍 2 秒、同场景哈希距离 8。
"""
import datetime as dt
import os
import re
from typing import List, Sequence


# 题材预设：不同拍法分组尺度不同（量级参考专业选片工具的参数直觉）。
#   连拍/人像：同角度密集拍 → 时间窗紧、画面相近才并组
#   旅行/活动：走走拍拍 → 时间窗放宽，避免被拆成太多组
SCENE_PRESETS = {
    "通用": {"time_gap": 2.0, "phash_dist": 8, "keep": 2},
    "人像": {"time_gap": 2.0, "phash_dist": 6, "keep": 2},
    "旅行": {"time_gap": 4.0, "phash_dist": 10, "keep": 2},
    "活动": {"time_gap": 6.0, "phash_dist": 12, "keep": 3},
}
DEFAULT_SCENE = "通用"

# 内容词表（groupByContent）：命中同一主体词的照片跨时间并成一组，
# 避免「同一主体、不同时刻/角度」各占一个精选名额（如婚礼全场的「蛋糕」「合影」）。
#   只收 2 字以上的具体主体词——单字（海/山/花）会在 tag 里误命中（上海/海报/花边）。
#   匹配来源是 rec.ai 的 category + publish.tags（分析阶段就有，不额外调模型）。
#   通用不给词表：混合题材默认只走 时间/pHash 分组，内容维度按题材 opt-in。
SCENE_KEYWORDS = {
    "人像": ["合影", "单人", "特写", "逆光", "剪影", "情侣", "亲子", "毕业"],
    "旅行": ["海边", "山海", "海岛", "日出", "日落", "雪山", "建筑", "美食", "街景", "地标", "花海"],
    "活动": ["舞台", "颁奖", "举杯", "烟花", "剪彩", "演讲", "合影"],
    "通用": [],
}


def _rec_tags(rec) -> set:
    """rec 上可用于内容匹配的文本集合：AI 类别 + 发布标签（均为短词，安全做子串匹配）。"""
    ai = rec.ai or {}
    pub = ai.get("publish") or {}
    out = {str(ai.get("category") or "")}
    out |= {str(t) for t in (pub.get("tags") or [])}
    out.discard("")
    return out


def content_key(rec, keywords):
    """返回 rec 命中的第一个主体词（作为内容分组键）；无命中或 keywords 为空返回 None。

    一张照片只归一个内容组（取第一个命中），避免多重归属把组搅乱。
    """
    if not keywords:
        return None
    hay = _rec_tags(rec)
    for kw in keywords:
        if any(kw in t for t in hay):
            return kw
    return None


def detect_scene(records) -> str:
    """按主力 AI 类别猜题材，仅用于选内容词表（不改变分组阈值）。

    类别→题材：人像→人像；风景/建筑/星空/美食/旅行→旅行（Excire Vacation 覆盖
    海/山/建筑/美食）；其他/非照片/无类别→通用。活动无对应 AI 类别，保持休眠。
    """
    from collections import Counter
    cats = Counter((r.ai or {}).get("category", "")
                   for r in records if (r.ai or {}).get("category"))
    if not cats:
        return DEFAULT_SCENE
    top = cats.most_common(1)[0][0]
    return {"人像": "人像", "风景": "旅行", "建筑": "旅行", "星空": "旅行",
            "美食": "旅行", "旅行": "旅行"}.get(top, DEFAULT_SCENE)


def shot_time(rec):
    """拍摄时间（EXIF 优先，回退文件修改时间）；都取不到返回 None。

    返回 None 而不是 0：缺失时间不能被当成「同一时刻」而错误并组。
    """
    raw = ((rec.meta.exif or {}).get("datetime_taken") or "")
    digits = re.sub(r"[^0-9]", "", str(raw))
    if len(digits) >= 14:
        try:
            return dt.datetime(
                int(digits[0:4]), int(digits[4:6]), int(digits[6:8]),
                int(digits[8:10]), int(digits[10:12]), int(digits[12:14]),
            ).timestamp()
        except ValueError:
            pass
    try:
        return os.path.getmtime(rec.path)
    except OSError:
        return None


def _sort_key(rec) -> float:
    """排序键：时间缺失排在最前（float('-inf')），保证顺序稳定。"""
    t = shot_time(rec)
    return t if t is not None else float("-inf")


def _sharpness(blur) -> float:
    """Laplacian 方差 → 0-100 清晰度；999（无法评估）按中位 50 处理。"""
    b = blur if isinstance(blur, (int, float)) else 0.0
    if b >= 900:
        return 50.0
    return min(100.0, max(0.0, float(b)) / 3.0)


def _face_blur_of(rec):
    """该照片的**人脸区域**清晰度（只查人脸缓存，不触发检测）。没有则 None。"""
    try:
        from src.core import faces
        return faces.cached_blur(rec.path)
    except Exception:
        return None


def objective_rank(rec) -> float:
    """本地客观质量分（0-100）：清晰度为主，曝光异常降权。

    零 API 成本且可复现——专业选片工具在组内比较时优先看的就是这类客观量
    （清晰度/人脸清晰度），而不是模型对「好不好看」的绝对判断。
    blur 为 999 表示无法评估（解码失败），不参与客观加分，按中位处理。

    **有人脸时以人脸清晰度为主**（0.7 人脸 + 0.3 整体）：人脸照该看脸清不清楚，
    整体清晰度会被背景纹理带偏，把「脸糊了、背景锐」的帧抬上去。人脸数据只查
    缓存（`faces.cached_blur`），没有就退回原来的整体清晰度——不额外读盘。
    """
    sharp = _sharpness(rec.blur)
    face_blur = _face_blur_of(rec)
    if face_blur is not None:
        sharp = (FACE_SHARPNESS_WEIGHT * _sharpness(face_blur)
                 + (1.0 - FACE_SHARPNESS_WEIGHT) * sharp)
    verdict = (rec.exposure or {}).get("verdict", "")
    penalty = {"严重欠曝": 35.0, "严重过曝": 35.0,
               "欠曝": 15.0, "过曝": 15.0}.get(verdict, 0.0)
    return max(0.0, sharp - penalty)


# 组内排序权重：AI 审美分为主，客观技术分做同级决胜（AI 分接近时起作用）。
# 不给客观分更高权重——清晰但构图糟糕的照片不该压过构图好、略软一张。
OBJECTIVE_WEIGHT = 0.1

# 人像：有人脸区域清晰度时，人脸为主、整体为辅。
# 依据：专业选片工具的人像默认推荐依据就是 face_sharpness——人脸照优先看脸，
# 而不是整体清晰度（背景纹理会把「脸糊了」的帧抬上去）。
FACE_SHARPNESS_WEIGHT = 0.7


def group_rank(rec) -> float:
    """组内/最终排序键。"""
    return (rec.total_score * (1.0 - OBJECTIVE_WEIGHT)
            + objective_rank(rec) * OBJECTIVE_WEIGHT)


def _similar(a, b, phash_dist: int) -> bool:
    """感知哈希距离在阈值内视为同场景；任一侧缺哈希则不合并。

    记录带 ahash/dhash 时用三哈希加权距离（更稳），否则回退单 pHash Hamming，
    阈值语义与旧版一致（均为 0..64 尺度）。
    """
    if a.phash is None or b.phash is None:
        return False
    try:
        from src.core.preprocessing.multihash import record_multihash, weighted_distance
        ma, mb = record_multihash(a), record_multihash(b)
        if ma is not None and mb is not None:
            return weighted_distance(ma, mb) <= phash_dist
        return (a.phash - b.phash) <= phash_dist
    except Exception:
        return False


def group_records(records: Sequence, time_gap: float = 2.0,
                  phash_dist: int = 8, keywords=None) -> List[list]:
    """把照片按「时间相邻 或 画面相近」聚成组，返回组列表（组内按时间升序）。

    时间已排序，因此只需与最近的若干组比较，避免全量两两比对。
    时间缺失（None）不参与时间合并，只看画面相似度。

    keywords：内容词表（见 SCENE_KEYWORDS）。命中同一主体词的照片**跨时间**
    并到同一组（即使时间/画面都不相邻）——这是 groupByContent 维度。为空时
    完全走原 时间/pHash 逻辑，行为与旧版一致。
    """
    items = sorted(records, key=_sort_key)
    groups: List[list] = []
    content_index = {}   # 主体词 -> 组对象（跨时间把同主体并到一组）
    for rec in items:
        t = shot_time(rec)
        ck = content_key(rec, keywords)
        if ck is not None and ck in content_index:
            content_index[ck].append(rec)
            continue
        merged = None
        for g in groups[-3:]:
            last = g[-1]
            t_last = shot_time(last)
            near = (t is not None and t_last is not None
                    and abs(t - t_last) <= time_gap)
            if near or _similar(rec, last, phash_dist):
                g.append(rec)
                merged = g
                break
        if merged is None:
            merged = [rec]
            groups.append(merged)
        # 落进哪个组就把主体词登记到那个组：后续同主体的照片直接并进来
        if ck is not None:
            content_index[ck] = merged
    return groups


def select_grouped(records: Sequence, top_n: int, keep_per_group: int = 2,
                   time_gap: float = 2.0, phash_dist: int = 8,
                   scene: str = DEFAULT_SCENE, keywords=None) -> List:
    """分组后轮转取每组前 keep_per_group 名，最多 top_n 张。

    轮转顺序：先取所有组的第 1 名，不够再取第 2 名……
    keep_per_group 是硬上限：即使名额没凑满，也不会再从同一组里多拿——
    宁可少给几张，也不让同一场景霸榜。
    组内与最终排序都用 group_rank（AI 分为主 + 本地客观分决胜）。
    """
    if top_n <= 0 or not records:
        return []
    preset = SCENE_PRESETS.get(scene, SCENE_PRESETS[DEFAULT_SCENE])
    # 显式传参优先；未显式指定时（仍是默认值）才套用题材预设
    if (time_gap, phash_dist, keep_per_group) == (2.0, 8, 2):
        time_gap = preset["time_gap"]
        phash_dist = preset["phash_dist"]
        keep_per_group = preset["keep"]
    groups = group_records(records, time_gap=time_gap, phash_dist=phash_dist,
                           keywords=keywords)
    for g in groups:
        g.sort(key=group_rank, reverse=True)

    picked: List = []
    picked_ids = set()
    round_i = 0
    while len(picked) < top_n and round_i < keep_per_group:
        for g in groups:
            if round_i >= len(g):
                continue
            rec = g[round_i]
            if id(rec) not in picked_ids:
                picked.append(rec)
                picked_ids.add(id(rec))
                if len(picked) >= top_n:
                    break
        round_i += 1

    picked.sort(key=group_rank, reverse=True)
    return picked[:top_n]
