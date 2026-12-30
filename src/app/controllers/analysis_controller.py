"""分析主控：把各业务模块串成一条流水线。

回调签名：
    on_progress(stage: str, current: int, total: int, message: str)
    on_done(summary: dict)

stage ∈ preprocess | ai | export | done
summary 含 results / rejected / tier1 / tier2 / tier3 / output_dir / dedup_*

三档分法：
    tier1 精选：top_n 张（无论分数）
    tier2 良好：非精选中 grade >= A（>= 80）
    tier3 普通：其余非废片候选（grade < 80）
所有信息都汇总进 HTML 报告（精选/良好/普通 三档卡片 + 废片名称+原因 + 去重说明）。
"""
import base64
import concurrent.futures as _cf
import os
import threading
import time

from src.core.ai.factory import build_model
from src.core.ai.prompt_templates import scoring_prompt
from src.core.ai.response_parser import NON_PHOTO_CATEGORY, format_publish
from src.core.ai.score_cache import save_scores
from src.core.image_io import humanize_exif, make_thumbnail
from src.core.preprocessing.deduplication import DEDUP_LEVELS, DEFAULT_DEDUP_LEVEL
from src.core.preprocessing.quality_filter import (
    collect_dedup_groups, filter_photos,
)
from src.core.report.html_report import render_report
from src.core.retouch.lr_advice import (
    format_lr, lr_copy_text, lr_note, lr_params,
)
from src.core.scoring.scorer import compute_total, grade
from src.core.photo_marks import is_rejected
from src.core.selection.grouping import SCENE_KEYWORDS, detect_scene, select_grouped
from src.core.selection.top_selector import export_organized
from src.utils.logger import get_logger

logger = get_logger("analysis")

# 估算「节省的人工时间」基准：人工逐张浏览+评分+筛选一张照片的耗时（秒）
_SECONDS_PER_PHOTO = 30

# AI 评分并发上限：用线程池同时发多个视觉请求，大批量等待时间显著缩短。
# 上限 8 避免触发厂商单 key 并发限流（尤其免费模型）；下限 1 退化为串行。
_MAX_CONCURRENCY = 4
_CONCURRENCY_CAP = 8


def _fmt_duration(seconds: float) -> str:
    """把秒数格式化为「X 分 Y 秒 / X 时 Y 分」等人类可读串。"""
    s = int(round(seconds))
    if s < 60:
        return f"{s} 秒"
    m, sec = divmod(s, 60)
    if m < 60:
        return f"{m} 分 {sec} 秒"
    h, m = divmod(m, 60)
    return f"{h} 时 {m} 分"


def _is_non_photo(rec) -> bool:
    """是否为「非照片」（截图/信息图/界面等）。提示词要求模型把这类图的分数全填 0。"""
    try:
        return (rec.ai or {}).get("category") == NON_PHOTO_CATEGORY
    except Exception:
        return False


def _split_tiers(results, top_n: int):
    """把全部 candidate 按分数拆成 三档。

    tier1 精选：**先按时间/画面相似度分组，再组内轮转选代表**（每组最多 2 张），
    避免同一场景连拍霸榜；凑不满名额时才用全局高分补齐。
    tier2 良好：剩余中 grade >= A（>= 80）。
    tier3 普通：剩余中 grade < A。
    排序均按 score 降序。

    **「非照片」永远不进 tier1**：截图/信息图这类图片即使被模型误打了高分，也不该
    挤掉真实照片。它们按分数落到 tier2/tier3（通常为 0 分 → 普通）。
    **用户标了 reject 的照片不进 tier1**：人工判断优先于算法推荐。
    """
    ranked = sorted(results, key=lambda r: r.total_score, reverse=True)
    photos = [r for r in ranked
              if not _is_non_photo(r) and not is_rejected(r.path)]
    # groupByContent：按主力类别猜题材，选内容词表，把同一主体的照片跨时间并组，
    # 避免「同主体不同时刻」各占一个精选名额。不改分组阈值（仍走默认 2s/8/2）。
    keywords = SCENE_KEYWORDS.get(detect_scene(photos), [])
    tier1 = select_grouped(photos, top_n, keywords=keywords)
    # 用 id() 做归属判定：PhotoRecord 是 dataclass，`in`/`==` 会按字段比较，
    # 两条字段相同的记录可能被误判为同一张 → 必须按身份划分。
    pick_ids = {id(r) for r in tier1}
    rest = [r for r in ranked if id(r) not in pick_ids]
    tier2 = [r for r in rest if r.total_score >= 80.0 and not _is_non_photo(r)]
    tier2_ids = {id(r) for r in tier2}
    tier3 = [r for r in rest if id(r) not in tier2_ids]
    return tier1, tier2, tier3


def _filter_tier1_by_confirm(tier1, picked_paths):
    """按用户确认结果过滤 tier1。

    picked_paths 为 None 表示「跳过确认，按 AI 推荐」（不改）；为列表时
    只保留路径在列表中的记录（不改变原有排序）。
    """
    if picked_paths is None:
        return tier1
    keep = set(picked_paths)
    return [r for r in tier1 if r.path in keep]


class AnalysisController:
    def __init__(self):
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self, image_paths, model_id, api_key, output_dir, top_n=10,
            options=None, model_override="", base_url_override="", on_progress=None,
            on_done=None, on_cancelled=None, concurrency=None, confirm_tier1=None):
        t_start = time.monotonic()

        def progress(stage, cur, total, msg=""):
            if on_progress:
                on_progress(stage, cur, total, msg)

        # 先校验模型：若用户误填纯文本模型，应立即提示，避免白做本地预处理后
        # 才把每张图片的请求失败静默记为 0 分。
        model = build_model(model_id, api_key, model_override=model_override,
                            base_url_override=base_url_override)
        prompt = scoring_prompt()
        quick_review = bool((options or {}).get("quick_review"))

        progress("preprocess", 0, len(image_paths), "本地预处理中（去重/相似/模糊/曝光/分辨率）…")
        _pre_workers = min(8, (os.cpu_count() or 4))
        candidates, rejected = filter_photos(
            image_paths, options,
            on_progress=lambda s, c, t, m: progress(s, c, t, m),
            max_workers=_pre_workers,
        )
        if quick_review:
            # 单张体检的用途是“看这张图怎么改”，低分辨率、暗调或轻微模糊也应交给
            # 视觉模型点评；只有真正无法解码的文件仍保留为拒绝项。
            reviewable = [r for r in rejected if not r.reject_reason.startswith("无法读取：")]
            for rec in reviewable:
                rec.status = "candidate"
                rec.reject_reason = ""
            candidates.extend(reviewable)
            rejected = [r for r in rejected if r not in reviewable]
        dedup_groups = collect_dedup_groups(rejected)
        dedup_count = sum(len(g["similar"]) for g in dedup_groups)
        dedup_level = (options or {}).get("dedup_level", DEFAULT_DEDUP_LEVEL)
        if dedup_level not in DEDUP_LEVELS:
            dedup_level = DEFAULT_DEDUP_LEVEL
        progress("preprocess", len(image_paths), len(image_paths),
                 f"候选 {len(candidates)} 张，去重 {dedup_count} 张，淘汰废片 {len(rejected)} 张")

        results = []
        total = len(candidates)
        if quick_review and not total:
            detail = rejected[0].reject_reason if rejected else "未识别为可处理的图片"
            raise RuntimeError(f"所选图片无法读取，无法进行单张体检：{detail}")
        succeeded = 0
        analysed = 0          # 真正跑完并提交的张数（停止时不能拿全部候选数冒充）
        failures = []
        token_input = 0
        token_output = 0
        scored = {}  # path -> (mtime, data)，分析结束前批量写缓存

        conc = concurrency or (options or {}).get("concurrency")
        try:
            conc = max(1, min(int(conc or _MAX_CONCURRENCY), _CONCURRENCY_CAP))
        except (TypeError, ValueError):
            conc = _MAX_CONCURRENCY

        def _one(rec):
            """单张评分；返回 (rec, ai, total_score, err)。"""
            if self._stop_event.is_set():
                return rec, {}, 0.0, "已停止"
            try:
                ai = model.analyze(rec.path, prompt)
                total_score = compute_total(ai.get("scores", {}))
                return rec, ai, total_score, None
            except Exception as e:
                return rec, {}, 0.0, str(e)

        def _commit(rec, ai, total_score, err):
            nonlocal succeeded, token_input, token_output
            rec.ai = ai
            rec.total_score = total_score
            if err:
                logger.error(f"AI 分析失败 {rec.path}: {err}")
                failures.append(err)
            else:
                succeeded += 1
                usage = getattr(model, "usage", None) or {}
                token_input += int(usage.get("input_tokens", 0) or 0)
                token_output += int(usage.get("output_tokens", 0) or 0)
                try:
                    scored[rec.path] = (os.path.getmtime(rec.path),
                                        {"scores": ai.get("scores", {}),
                                         "total": total_score,
                                         "category": ai.get("category", ""),
                                         "review": ai.get("review", "")})
                except OSError:
                    pass

        if conc <= 1 or total <= 1:
            # 串行退路：单张或显式并发=1
            for i, rec in enumerate(candidates):
                if self._stop_event.is_set():
                    break
                progress("ai", i, total, f"AI 评分 {i + 1}/{total}：{os.path.basename(rec.path)}")
                rec, ai, total_score, err = _one(rec)
                _commit(rec, ai, total_score, err)
                analysed = i + 1
                progress("ai", i + 1, total, f"AI 评分 {i + 1}/{total}：{os.path.basename(rec.path)}")
            results = list(candidates)
        else:
            # 并发：线程池同时发多个视觉请求
            lock = threading.Lock()
            done = 0
            ex = _cf.ThreadPoolExecutor(max_workers=conc)
            try:
                futs = [ex.submit(_one, rec) for rec in candidates]
                for fut in _cf.as_completed(futs):
                    if self._stop_event.is_set():
                        break
                    rec, ai, total_score, err = fut.result()
                    with lock:
                        _commit(rec, ai, total_score, err)
                        done += 1
                        analysed = done
                        progress("ai", done, total,
                                 f"AI 评分 {done}/{total}：{os.path.basename(rec.path)}")
            finally:
                # 不能用 `with`：它的 __exit__ == shutdown(wait=True)，会把在飞的
                # AI 请求全 join 完才返回——单张几十秒，点「停止」等于没反应。
                # 原来在循环里调 shutdown(wait=False) 是无效的，with 退出时会再等一次。
                ex.shutdown(wait=not self._stop_event.is_set(),
                            cancel_futures=True)
            results = list(candidates)

        # 批量写分数缓存（图库页读它显示角标/排序）
        save_scores(scored)

        # 所有候选图都请求失败时，不能生成一份看似完成、实则全 0 分的报告。
        # 这通常是模型不支持图片、账号余额不足、Key 无权限等配置问题。
        if total and not succeeded:
            detail = failures[0] if failures else "未获得模型响应"
            raise RuntimeError(
                f"AI 评分全部失败，未生成报告。请检查视觉模型、API Key 和账号余额/资源包。"
                f"首个错误：{detail}"
            )

        # 用户点击「停止」：不导出、不出报告、不按「完成」回调。
        # 否则会把只分析了一半的候选集当成完整结果归档，报告里的平均分
        # 仍按全量分母计算，用户看到的是「已成功完成」的错误结论。
        if self._stop_event.is_set():
            logger.info("分析已被用户停止，已分析 %d/%d 张，跳过导出与报告生成",
                        analysed, total)
            progress("cancelled", analysed, total, "已停止")
            if on_cancelled:
                on_cancelled({
                    "reason": "用户停止",
                    "analysed": analysed,
                    "total": total,
                    "output_dir": output_dir,
                })
            return

        duration_sec = max(0.0, time.monotonic() - t_start)
        token_total = token_input + token_output
        ai_count = len(results)
        saved_sec = 0 if quick_review else int(len(image_paths) * _SECONDS_PER_PHOTO)

        tier1, tier2, tier3 = _split_tiers(results, 1 if quick_review else top_n)
        if quick_review:
            # 高频单张体检只在界面展示结果：不复制原图、不生成报告、不写入批量历史。
            progress("done", 1, 1, "单张体检完成")
            if on_done:
                on_done({
                    "results": results,
                    "rejected": rejected,
                    "tier1": tier1,
                    "tier2": tier2,
                    "tier3": tier3,
                    "output_dir": "",
                    "dedup_level": dedup_level,
                    "dedup_count": dedup_count,
                    "dedup_groups": dedup_groups,
                    "duration_sec": round(duration_sec, 1),
                    "duration_text": _fmt_duration(duration_sec),
                    "ai_count": ai_count,
                    "tokens": {
                        "input_tokens": token_input,
                        "output_tokens": token_output,
                        "total": token_total,
                    },
                    "saved_sec": 0,
                    "saved_time": "",
                    "quick_review": True,
                    "export_error_count": 0,
                })
            return

        # 精选确认制：归档前把 AI 推荐的 TopN 交给用户勾选（在工作线程里阻塞等待，
        # UI 侧通过跨线程信号弹模态框、结束后放行）。confirm_tier1 返回 None = 跳过确认。
        # 非照片已由 _split_tiers 挡在 tier1 之外，这里只让用户做最终取舍。
        if confirm_tier1 and tier1:
            progress("confirm", 0, 1, "等待确认精选…")
            items = [{
                "path": r.path,
                "name": r.name,
                "score": round(r.total_score, 1),
                "grade": grade(r.total_score),
            } for r in tier1]
            picked = confirm_tier1(items)
            # 用户可能在对话框打开期间点了「停止」：视为取消，不归档。
            if self._stop_event.is_set():
                logger.info("用户在精选确认期间停止，已分析 %d/%d 张，跳过导出与报告生成",
                            len(results), total)
                progress("cancelled", len(results), total, "已停止")
                if on_cancelled:
                    on_cancelled({
                        "reason": "用户停止",
                        "analysed": len(results),
                        "total": total,
                        "output_dir": output_dir,
                    })
                return
            tier1 = _filter_tier1_by_confirm(tier1, picked)

        progress("export", 0, 1, "归档照片与生成报告…")
        archive_all = bool((options or {}).get("archive_all", True))
        keep_structure = bool((options or {}).get("keep_structure", False))
        auto_rename = bool((options or {}).get("auto_rename", False))
        try:
            src_root = os.path.commonpath(image_paths) if image_paths else ""
        except Exception:
            src_root = ""
        _, export_errors = export_organized(
            tier1, tier2, tier3, rejected, output_dir,
            archive_all=archive_all, keep_structure=keep_structure,
            auto_rename=auto_rename, src_root=src_root,
        )
        if export_errors:
            logger.error("归档复制失败 %d 个文件，首个错误：%s",
                         len(export_errors), export_errors[0])

        avg = round(sum(r.total_score for r in results) / total, 1) if total else 0
        render_report({
            "analysis_time": time.strftime("%Y-%m-%d %H:%M"),
            "total": len(image_paths),
            "picked": len(tier1),
            "tier2_count": len(tier2),
            "tier3_count": len(tier3),
            "avg_score": avg,
            "duration_sec": round(duration_sec, 1),
            "duration_text": _fmt_duration(duration_sec),
            "ai_count": ai_count,
            "tokens": {
                "input_tokens": token_input,
                "output_tokens": token_output,
                "total": token_total,
            },
            "saved_sec": saved_sec,
            "saved_time": _fmt_duration(saved_sec),
            "dedup_level": dedup_level,
            "dedup_count": dedup_count,
            "dedup_groups": dedup_groups,
            "tier1": [_card(r) for r in tier1],
            "tier2": [_card(r) for r in tier2],
            "tier3": [_card(r) for r in tier3],
            "rejected": [_rejected_card(r) for r in rejected],
        }, os.path.join(output_dir, "摄影报告.html"))

        progress("done", 1, 1, "完成")
        if on_done:
            on_done({
                "results": results,
                "rejected": rejected,
                "tier1": tier1,
                "tier2": tier2,
                "tier3": tier3,
                "output_dir": output_dir,
                "dedup_level": dedup_level,
                "dedup_count": dedup_count,
                "dedup_groups": dedup_groups,
                "duration_sec": round(duration_sec, 1),
                "duration_text": _fmt_duration(duration_sec),
                "ai_count": ai_count,
                "tokens": {
                    "input_tokens": token_input,
                    "output_tokens": token_output,
                    "total": token_total,
                },
            "saved_sec": saved_sec,
            "saved_time": _fmt_duration(saved_sec),
            "export_error_count": len(export_errors),
        })


def _thumb_data_url(path: str) -> str:
    data = make_thumbnail(path, size=640)
    if not data:
        return ""
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


def _card(rec):
    lr = rec.ai.get("lr_advice", {})
    publish = format_publish(rec.ai.get("publish", {}))
    return {
        "path": rec.path,
        "name": rec.name,
        "score": round(rec.total_score, 1),
        "grade": grade(rec.total_score),
        "review": rec.ai.get("review", ""),
        "retouch": format_lr(lr),
        "lr_params": lr_params(lr),
        "lr_copy": lr_copy_text(lr),
        "lr_note": lr_note(lr),
        "category": rec.ai.get("category", ""),
        "publish": publish,
        "publish_copy": publish,
        "exif": humanize_exif(rec.meta.exif),
        "thumb": _thumb_data_url(rec.path),
    }


def _rejected_card(rec):
    return {
        "name": rec.name,
        "path": rec.path,
        "reason": rec.reject_reason,
        "is_dup": bool(rec.dup_of),
        "dup_of": os.path.basename(rec.dup_of) if rec.dup_of else "",
    }
