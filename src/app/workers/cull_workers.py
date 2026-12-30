"""选片页与图库的后台线程：目录扫描、缩略图流式加载、大图预览解码、拍摄时间读取。

都必须异步——RAW 内嵌缩略图虽快，但全幅解码（大图预览）是秒级的；递归扫描大目录
可达十几秒；逐张读 EXIF 也不便宜。同步做都会直接卡死界面。
"""
import os

from PySide6.QtCore import QThread, Signal

from src.core.ai.factory import build_text_model
from src.core.culling.session import DEFAULT_BLUR_THRESHOLD, CullSession
from src.core.culling.thumb_cache import ThumbCache
from src.core.image_io import encode_jpeg
from src.utils.logger import get_logger

logger = get_logger()


class NlCullWorker(QThread):
    """AI 指挥官：把照片池摘要 + 用户指令交给文本模型，返回 keep/reject 计划。"""

    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, model_id, api_key, base_url, override, command, items, parent=None):
        super().__init__(parent)
        self._m = (model_id, api_key, base_url, override)
        self._command = command
        self._items = list(items)

    def run(self):
        try:
            from src.core.ai.nl_cull import nl_cull_prompt, parse_nl_response, summarize_items
            model_id, api_key, base_url, override = self._m
            model = build_text_model(model_id, api_key, base_url_override=base_url,
                                     model_override=override)
            prompt = nl_cull_prompt(self._command, summarize_items(self._items))
            raw = model.chat(prompt, max_tokens=2000, temperature=0.2)
            plan = parse_nl_response(raw, len(self._items))
            if not plan.get("keep") and not plan.get("reject"):
                self.failed.emit("AI 认为没有需要调整的照片（或指令不够明确）。")
                return
            self.done.emit(plan)
        except Exception as e:
            logger.warning("AI 指挥官失败：%s", e)
            self.failed.emit(str(e))


class _Abort(Exception):
    """扫描被用户中止。"""


class CullScanWorker(QThread):
    """扫描目录 → 计算指标 → 相似分组 → 自动预选。"""
    progress = Signal(str, int, int, str)   # stage, current, total, message
    scan_done = Signal()
    cancelled = Signal()
    error = Signal(str)

    def __init__(self, session: CullSession, paths, level: str, keep_per_group: int,
                 blur_threshold: float = DEFAULT_BLUR_THRESHOLD, parent=None):
        super().__init__(parent)
        self._session = session
        self._paths = list(paths)
        self._level = level
        self._keep = keep_per_group
        self._blur = blur_threshold
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        def on_progress(stage, cur, total, msg):
            if self._stop:
                raise _Abort()
            self.progress.emit(stage, cur, total, msg)

        try:
            self._session.scan(self._paths, on_progress=on_progress,
                               blur_threshold=self._blur,
                               max_workers=min(8, (os.cpu_count() or 4)))
            self._session.build_groups(self._level)
            self._session.auto_decide(self._keep)
        except _Abort:
            self.cancelled.emit()
            return
        except Exception as exc:
            logger.exception("[DIAG] CullScanWorker 扫描失败")
            self.error.emit(str(exc))
            return
        self.scan_done.emit()


class ShootTimeLoader(QThread):
    """后台补齐照片的「拍摄时间」（EXIF DateTimeOriginal），供按拍摄时间排序。

    为什么要后台：逐张读 EXIF（RAW 还要开 rawpy 头信息）大目录下会阻塞很久，
    放主线程会假死。读到的结果会进 `shoot_time` 的持久缓存，第二次秒开。

    token 用于丢弃过期批次（用户已切换目录/重新扫描）。
    """
    progress = Signal(int, int, int)   # token, done, total
    done = Signal(int)                 # token

    def __init__(self, paths, token: int, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._token = token
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        from src.core.shoot_time import warm

        def on_progress(done, total):
            if not self._stop:
                self.progress.emit(self._token, done, total)

        try:
            warm(self._paths, progress_cb=on_progress, should_stop=lambda: self._stop)
        except Exception:
            logger.exception("读取拍摄时间失败")
        if not self._stop:
            self.done.emit(self._token)


class DirScanWorker(QThread):
    """后台递归扫描照片目录（图库用）。

    为什么需要：`list_images()` 在主线程跑大目录会长时间无响应——实测扫主目录要
    **17.8 秒**（3 万多张，还会进 Library/.Trash），用户看到的就是"点了没反应/假死"。
    放到线程里之后界面不阻塞，还能显示进度、并随时取消。

    遍历/排除逻辑复用 `file_utils.iter_images`，与 `list_images` 同一份实现。
    """
    progress = Signal(int, int, int, str)  # token, 已找到张数, 已扫目录数, 当前目录名
    done = Signal(int, list)           # token, paths
    cancelled = Signal(int)            # token

    def __init__(self, folder: str, exclude_dirs=(), token: int = 0, parent=None):
        super().__init__(parent)
        self._folder = folder
        self._exclude = list(exclude_dirs or [])
        self._token = token
        self._stop = False
        self._dirs = 0
        self._current = ""

    def stop(self):
        self._stop = True

    def _on_dir(self, root: str) -> None:
        self._dirs += 1
        self._current = os.path.basename(root) or root

    def run(self):
        from src.utils.file_utils import iter_images

        paths: list = []
        last_emit = 0
        try:
            for p in iter_images(self._folder, self._exclude,
                                 should_stop=lambda: self._stop,
                                 on_dir=self._on_dir):
                if self._stop:
                    break
                paths.append(p)
                # 节流：每 200 张或每 20 个目录报一次，避免信号把主线程刷爆
                if len(paths) - last_emit >= 200 or self._dirs % 20 == 0:
                    last_emit = len(paths)
                    self.progress.emit(self._token, len(paths), self._dirs, self._current)
        except Exception:
            logger.exception("扫描目录失败：%s", self._folder)
        if self._stop:
            self.cancelled.emit(self._token)
            return
        self.done.emit(self._token, paths)


class ThumbLoader(QThread):
    """流式生成缩略图，边算边发，避免几百张图一次算完才显示。

    token 用于区分不同批次的扫描结果：用户重新扫描后，旧批次迟到的
    信号会被界面丢弃，不会把缩略图贴到错位的项目上。
    """
    thumb_ready = Signal(int, int, bytes)   # token, index, jpeg bytes
    done = Signal(int)                      # token

    def __init__(self, cache: ThumbCache, paths, token: int, parent=None):
        super().__init__(parent)
        self._cache = cache
        self._paths = list(paths)
        self._token = token
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        for idx, path in enumerate(self._paths):
            if self._stop:
                return
            try:
                data = self._cache.get(path)
            except Exception:
                data = None
            if data and not self._stop:
                self.thumb_ready.emit(self._token, idx, data)
        if not self._stop:
            self.done.emit(self._token)


class PreviewLoader(QThread):
    """单张大图预览解码（RAW 全幅，秒级）。

    LibRaw 的单次解码不能可靠地中途取消，因此用 token 丢弃旧请求的迟到结果，
    这样快速切换照片也不会把上一张图覆盖到当前预览上。
    """
    ready = Signal(int, bytes)       # token, jpeg bytes
    failed = Signal(int, str)        # token, message

    def __init__(self, path: str, token: int, longest: int = 1600, parent=None):
        super().__init__(parent)
        self._path = path
        self._token = token
        self._longest = longest

    def run(self):
        try:
            data = encode_jpeg(self._path, longest=self._longest)
        except Exception as exc:
            self.failed.emit(self._token, str(exc))
            return
        if data:
            self.ready.emit(self._token, data)
        else:
            self.failed.emit(self._token, "无法解码该图片")


class GpsLoader(QThread):
    """后台补齐照片 GPS 定位（gallery_meta.warm 带两级缓存，通常只第一次慢）。"""

    progress = Signal(int, int, int)   # token, done, total
    done = Signal(int, dict)           # token, {path: (lat, lon) | ""}

    def __init__(self, paths, token, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._token = token
        self._stop_flag = False

    def stop(self):
        self._stop_flag = True

    def run(self):
        from src.core import gallery_meta as location
        result = location.warm(
            self._paths,
            progress_cb=lambda d, t: self.progress.emit(self._token, d, t),
            should_stop=lambda: self._stop_flag,
        )
        self.done.emit(self._token, result)


class FaceLoader(QThread):
    """后台补齐人脸数（faces.warm 带两级缓存，Vision 约 0.08s/张，只第一次慢）。"""

    progress = Signal(int, int, int)   # token, done, total
    done = Signal(int, dict)           # token, {path: 人脸数}（-1 = 判定不了）

    def __init__(self, paths, token, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._token = token
        self._stop_flag = False

    def stop(self):
        self._stop_flag = True

    def run(self):
        from src.core import faces
        result = faces.warm(
            self._paths,
            progress_cb=lambda d, t: self.progress.emit(self._token, d, t),
            should_stop=lambda: self._stop_flag,
        )
        self.done.emit(self._token, result)


class FacePrintLoader(QThread):
    """后台补齐人脸特征（同一人聚类用；比人脸数慢，单独一条流水线）。"""

    progress = Signal(int, int, int)   # token, done, total
    done = Signal(int, dict)           # token, {path: [128 维特征, ...]}

    def __init__(self, paths, token, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._token = token
        self._stop_flag = False

    def stop(self):
        self._stop_flag = True

    def run(self):
        from src.core import faces
        result = faces.warm_faceprints(
            self._paths,
            progress_cb=lambda d, t: self.progress.emit(self._token, d, t),
            should_stop=lambda: self._stop_flag,
        )
        self.done.emit(self._token, result)


class TagWorker(QThread):
    """AI 打标签：视觉模型逐张打标（tagger.warm 自带持久缓存，只跑未打过的）。"""

    progress = Signal(int, int, str)   # token, done, total
    done = Signal(int, dict, int)      # token, {path: tags dict}, 失败数
    failed = Signal(str)

    def __init__(self, vision_args, paths, token, parent=None):
        super().__init__(parent)
        self._va = vision_args          # (model_id, api_key, base_url, override)
        self._paths = list(paths)
        self._token = token
        self._stop_flag = False

    def stop(self):
        self._stop_flag = True

    def run(self):
        from src.core.ai import tagger
        model_id, api_key, base_url, override = self._va

        def factory():
            from src.core.ai.factory import build_model
            return build_model(model_id, api_key, base_url_override=base_url,
                               model_override=override)

        errors = {"n": 0}

        def cb(done, total, path):
            self.progress.emit(self._token, done, total)

        try:
            # warm 内部单张失败会记空 dict；这里统计失败数
            def model_factory():
                return _CountingModel(factory(), errors)

            result = tagger.warm(self._paths, model_factory,
                                 progress_cb=cb, should_stop=lambda: self._stop_flag)
            self.done.emit(self._token, result, errors["n"])
        except Exception as e:
            logger.warning("AI 打标签失败：%s", e)
            self.failed.emit(str(e))


class _CountingModel:
    """包装视觉模型，统计单张打标失败次数（异常原样上抛）。"""

    def __init__(self, inner, errors):
        self._inner = inner
        self._errors = errors

    def respond_text(self, path, prompt, max_tokens=400):
        try:
            return self._inner.respond_text(path, prompt, max_tokens=max_tokens)
        except Exception:
            self._errors["n"] += 1
            raise


class FindWorker(QThread):
    """AI 找图：文本模型解析检索条件（1 次调用），失败自动本地兜底（在核心层）。"""

    done = Signal(int, dict)
    failed = Signal(int, str)

    def __init__(self, text_args, query, items, extra, token, parent=None):
        super().__init__(parent)
        self._ta = text_args            # (model_id, api_key, base_url, override)
        self._query = query
        self._items = items             # [{"path","tags","category","score","year",...}]
        self._extra = extra             # {"available_tags":[], "categories":[], "years":[]}
        self._token = token

    def run(self):
        from src.core.ai import finder
        model_id, api_key, base_url, override = self._ta
        try:
            from src.core.ai.factory import build_text_model
            model = None
            if api_key:
                model = build_text_model(model_id, api_key, base_url_override=base_url,
                                         model_override=override)
            result = finder.search(self._query, self._items, text_model=model,
                                   available_tags=self._extra.get("available_tags"),
                                   categories=self._extra.get("categories"),
                                   years=self._extra.get("years"),
                                   places=self._extra.get("places"))
            self.done.emit(self._token, result)
        except Exception as e:
            self.failed.emit(self._token, str(e))


class JudgeWorker(QThread):
    """相似组 AI 裁决：视觉逐张描述（N 次）→ 文本对比裁决（1 次）。"""

    done = Signal(int, int, str, dict)   # token, winner_idx, reason, {idx: desc}
    failed = Signal(str)

    def __init__(self, vision_args, text_args, items, parent=None):
        super().__init__(parent)
        self._va = vision_args            # (model_id, api_key, base_url, override)
        self._ta = text_args
        self._items = list(items)         # [(idx, path, name)]

    def run(self):
        try:
            from src.core.ai.factory import build_model, build_text_model
            from src.core.ai.group_judge import (
                VISION_PROMPT, compare_prompt, parse_judge_response,
            )
            vm = build_model(*self._va)
            descs = []
            for idx, path, name in self._items:
                try:
                    descs.append((idx, name, str(vm.respond_text(path, VISION_PROMPT, max_tokens=140)).strip()))
                except Exception as exc:
                    logger.warning("裁决视觉描述失败 %s: %s", name, exc)
            if not descs:
                self.failed.emit("所有照片的视觉描述都失败了。")
                return
            tm = build_text_model(*self._ta)
            raw = tm.chat(compare_prompt(descs), max_tokens=400, temperature=0.2)
            winner, reason = parse_judge_response(raw, {i for i, _, _ in descs})
            self.done.emit(0, winner, reason, {i: d for i, _, d in descs})
        except Exception as e:
            logger.warning("AI 裁决失败：%s", e)
            self.failed.emit(str(e))


class PropsLoader(QThread):
    """后台读取照片属性（EXIF + 原始尺寸），逐张回传。

    为什么必须异步：RAW 走 exifread（整段解析）+ rawpy 读文件头，单张约 0.3–1.2 秒；
    放在主线程会让图库查看器切图、属性对话框多选时明显卡顿。
    `photo_properties(path, meta=meta)` 复用同一份 EXIF，避免读两遍盘。
    """

    ready = Signal(int, int, list, tuple)     # token, index, rows, (w, h)
    failed = Signal(int, int, str)            # token, index, message

    def __init__(self, paths, token: int = 0, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._token = token
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        from src.core.image_io import extract_exif, photo_properties
        for idx, path in enumerate(self._paths):
            if self._stop:
                return
            try:
                meta = extract_exif(path)
                dims = (int(meta.get("width") or 0), int(meta.get("height") or 0))
                rows = photo_properties(path, meta=meta)
            except Exception as exc:
                if not self._stop:
                    self.failed.emit(self._token, idx, f"{type(exc).__name__}: {exc}")
                continue
            if not self._stop:
                self.ready.emit(self._token, idx, rows, dims)