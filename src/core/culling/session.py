"""选片会话：扫描 → 标记 → 相似分组 → 自动预选 → 人工确认 → 移出。

设计要点：
1. 全程本地，不联网、不需要 API Key。
2. 自动决策只是「预选」，界面上必须能一键改回，避免误杀。
3. 淘汰的照片只移动到「已淘汰」子目录，绝不删除，随时可撤回。
"""
import json
import os
import shutil
from dataclasses import dataclass, field
from io import BytesIO
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from PIL import Image

from src.core.image_io import ImageMeta, extract_exif, load_gray_small, make_thumbnail
from src.core.preprocessing.multihash import multihash_fast
from src.core.preprocessing.blur_detect import blur_score
from src.core.preprocessing.deduplication import (
    DEFAULT_DEDUP_LEVEL,
    compute_md5,
    compute_phash,
    find_groups,
    phash_from_image,
    resolve_dedup_options,
    _taken_timestamp,
)
from src.core.preprocessing.exposure_detect import exposure_stats
from src.core.record import PhotoRecord

DISCARD_DIR_NAME = "已淘汰"
LAST_MOVE_MANIFEST = ".ai-photo-manager-last-move.json"

PENDING = "pending"
KEEP = "keep"
REJECT = "reject"

# 命中这些问题的照片属于「不正常照片」，自动预淘汰；
# 轻度欠曝/过曝只做角标提示，不自动淘汰（夜景等题材可能是有意为之）。
AUTO_REJECT_REASONS = {"模糊", "严重欠曝", "严重过曝", "完全重复"}

DEFAULT_BLUR_THRESHOLD = 80.0
DEFAULT_HASH_SIZE = 8

# 组内自动保留排序：曝光有「严重」硬伤的照片排到最后，其余按清晰度。
_SEVERE_EXPOSURE = ("严重欠曝", "严重过曝")


def _rank_key(rec: PhotoRecord):
    """组内保留优先级排序键：无严重曝光问题者优先，其次更清晰者优先。"""
    verdict = (rec.exposure or {}).get("verdict", "")
    return (0 if verdict in _SEVERE_EXPOSURE else 1, rec.blur)


@dataclass
class CullItem:
    """一张照片在选片会话中的状态。"""

    rec: PhotoRecord
    decision: str = PENDING          # pending / keep / reject
    auto: bool = True                # True = 自动预选结果，False = 人工确认过
    group: int = -1                  # 相似组号，-1 表示无同场景重复
    reasons: List[str] = field(default_factory=list)

    @property
    def path(self) -> str:
        return self.rec.path

    @property
    def name(self) -> str:
        return os.path.basename(self.rec.path)

    @property
    def hard_reason(self) -> bool:
        return any(r in AUTO_REJECT_REASONS for r in self.reasons)


def _unique_path(dst: str) -> str:
    """目标已存在时追加 _1/_2…，避免覆盖同名文件。"""
    if not os.path.exists(dst):
        return dst
    stem, ext = os.path.splitext(dst)
    k = 1
    while os.path.exists(f"{stem}_{k}{ext}"):
        k += 1
    return f"{stem}_{k}{ext}"


class CullSession:
    """一次选片任务的全部状态。"""

    def __init__(self, root: str = ""):
        self.root = root
        self.items: List[CullItem] = []
        self.groups: List[List[int]] = []

    # ---------------- 扫描 ----------------
    @staticmethod
    def _multihash_fast(path: str, hash_size: int = DEFAULT_HASH_SIZE):
        """优先用内嵌缩略图算三哈希（RAW 快 1~2 个数量级），失败再整幅解码。

        返回 (phash, ahash, dhash)；任何一步失败回落到整幅解码，
        仍失败返回 (None, None, None)（find_groups 会回退单 pHash）。
        """
        try:
            return multihash_fast(path, hash_size)
        except Exception:
            return (None, None, None)

    @staticmethod
    def _quality_reasons(rec: PhotoRecord) -> List[str]:
        out: List[str] = []
        if rec.is_blurry:
            out.append("模糊")
        verdict = (rec.exposure or {}).get("verdict", "")
        if verdict in ("严重欠曝", "严重过曝", "欠曝", "过曝"):
            out.append(verdict)
        return out

    def scan(self, paths: Sequence[str], on_progress: Optional[Callable] = None,
             blur_threshold: float = DEFAULT_BLUR_THRESHOLD,
             hash_size: int = DEFAULT_HASH_SIZE,
             max_workers: int = 1) -> List[CullItem]:
        """逐个文件计算 md5 / pHash / 清晰度 / 曝光。RAW 走内嵌缩略图，不整幅解码。

        max_workers > 1 时走线程池并行（底层 cv2/numpy/PIL 线程安全且释放 GIL，
        IO+CPU 混合负载稳定提速）；单张计算与串行完全一致，仅执行顺序不同。
        输出顺序（self.items）与串行一致。on_progress 若抛异常（如取消 _Abort /
        坏图解码失败），会尽快退出、不等待剩余未完成任务。
        """
        total = len(paths)
        results: Dict[int, CullItem] = {}

        def _scan_one(idx: int, p: str) -> CullItem:
            try:
                meta = extract_exif(p)
            except Exception:
                meta = {}
            rec = PhotoRecord(
                path=p,
                meta=ImageMeta(
                    path=p,
                    width=meta.get("width", 0),
                    height=meta.get("height", 0),
                    size_bytes=meta.get("size_bytes", 0),
                    exif=meta,
                ),
            )
            try:
                rec.md5 = compute_md5(p)
            except OSError:
                rec.md5 = ""
            rec.phash, rec.ahash, rec.dhash = self._multihash_fast(p, hash_size)
            try:
                gray = load_gray_small(p, longest=512)
            except Exception:
                gray = None
            rec.blur = blur_score(p, gray=gray)
            rec.is_blurry = rec.blur < blur_threshold
            rec.exposure = exposure_stats(p, gray=gray)
            rec.status = "candidate"
            return CullItem(rec=rec, reasons=self._quality_reasons(rec))

        def _one(idx: int, p: str) -> CullItem:
            # 与 filter_photos._process_one 对齐：单张坏图只标 rejected，
            # 绝不把整批扫描拖崩（原来 blur/exposure 一抛，全批直接失败）。
            try:
                return _scan_one(idx, p)
            except Exception as e:
                rec = PhotoRecord(path=p)
                rec.status = "rejected"
                rec.reject_reason = f"无法读取：{e}"
                return CullItem(rec=rec, reasons=[])

        if max_workers and max_workers > 1 and total > 1:
            import threading
            from concurrent.futures import ThreadPoolExecutor, as_completed
            done = 0
            lock = threading.Lock()

            def _report(p: str) -> None:
                nonlocal done
                with lock:
                    done += 1
                    cur = done - 1
                if on_progress:
                    on_progress("scan", cur, total, os.path.basename(p))

            ex = ThreadPoolExecutor(max_workers=min(max_workers, total))
            try:
                futs = {ex.submit(_one, i, p): (i, p) for i, p in enumerate(paths)}
                for fut in as_completed(futs):
                    i, p = futs[fut]
                    results[i] = fut.result()  # _one 抛异常会在此重抛
                    _report(p)
            except Exception:
                # 任意异常（含取消 _Abort / 坏图解码失败）：尽快放手，不等剩余任务
                ex.shutdown(wait=False, cancel_futures=True)
                raise
            ex.shutdown(wait=True)
        else:
            for idx, p in enumerate(paths):
                if on_progress:
                    on_progress("scan", idx, total, os.path.basename(p))
                results[idx] = _one(idx, p)

        self.items = [results[i] for i in range(total)]
        self._mark_exact_dups()
        return self.items

    def _mark_exact_dups(self):
        """MD5 完全相同的文件只留第一张，其余标「完全重复」。"""
        seen: Dict[str, str] = {}
        for it in self.items:
            md5 = it.rec.md5
            if not md5:
                continue
            if md5 in seen:
                if "完全重复" not in it.reasons:
                    it.reasons.append("完全重复")
                it.rec.dup_of = seen[md5]
            else:
                seen[md5] = it.rec.path

    # ---------------- 分组 ----------------
    def build_groups(self, level: str = DEFAULT_DEDUP_LEVEL) -> List[List[int]]:
        """按去重档位分组（pHash 相似 + 连拍时间窗；只保留 2 张以上的组）。"""
        opts = resolve_dedup_options({"dedup_level": level})
        self.groups = []
        for it in self.items:
            it.group = -1
        if opts is None:
            return self.groups
        recs = [it.rec for it in self.items]
        for idxs in find_groups(recs, opts["phash"],
                                burst_window=opts["burst_window"]):
            if len(idxs) < 2:
                continue
            gi = len(self.groups)
            for i in idxs:
                self.items[i].group = gi
            self.groups.append(list(idxs))
        return self.groups

    def group_is_burst(self, group_id: int, window: float = 3.0) -> bool:
        """该组是否疑似连拍：所有成员都有拍摄时间且跨度不超过 window 秒。"""
        idxs = self.group_items(group_id)
        if len(idxs) < 2:
            return False
        times = [_taken_timestamp(self.items[i].rec.meta) for i in idxs]
        if any(t is None for t in times):
            return False
        return (max(times) - min(times)) <= window

    # ---------------- 决策 ----------------
    def auto_decide(self, keep_per_group: int = 2):
        """自动预选：

        - 命中「不正常」问题（模糊/严重曝光/完全重复）→ 预淘汰；
        - 每个相似组内在未淘汰的照片里，按「无严重曝光问题优先、
          更清晰优先」选 keep_per_group 张 → 预保留；
        - 其余保持待定，等人工处理。
        """
        for it in self.items:
            it.decision = PENDING
            it.auto = True
        for it in self.items:
            if it.hard_reason:
                it.decision = REJECT
        for idxs in self.groups:
            pool = [i for i in idxs if self.items[i].decision != REJECT]
            pool.sort(key=lambda i: _rank_key(self.items[i].rec), reverse=True)
            for i in pool[:keep_per_group]:
                self.items[i].decision = KEEP

    def set_decision(self, index: int, decision: str):
        it = self.items[index]
        it.decision = decision
        it.auto = False

    def group_items(self, group_id: int) -> List[int]:
        if 0 <= group_id < len(self.groups):
            return list(self.groups[group_id])
        return []

    def set_group_keep_count(self, group_id: int, keep_count: int):
        """显式决定当前相似组保留几张：按「无严重曝光优先、更清晰优先」
        保留 keep_count 张，其余淘汰。"""
        idxs = self.group_items(group_id)
        if not idxs:
            return
        pool = [i for i in idxs if not self.items[i].hard_reason]
        pool.sort(key=lambda i: _rank_key(self.items[i].rec), reverse=True)
        keep_set = set(pool[:max(0, keep_count)])
        for i in idxs:
            it = self.items[i]
            if it.hard_reason:
                it.decision = REJECT
            else:
                it.decision = KEEP if i in keep_set else REJECT
            it.auto = False

    def clear_group_decisions(self, group_id: int):
        """把当前相似组恢复为未确认状态；硬性废片仍保持淘汰。"""
        for i in self.group_items(group_id):
            it = self.items[i]
            it.decision = REJECT if it.hard_reason else PENDING
            it.auto = False

    def counts(self) -> Dict[str, int]:
        c = {PENDING: 0, KEEP: 0, REJECT: 0}
        for it in self.items:
            c[it.decision] = c.get(it.decision, 0) + 1
        return c

    # ---------------- 落地 ----------------
    def discard_dir(self) -> str:
        return os.path.join(self.root, DISCARD_DIR_NAME) if self.root else ""

    def last_move_manifest_path(self) -> str:
        target = self.discard_dir()
        return os.path.join(target, LAST_MOVE_MANIFEST) if target else ""

    def _read_last_move_manifest(self) -> Dict[str, object]:
        path = self.last_move_manifest_path()
        if not path or not os.path.isfile(path):
            return {"entries": []}
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            return {"entries": []}
        if not isinstance(data, dict):
            return {"entries": []}
        entries = data.get("entries")
        if not isinstance(entries, list):
            entries = []
        return {**data, "entries": entries}

    def _write_last_move_manifest(self, entries: List[Dict[str, str]]):
        path = self.last_move_manifest_path()
        if not path:
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"entries": entries}, fh, ensure_ascii=False, indent=2)

    def last_move_count(self) -> int:
        return len(self._read_last_move_manifest().get("entries", []))

    def has_restore_point(self) -> bool:
        return self.last_move_count() > 0

    def apply(self, on_progress: Optional[Callable] = None
              ) -> Tuple[int, List[Tuple[str, str]]]:
        """把标记为淘汰的照片移动到「已淘汰」目录。返回 (成功数, [(路径, 失败原因)])。

        只移动、不删除；同卷用 os.rename（快且保留元数据），跨卷退回 shutil.move。
        """
        target = self.discard_dir()
        if not target:
            return 0, []
        targets = [it for it in self.items if it.decision == REJECT]
        moved = 0
        failed: List[Tuple[str, str]] = []
        moved_entries: List[Dict[str, str]] = []
        for n, it in enumerate(targets):
            src = it.rec.path
            if on_progress:
                on_progress("move", n, len(targets), it.name)
            if not os.path.isfile(src):
                failed.append((src, "文件已不存在"))
                continue
            try:
                rel = os.path.relpath(src, self.root)
            except ValueError:
                rel = os.path.basename(src)
            if rel.startswith(".."):
                rel = os.path.basename(src)
            dst = _unique_path(os.path.join(target, rel))
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                try:
                    os.rename(src, dst)
                except OSError:
                    shutil.move(src, dst)
                moved += 1
                moved_entries.append({"src": src, "dst": dst})
            except Exception as exc:
                failed.append((src, str(exc)))
        if moved_entries:
            self._write_last_move_manifest(moved_entries)
        return moved, failed

    def restore_last_move(self, on_progress: Optional[Callable] = None
                          ) -> Tuple[int, List[Tuple[str, str]]]:
        """撤销最近一次移出；若原路径已被占用，则自动改名恢复，绝不覆盖现有文件。"""
        manifest = self._read_last_move_manifest()
        entries = manifest.get("entries", [])
        if not entries:
            return 0, []

        restored = 0
        failed: List[Tuple[str, str]] = []
        remaining: List[Dict[str, str]] = []
        for n, entry in enumerate(entries):
            src = str(entry.get("dst", ""))
            original = str(entry.get("src", ""))
            if on_progress:
                on_progress("restore", n, len(entries), os.path.basename(original or src))
            if not src or not original or not os.path.exists(src):
                failed.append((src or original, "文件已不存在"))
                continue
            dst = _unique_path(original)
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                try:
                    os.rename(src, dst)
                except OSError:
                    shutil.move(src, dst)
                restored += 1
            except Exception as exc:
                failed.append((src, str(exc)))
                remaining.append(entry)
        if remaining:
            self._write_last_move_manifest(remaining)
        else:
            path = self.last_move_manifest_path()
            if path and os.path.exists(path):
                os.remove(path)
        return restored, failed

    def drop_missing(self) -> int:
        """移除磁盘上已不存在的条目，并同步重建相似组下标。"""
        old_items = self.items
        old_to_new = {
            old_i: new_i
            for new_i, old_i in enumerate(
                i for i, it in enumerate(old_items) if os.path.exists(it.rec.path)
            )
        }
        self.items = [old_items[i] for i in sorted(old_to_new)]
        for it in self.items:
            it.group = -1

        updated_groups: List[List[int]] = []
        for group in self.groups:
            kept = [old_to_new[i] for i in group if i in old_to_new]
            if len(kept) < 2:
                continue
            group_id = len(updated_groups)
            for i in kept:
                self.items[i].group = group_id
            updated_groups.append(kept)
        self.groups = updated_groups
        return len(old_items) - len(self.items)
