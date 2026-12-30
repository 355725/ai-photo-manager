"""本地预处理编排：产出候选集与废片集。

流程（均不调用任何网络/AI，先淘汰废片以节省 API 成本）：
    读图+EXIF → 精确去重(MD5) → 相似聚类(pHash) → 模糊过滤 → 曝光过滤 → 分辨率过滤

返回 (candidates, rejected)，每个元素都是 PhotoRecord。
- candidates：status="candidate"，进入后续 AI 评分。
- rejected：status="rejected"，附 reject_reason，仅用于报告展示。

去重按档位（dedup_level）控制相似判重阈值，被去重的照片记录
dup_group/dup_of 归属，可用 collect_dedup_groups 汇总成报告用结构。
"""
import os
from typing import Dict, List, Optional, Sequence

from src.core.image_io import ImageMeta, extract_exif, load_gray_small, is_raw
from src.core.preprocessing.blur_detect import blur_score
from src.core.preprocessing.deduplication import (
    DEFAULT_DEDUP_LEVEL, compute_md5, compute_phash,
    find_groups, resolve_dedup_options,
)
from src.core.preprocessing.multihash import compute_multihash
from src.core.preprocessing.exposure_detect import exposure_stats
from src.core.record import PhotoRecord
from src.utils.file_utils import sniff_raw

DEFAULT_OPTIONS: Dict[str, object] = {
    "dedup_level": DEFAULT_DEDUP_LEVEL,  # 去重档位（四档语义档 + 关闭，含连拍时间窗）
    "phash_threshold": 8,        # 兼容旧配置：显式阈值（dedup_level 优先）
    "blur_threshold": 80.0,      # Laplacian 方差低于此值判为模糊
    "min_dimension": 800,        # 最短边最小像素
    "min_megapixels": 0.5,       # 最小百万像素
    "phash_hash_size": 8,
}


def _best(recs: List[PhotoRecord]) -> PhotoRecord:
    """在相似组里挑「最清晰者」作为保留代表。"""
    return max(recs, key=lambda r: (r.blur if not r.is_blurry else -1))


def _process_one(path: str, opts: Dict) -> PhotoRecord:
    """单张图本地预处理（线程安全、纯函数式）；失败兜底为 rejected，绝不抛出。

    供 filter_photos 的并行路径在子线程调用；串行路径也复用它，以保证两边
    计算完全一致（并行仅改变执行顺序，不改变单张结果与最终划分）。
    """
    try:
        meta_raw = extract_exif(path)
        rec = PhotoRecord(
            path=path,
            meta=ImageMeta(
                path=path,
                width=meta_raw.get("width", 0),
                height=meta_raw.get("height", 0),
                size_bytes=meta_raw.get("size_bytes", 0),
                exif=meta_raw,
            ),
        )
        rec.md5 = compute_md5(path)
        # 一次解码算三哈希（pHash + aHash + dHash），供多哈希加权去重；
        # 缺任一带宽时 find_groups 会自动回退单 pHash，故单哈希失败也兜底。
        try:
            ph, ah, dh = compute_multihash(path, int(opts["phash_hash_size"]))
            rec.phash, rec.ahash, rec.dhash = ph, ah, dh
        except Exception:
            rec.phash = compute_phash(path, int(opts["phash_hash_size"]))
            rec.ahash = rec.dhash = None
        rec.phash_str = str(rec.phash)
        # 灰度小图只解码一次，模糊与曝光检测共用（RAW 解码开销最明显）
        gray = None
        try:
            gray = load_gray_small(path, longest=512)
        except Exception:
            gray = None
        rec.blur = blur_score(path, gray=gray)
        rec.is_blurry = rec.blur < float(opts["blur_threshold"])
        rec.exposure = exposure_stats(path, gray=gray)
        w, h = rec.meta.width, rec.meta.height
        if w and h:
            mp = (w * h) / 1_000_000
            min_side = min(w, h)
            rec.resolution_ok = (mp >= float(opts["min_megapixels"])) and (
                min_side >= int(opts["min_dimension"])
            )
        else:
            # 尺寸未知（EXIF 与解码都取不到，常见于个别 RAW）：不做分辨率
            # 淘汰，避免好照片被误杀；真读不出的文件会在后续阶段暴露错误。
            rec.resolution_ok = True
        return rec
    except Exception as e:
        rec = PhotoRecord(path=path)
        rec.status = "rejected"
        rec.reject_reason = f"无法读取：{e}"
        return rec


def filter_photos(paths: Sequence[str], options: Optional[Dict] = None,
                  on_progress=None, max_workers: int = 1):
    """本地预处理，返回 (candidates, rejected)。

    on_progress(stage, cur, total, msg)：逐文件回调，stage 恒为 "preprocess"，
    便于界面显示实时进度与预计剩余时间（RAW 批量预处理可能较耗时）。

    max_workers > 1 时走线程池并行（底层 cv2/numpy/hashlib 均线程安全且会释放
    GIL，IO+CPU 混合负载能稳定提速）；单张异常已在 _process_one 内兜底，不会
    因一张坏图中断整批。输出顺序与串行完全一致，便于回归比对。
    """
    opts = {**DEFAULT_OPTIONS, **(options or {})}
    n = len(paths)
    results: Dict[int, PhotoRecord] = {}

    if max_workers and max_workers > 1 and n > 1:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        import threading
        done = 0
        lock = threading.Lock()

        def _report(p: str) -> None:
            nonlocal done
            with lock:
                done += 1
                cur = done - 1  # 0-based，与串行路径的 idx 对齐
            if on_progress:
                on_progress("preprocess", cur, n,
                            f"预处理 {done}/{n}：{os.path.basename(p)}")

        ex = ThreadPoolExecutor(max_workers=min(max_workers, n))
        try:
            futs = {ex.submit(_process_one, p, opts): (i, p)
                    for i, p in enumerate(paths)}
            for fut in as_completed(futs):
                i, p = futs[fut]
                results[i] = fut.result()  # _process_one 已兜底，不会抛
                _report(p)
        except Exception:
            # 进度回调抛异常（取消 / 界面已关闭）时不许 join 在飞的任务：
            # `with ThreadPoolExecutor` 的 __exit__ == shutdown(wait=True)，
            # 会把剩下几张（RAW 解码可能几十秒）全跑完才肯返回。
            ex.shutdown(wait=False, cancel_futures=True)
            raise
        ex.shutdown(wait=True)
    else:
        for idx, p in enumerate(paths):
            if on_progress:
                on_progress("preprocess", idx, n,
                            f"预处理 {idx + 1}/{n}：{os.path.basename(p)}")
            results[idx] = _process_one(p, opts)

    records = [results[i] for i in range(n)]
    _dedupe_exact(records)
    _dedupe_similar(records, resolve_dedup_options(opts))
    _filter_quality(records)

    candidates = [r for r in records if r.status == "candidate"]
    rejected = [r for r in records if r.status == "rejected"]
    return candidates, rejected


def collect_dedup_groups(rejected: Sequence[PhotoRecord]) -> List[Dict[str, object]]:
    """汇总被去重照片 → 报告用结构。

    返回示例：
        [{"kept": "保留文件的路径", "reason": "高度相似（感知哈希）",
          "similar": ["被去重文件1", "被去重文件2"]}, ...]
    每组只出现一次，按被去重数量降序排列。
    """
    by_kept: Dict[str, Dict[str, object]] = {}
    for r in rejected:
        if not r.dup_of:
            continue
        g = by_kept.get(r.dup_of)
        if g is None:
            g = {"kept": r.dup_of, "reason": r.reject_reason, "similar": []}
            by_kept[r.dup_of] = g
        g["similar"].append(r.path)
    groups = list(by_kept.values())
    groups.sort(key=lambda g: len(g["similar"]), reverse=True)
    return groups


def _dedupe_exact(records: List[PhotoRecord]) -> None:
    by_md5: Dict[str, List[PhotoRecord]] = {}
    for r in records:
        if r.status == "rejected" or not r.md5:
            continue
        by_md5.setdefault(r.md5, []).append(r)
    group_no = 0
    for grp in by_md5.values():
        if len(grp) > 1:
            group_no += 1
            keep = _best(grp)
            keep.dup_group = group_no
            for r in grp:
                if r is not keep:
                    r.status = "rejected"
                    r.reject_reason = "完全重复（MD5 相同）"
                    r.dup_group = group_no
                    r.dup_of = keep.path


def _dedupe_similar(records: List[PhotoRecord], dedup_opts: Optional[Dict[str, object]]) -> None:
    if dedup_opts is None:
        return
    valid = [r for r in records if r.status != "rejected" and r.phash is not None]
    # ORB 几何校验仅在去重档位较高时开启（同场景去重/大扫除，阈值 >= 8）：
    # 这些档位合并松、最容易被「颜色相近但内容不同」误并，几何校验专门兜这类；
    # 更严的档位本就很少误并，关掉以省去 ORB 的解码开销。
    orb_verify = int(dedup_opts["phash"]) >= 8
    groups = find_groups(valid, int(dedup_opts["phash"]),
                         burst_window=float(dedup_opts.get("burst_window", 0.0)),
                         orb_verify=orb_verify)
    group_no = 1000  # 与精确去重组号错开，避免混淆
    for grp in groups:
        if len(grp) > 1:
            group_no += 1
            grp_recs = [valid[i] for i in grp]
            keep = _best(grp_recs)
            keep.dup_group = group_no
            for r in grp_recs:
                if r is not keep:
                    r.status = "rejected"
                    r.reject_reason = "高度相似（感知哈希）"
                    r.dup_group = group_no
                    r.dup_of = keep.path


def _is_rawish(path: str) -> bool:
    """是否按 RAW 处理（扩展名白名单 + 文件头魔数兜底）。"""
    return is_raw(path) or sniff_raw(path)


def _filter_quality(records: List[PhotoRecord]) -> None:
    for r in records:
        if r.status == "rejected":
            continue
        if _is_rawish(r.path):
            # RAW 不做模糊/曝光淘汰：RAW 保留完整动态范围，欠曝/夜景可后期恢复；
            # 且全局 Laplacian 方差对夜空等暗场景系统性失灵（大片纯黑方差天然低），
            # 内嵌预览图也可能偏黑失真。质量判断交给 AI 视觉评分——本地预处理对
            # RAW 只做去重与分辨率校验，避免误杀摄影师的高质量源文件。
            if not r.resolution_ok:
                r.status = "rejected"
                r.reject_reason = "分辨率过低"
                continue
            r.status = "candidate"
            continue
        if r.is_blurry:
            r.status = "rejected"
            r.reject_reason = "疑似模糊/对焦不实"
            continue
        verdict = r.exposure.get("verdict", "未知")
        if verdict in ("严重欠曝", "严重过曝"):
            r.status = "rejected"
            r.reject_reason = verdict
            continue
        if not r.resolution_ok:
            r.status = "rejected"
            r.reject_reason = "分辨率过低"
            continue
        r.status = "candidate"
