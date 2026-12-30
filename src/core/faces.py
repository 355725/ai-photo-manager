"""人脸数量（macOS Vision 框架，零模型）+ 两级缓存。

为什么走 Vision
--------------
本机 cv2 5.0 已**移除** `CascadeClassifier`、`cv2.data` 里也没有 haar 级联文件，
所以传统 haar 方案不可用；而 macOS 自带的 `VNDetectFaceRectanglesRequest`
原生给人脸框，零模型、零下载（实测约 0.08s/张，8 张合计 1.45s）。

用途
----
人像题材的「单人 / 双人 / 合影」分类（比 AI 标签可靠），也是后续「人脸/眼睛
清晰度」「闭眼过滤」的数据基础。

约定
----
- 键为绝对路径，用 **mtime 失效**（照片被编辑/旋转后旧值作废）；
- 内存 memo + 应用数据目录 JSON 两级缓存，第二次浏览零开销；
- 非 macOS / 缺 Vision 绑定时一律返回 `UNKNOWN`（-1），调用方当「未知」处理，
  不参与任何判定——**不猜**，避免把「测不出」当成「没有人脸」；
- 无 PySide 依赖，可在工作线程安全调用。
"""
import json
import os
import sys
import threading
from typing import Callable, Dict, Iterable, List, Optional

from src.utils.logger import get_logger

logger = get_logger()

_APP = "AI摄影管家"
_STORE_NAME = "face_counts.json"
_PRINT_STORE_NAME = "faceprints.json"

UNKNOWN = -1          # 判定不了（缺依赖 / 解码失败 / 非图片）

# 疑似闭眼阈值：眼睛点云「高/宽」比低于此值。
# 标定自真实样本（52 张照片、78 只眼睛）：中位 0.298，四分位 0.257–0.333，
# 下尾稀疏——只有 1 只 < 0.15，下一档就到 0.199。取 0.15 是**保守**选择：
# 本样本里只圈出 1.3%，宁漏勿错（闭眼判定在侧脸/低头时本来就不可靠）。
EYE_CLOSED_ASPECT = 0.15

# 人脸特征（VNCreateFaceprintRequest，128 维）——用于「同一人」聚类。
# 阈值靠**肉眼核对过的照片**定，不用代理真值（前两版都被实测证伪，见下）：
#   已确认「同一人」的距离：0.202、0.223、0.373、0.451、**0.584**（严重过曝+旋转的同一张脸）
#   已确认「不同人」的最小距离：**0.917**（老人 × 年轻人，9 对里最近的一对）
#   903 对人脸距离的分布里，**0.65~0.80 是空带**（0 对）→ 阈值取空带中央 0.7。
# 实测：0.5 与 0.7 得到完全相同的结果（真实照片 52 张 → 4 组：32/8/2/1），
# 0.35 会拆成 12 组（已确认同人的 0.373/0.451/0.584 三对都被拆开）。
# ⚠️ 踩过的坑：① 用「文件 mtime 相同」当同一人 → 复制来的照片 mtime 全是拷贝时间，
#    分组随机，误判「不可分离」；② 改用 EXIF 后把「不同次连拍」当不同人 → 其实多是
#    同一人的不同时刻。**只有肉眼核对过的距离才算真值。**
# ⚠️ 残留不确定：0.40~0.65 那一带同人与不同人的距离是**重叠**的，单靠一个全局阈值
#    无法完全分开——所以「人物」只用于浏览，绝不用于批量删除。
PERSON_DISTANCE = 0.7
PRINT_DIM = 128

_lock = threading.Lock()
_memo: Dict[tuple, int] = {}      # (abspath, mtime) -> 人脸数
_store: Optional[dict] = None     # {abspath: {"mtime": float, "n": int}}
_ready: Optional[bool] = None     # None=未探测；True/False=Vision 是否可用


def _store_path() -> str:
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.path.expanduser("~/.local/share")
    d = os.path.join(base, _APP)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, _STORE_NAME)


def _load() -> dict:
    global _store
    if _store is not None:
        return _store
    try:
        with open(_store_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        _store = data if isinstance(data, dict) else {}
    except Exception:
        _store = {}
    return _store


def _save() -> None:
    with _lock:
        try:
            with open(_store_path(), "w", encoding="utf-8") as f:
                json.dump(_load(), f, ensure_ascii=False)
        except Exception as exc:
            logger.warning("人脸数缓存保存失败：%s", exc)


def _mtime_of(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def available() -> bool:
    """Vision 是否可用（只探测一次，结果记住）。"""
    global _ready
    if _ready is None:
        try:
            import Vision  # noqa: F401
            from Foundation import NSURL  # noqa: F401
            from Quartz import CGImageSourceCreateWithURL  # noqa: F401
            _ready = True
        except Exception as exc:
            logger.info("人脸检测不可用（缺 Vision/Quartz 绑定）：%s", exc)
            _ready = False
    return bool(_ready)


def eyes_closed(aspect) -> bool:
    """眼睛纵横比 → 是否疑似闭眼。

    `aspect` 为 None（没测到眼睛/没测出）一律返回 False——**不确定就不判**，
    避免把「测不出」当成闭眼。
    """
    return aspect is not None and aspect < EYE_CLOSED_ASPECT


def _eye_aspect(region) -> Optional[float]:
    """单只眼睛的「高/宽」比。

    用点云外接框的宽高比，**不依赖点的顺序**（Vision 没承诺点的排列语义，
    照搬 dlib 的 6 点 EAR 顺序会算错）。睁眼时上下眼睑分开、比值大；
    闭眼时点云压成一条线、比值趋近 0。
    """
    try:
        n = region.pointCount()
        if n < 4:
            return None
        pts = region.normalizedPoints()
        xs = [pts[i].x for i in range(n)]
        ys = [pts[i].y for i in range(n)]
        w = max(xs) - min(xs)
        if w <= 1e-6:
            return None
        return float((max(ys) - min(ys)) / w)
    except Exception:
        return None


def _detect(path: str):
    """一次 landmarks 请求拿到 `(人脸数, 归一化人脸框, 最小眼睛纵横比)`。

    用 landmarks 而不是 rectangles：实测两者耗时相当（51 vs 61 ms/张），
    但 landmarks 顺带给出眼睛区域，闭眼判定就不用再跑第二次请求。
    框为 Vision 归一化坐标 `(x, y, w, h)`，**原点在左下角**。
    判定不了返回 `(UNKNOWN, [], None)`。
    """
    if not available():
        return UNKNOWN, [], None
    try:
        import Vision
        from Foundation import NSURL
        from Quartz import (
            CGImageSourceCreateImageAtIndex, CGImageSourceCreateWithURL,
        )
        src = CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(path), None)
        if src is None:
            return UNKNOWN, [], None
        img = CGImageSourceCreateImageAtIndex(src, 0, None)
        if img is None:
            return UNKNOWN, [], None
        req = Vision.VNDetectFaceLandmarksRequest.alloc().init()
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(img, None)
        ok, _err = handler.performRequests_error_([req], None)
        if not ok:
            return UNKNOWN, [], None
        boxes, aspects = [], []
        for r in (req.results() or []):
            try:
                bb = r.boundingBox()
                boxes.append((float(bb.origin.x), float(bb.origin.y),
                              float(bb.size.width), float(bb.size.height)))
            except Exception:
                continue
            try:
                lm = r.landmarks()
                if lm is None:
                    continue
                for region in (lm.leftEye(), lm.rightEye()):
                    a = _eye_aspect(region) if region is not None else None
                    if a is not None:
                        aspects.append(a)
            except Exception:
                continue
        return len(boxes), boxes, (min(aspects) if aspects else None)
    except Exception as exc:
        logger.debug("人脸检测失败：%s（%s）", exc, os.path.basename(str(path)))
        return UNKNOWN, [], None


def read_faces(path: str) -> int:
    """直接检测一张照片的人脸数；判定不了返回 UNKNOWN。任何异常都吞掉。"""
    return _detect(path)[0]


def _face_blur(path: str, boxes) -> Optional[float]:
    """最大那张脸的清晰度（Laplacian 方差）。

    与整体清晰度**同量纲**：都在 `load_gray_small(512)` 这张灰度小图上算，
    用的是同一个 `blur_score`，所以两者可直接比较/加权。
    取不到返回 None（不返回 999——那是「无法评估」的哨兵值，会把好照片拉低）。

    已知偏差：RAW 走内嵌缩略图（与整幅可能比例不同），归一化人脸框落点会略偏。
    """
    if not boxes:
        return None
    try:
        from src.core.image_io import load_gray_small
        from src.core.preprocessing.blur_detect import blur_score
        gray = load_gray_small(path, 512)
        if gray is None or not getattr(gray, "size", 0):
            return None
        h, w = gray.shape[:2]
        x, y, bw, bh = max(boxes, key=lambda b: b[2] * b[3])   # 最大的一张脸
        left = max(0, int(round(x * w)))
        top = max(0, int(round((1.0 - y - bh) * h)))           # Vision 原点在左下
        right = min(w, int(round((x + bw) * w)))
        bottom = min(h, int(round((1.0 - y) * h)))
        if right - left < 16 or bottom - top < 16:             # 太小没统计意义
            return None
        return float(blur_score(path, gray=gray[top:bottom, left:right]))
    except Exception as exc:
        logger.debug("人脸区域清晰度计算失败：%s（%s）", exc, os.path.basename(str(path)))
        return None


def _largest_box(boxes):
    """最大那张脸的归一化框 `[x, y, w, h]`（原点左下）；没有返回 None。"""
    if not boxes:
        return None
    b = max(boxes, key=lambda v: v[2] * v[3])
    return [round(float(v), 4) for v in b]


def _measure(path: str) -> dict:
    """检测一次，返回可直接入缓存的字段（人脸数 / 人脸区域清晰度 / 眼睛 / 最大人脸框）。"""
    n, boxes, eye = _detect(path)
    has_face = n > 0
    return {"n": int(n),
            "blur": _face_blur(path, boxes) if has_face else None,
            "eye": eye,
            "box": _largest_box(boxes) if has_face else None}


def cached(path: str, mtime: Optional[float] = None) -> Optional[int]:
    """只查缓存：命中返回人脸数（可为 UNKNOWN=-1）；未命中返回 None。"""
    abspath = os.path.abspath(path)
    mt = _mtime_of(path) if mtime is None else mtime
    hit = _memo.get((abspath, mt))
    if hit is not None:
        return hit
    entry = _load().get(abspath)
    if entry and abs(float(entry.get("mtime", 0)) - float(mt)) <= 1.0:
        n = int(entry.get("n", UNKNOWN))
        _memo[(abspath, mt)] = n
        return n
    return None


def cached_blur(path: str, mtime: Optional[float] = None) -> Optional[float]:
    """只查缓存里的**人脸区域清晰度**；没有可用数据返回 None。

    选片循环里必须用这个（只查缓存、不触发检测），否则每张都读盘会拖垮分析。
    None 表示「无数据」：未缓存 / 无人脸 / 裁切失败——调用方应回退到整体清晰度。
    """
    abspath = os.path.abspath(path)
    mt = _mtime_of(path) if mtime is None else mtime
    entry = _load().get(abspath)
    if not entry or abs(float(entry.get("mtime", 0)) - float(mt)) > 1.0:
        return None
    b = entry.get("blur")
    return float(b) if isinstance(b, (int, float)) and b > 0 else None


def cached_eye(path: str, mtime: Optional[float] = None) -> Optional[float]:
    """只查缓存里的**最小眼睛纵横比**；无数据返回 None。

    同样只查缓存、不触发检测。None = 未缓存 / 没测到眼睛。
    """
    abspath = os.path.abspath(path)
    mt = _mtime_of(path) if mtime is None else mtime
    entry = _load().get(abspath)
    if not entry or abs(float(entry.get("mtime", 0)) - float(mt)) > 1.0:
        return None
    e = entry.get("eye")
    return float(e) if isinstance(e, (int, float)) else None


def cached_face_box(path: str, mtime: Optional[float] = None) -> Optional[list]:
    """只查缓存里的**最大人脸框** `[x, y, w, h]`（归一化、原点左下）；无数据返回 None。

    用途：把相册封面裁到人脸上（人物列表的封面）。只查缓存、不触发检测。
    """
    abspath = os.path.abspath(path)
    mt = _mtime_of(path) if mtime is None else mtime
    entry = _load().get(abspath)
    if not entry or abs(float(entry.get("mtime", 0)) - float(mt)) > 1.0:
        return None
    b = entry.get("box")
    return [float(v) for v in b] if isinstance(b, list) and len(b) == 4 else None


def get(path: str, mtime: Optional[float] = None) -> int:
    """取人脸数：缓存优先，未命中才检测，并落盘。

    单张也落盘——否则这次检测结果重开应用就没了。批量补齐走 `warm()`，
    它末尾统一写一次（不在循环里逐张写盘）。
    """
    mt = _mtime_of(path) if mtime is None else mtime
    hit = cached(path, mt)
    if hit is not None:
        return hit
    m = _measure(path)
    with _lock:
        _memo[(os.path.abspath(path), mt)] = m["n"]
        _load()[os.path.abspath(path)] = {"mtime": float(mt), **m}
    _save()          # 必须在释放锁之后：_lock 不可重入
    return m["n"]


def cached_many(paths: Iterable[str]) -> Dict[str, int]:
    """批量取**缓存命中**的项（不检测），用于筛选前先拿到已知值。"""
    out: Dict[str, int] = {}
    for p in paths:
        v = cached(p)
        if v is not None:
            out[p] = v
    return out


def warm(paths: List[str], progress_cb: Optional[Callable[[int, int], None]] = None,
         should_stop: Optional[Callable[[], bool]] = None) -> Dict[str, int]:
    """补齐缺失的人脸数并落盘。返回 {path: 人脸数}（含已缓存项）。

    供工作线程调用；`should_stop()` 返回 True 时提前结束（切换目录/关窗）。
    Vision 不可用时直接返回空字典——不留 UNKNOWN 进缓存，等依赖就位后还能重算。
    """
    if not available():
        return {}
    total = len(paths)
    out: Dict[str, int] = {}
    dirty = False
    for i, p in enumerate(paths):
        if should_stop and should_stop():
            break
        mt = _mtime_of(p)
        v = cached(p, mt)
        if v is None:
            m = _measure(p)
            v = m["n"]
            with _lock:
                _memo[(os.path.abspath(p), mt)] = v
                _load()[os.path.abspath(p)] = {"mtime": float(mt), **m}
            dirty = True
        out[p] = v
        if progress_cb:
            progress_cb(i + 1, total)
    if dirty:
        _save()
    return out


def solo(path: str) -> bool:
    """恰好一张人脸（「单人」）。"""
    return get(path) == 1


def group_shot(path: str) -> bool:
    """两张及以上人脸（「合影」）。"""
    return get(path) >= 2


# ---------------- 人脸特征（同一人聚类）----------------
# 单独一份缓存：128 维向量比人脸数大得多，不该塞进 face_counts.json 里把常用缓存撑肥。

_prints_store: Optional[dict] = None


def _prints_path() -> str:
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.path.expanduser("~/.local/share")
    d = os.path.join(base, _APP)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, _PRINT_STORE_NAME)


def _load_prints() -> dict:
    global _prints_store
    if _prints_store is not None:
        return _prints_store
    try:
        with open(_prints_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        _prints_store = data if isinstance(data, dict) else {}
    except Exception:
        _prints_store = {}
    return _prints_store


def _save_prints() -> None:
    with _lock:
        try:
            with open(_prints_path(), "w", encoding="utf-8") as f:
                json.dump(_load_prints(), f, ensure_ascii=False)
        except Exception as exc:
            logger.warning("人脸特征缓存保存失败：%s", exc)


def read_faceprints(path: str) -> list:
    """检测一张照片里每张脸的 128 维特征；判定不了返回 []（不是 None——空就是空）。

    存进缓存时保留 4 位小数：特征本身不需要更高精度，能把 JSON 体积压掉一大半。
    """
    if not available():
        return []
    try:
        import Vision
        import struct
        from Foundation import NSURL
        from Quartz import (
            CGImageSourceCreateImageAtIndex, CGImageSourceCreateWithURL,
        )
        src = CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(path), None)
        if src is None:
            return []
        img = CGImageSourceCreateImageAtIndex(src, 0, None)
        if img is None:
            return []
        req = Vision.VNCreateFaceprintRequest.alloc().init()
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(img, None)
        ok, _err = handler.performRequests_error_([req], None)
        if not ok:
            return []
        out = []
        for r in (req.results() or []):
            fp = r.faceprint()
            if fp is None:
                continue
            n = int(fp.elementCount())
            raw = bytes(fp.descriptorData())
            if n <= 0 or len(raw) < 4 * n:
                continue
            out.append([round(v, 4) for v in struct.unpack(f"<{n}f", raw[:4 * n])])
        return out
    except Exception as exc:
        logger.debug("人脸特征提取失败：%s（%s）", exc, os.path.basename(str(path)))
        return []


def cached_faceprints(path: str, mtime: Optional[float] = None) -> Optional[list]:
    """只查缓存：命中返回特征列表（可能是空列表=确认无人脸）；未命中 None。"""
    abspath = os.path.abspath(path)
    mt = _mtime_of(path) if mtime is None else mtime
    entry = _load_prints().get(abspath)
    if entry and abs(float(entry.get("mtime", 0)) - float(mt)) <= 1.0:
        v = entry.get("v")
        return [list(x) for x in v] if isinstance(v, list) else []
    return None


def warm_faceprints(paths: List[str], progress_cb=None, should_stop=None) -> dict:
    """补齐缺失的人脸特征并落盘。返回 `{path: [特征...]}`（含已缓存项）。"""
    if not available():
        return {}
    total = len(paths)
    out: Dict[str, list] = {}
    dirty = False
    for i, p in enumerate(paths):
        if should_stop and should_stop():
            break
        mt = _mtime_of(p)
        v = cached_faceprints(p, mt)
        if v is None:
            v = read_faceprints(p)
            with _lock:
                _load_prints()[os.path.abspath(p)] = {"mtime": float(mt), "v": v}
            dirty = True
        out[p] = v
        if progress_cb:
            progress_cb(i + 1, total)
    if dirty:
        _save_prints()
    return out


def _distance(a, b) -> float:
    """欧氏距离（Vision 特征未归一化，用欧氏；阈值也是按欧氏标定的）。"""
    if not a or not b or len(a) != len(b):
        return float("inf")
    return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5


def cluster_people(items, threshold: float = PERSON_DISTANCE) -> list:
    """把「照片 → 该照片里的人脸特征」聚成「同一个人」。

    `items`：`[(path, [特征, ...]), ...]`（同一张多人照会出现多条特征）。
    返回 `[{"paths": [...], "cover": path, "count": n}, ...]`，按张数降序。

    贪心在线聚类（与输入顺序有关但**确定**）：每条特征找最近的簇，距离 <= 阈值
    就并入并更新质心，否则另起一簇。一张多人照会出现在多个人的簇里——这正是
    想要的（合影同时属于其中的每个人）。

    末尾再跑一趟**合并**：贪心是单向的，先到的脸会各自立簇、后来者即使离另一簇
    更近也不会回头合并（同一人被拆成好几组）。反复合并质心距离在阈值内的两簇
    直到稳定，消除这个顺序依赖。

    **性能**：内层距离用 numpy 向量化（128 维、簇数可达数百）。实测（同一台机器）：
    纯 Python 逐簇算欧氏距离时 3000 张脸要 **3.99s**（且卡在主线程 → 点「人物」
    会冻界面），向量化后 **0.07s**（57×），10000 张脸 0.42s。判定语义完全不变
    （真实数据上优化前后都是同样的 4 组 32/8/2/1）。
    """
    import numpy as np

    centroids = None      # (k, dim) float64
    counts = []           # 每簇成员数
    paths_of = []         # 每簇照片列表
    dim = None
    for path, vecs in items:
        for v in (vecs or []):
            if not v:
                continue
            arr = np.asarray(v, dtype=np.float64)
            if dim is None:
                dim = arr.shape[0]
            elif arr.shape[0] != dim:
                continue          # 维度不一致（缓存被别的模型写过）→ 跳过，不参与
            if centroids is None:
                centroids = arr.reshape(1, -1)
                counts, paths_of = [1], [[path]]
                continue
            d = np.linalg.norm(centroids - arr, axis=1)
            i = int(np.argmin(d))
            if float(d[i]) <= threshold:
                n = counts[i]
                centroids[i] = (centroids[i] * n + arr) / (n + 1)
                counts[i] = n + 1
                if path not in paths_of[i]:
                    paths_of[i].append(path)
            else:
                centroids = np.vstack([centroids, arr])
                counts.append(1)
                paths_of.append([path])
    if centroids is None:
        return []
    clusters = [{"centroid": centroids[i].tolist(), "n": counts[i],
                 "paths": paths_of[i]} for i in range(len(counts))]
    clusters = _merge_close(clusters, threshold)
    out = [{"paths": c["paths"], "cover": c["paths"][0], "count": len(c["paths"]),
            "centroid": list(c["centroid"])}
           for c in clusters if c["paths"]]
    out.sort(key=lambda c: c["count"], reverse=True)
    return out


def _merge_close(clusters: list, threshold: float) -> list:
    """反复合并「质心距离 <= 阈值」的两簇，直到没有可合并的（修贪心的顺序依赖）。

    每轮用 numpy 一次算出全部两两距离（簇数几百时仍是毫秒级），取最近的一对合并。
    """
    import numpy as np

    out = [dict(c, centroid=list(c["centroid"]), paths=list(c["paths"])) for c in clusters]
    while len(out) > 1:
        C = np.asarray([c["centroid"] for c in out], dtype=np.float64)
        D = np.linalg.norm(C[:, None, :] - C[None, :, :], axis=2)
        np.fill_diagonal(D, np.inf)          # 自己不跟自己比
        flat = int(np.argmin(D))
        i, j = divmod(flat, D.shape[1])
        if float(D[i, j]) > threshold:
            break
        a, b = out[i], out[j]
        n = a["n"] + b["n"]
        a["centroid"] = [(x * a["n"] + y * b["n"]) / n
                         for x, y in zip(a["centroid"], b["centroid"])]
        a["n"] = n
        for p in b["paths"]:
            if p not in a["paths"]:
                a["paths"].append(p)
        out.pop(j)
    return out


# ---------------- 给人物起名（按质心记住，重新聚类也认得回来）----------------
# 单独一份小 JSON：[{name, centroid}]。簇的编号会随照片增减变化，所以名字挂在
# **质心**上：每次渲染人物列表时按「最近的已命名质心」认领，超出阈值就算新的人。

_NAMES_STORE_NAME = "named_people.json"
_names_store: Optional[list] = None


def _names_path() -> str:
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.path.expanduser("~/.local/share")
    d = os.path.join(base, _APP)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, _NAMES_STORE_NAME)


def _load_names() -> list:
    global _names_store
    if _names_store is not None:
        return _names_store
    try:
        with open(_names_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = []
    out = []
    if isinstance(data, list):
        for e in data:
            if not isinstance(e, dict):
                continue
            nm = str(e.get("name") or "").strip()
            c = e.get("centroid")
            if nm and isinstance(c, list) and c:
                out.append({"name": nm, "centroid": [float(x) for x in c]})
    _names_store = out
    return _names_store


def _save_names() -> None:
    with _lock:
        try:
            with open(_names_path(), "w", encoding="utf-8") as f:
                json.dump(_load_names(), f, ensure_ascii=False)
        except Exception as exc:
            logger.warning("人物名字保存失败：%s", exc)


def named_people() -> list:
    """已命名的人物副本：[{name, centroid}]。"""
    with _lock:
        return [{"name": e["name"], "centroid": list(e["centroid"])}
                for e in _load_names()]


def set_person_name(centroid, name: str) -> bool:
    """给某个「人」起名（同名覆盖）。名字为空则删除该名字。"""
    global _names_store
    key = str(name or "").strip()[:60]
    if not centroid:
        return False
    with _lock:
        data = _load_names()
        # 同名 → 覆盖；**同一个人（质心接近）→ 也覆盖**，否则「改名」会留下两个名字
        data = [e for e in data
                if e["name"] != key
                and _distance(e["centroid"], centroid) > PERSON_DISTANCE]
        if key:
            data.append({"name": key, "centroid": [float(x) for x in centroid]})
        _names_store = data
    _save_names()
    return bool(key)


def clear_person_name(name: str) -> bool:
    global _names_store
    key = str(name or "").strip()
    with _lock:
        data = _load_names()
        keep = [e for e in data if e["name"] != key]
        if len(keep) == len(data):
            return False
        _names_store = keep
    _save_names()
    return True


def match_person_name(centroid, threshold: float = PERSON_DISTANCE) -> str:
    """按质心认领名字：最近的已命名人物在阈值内就返回它的名字，否则空串。"""
    if not centroid:
        return ""
    with _lock:
        entries = _load_names()
    best, best_d = "", None
    for e in entries:
        d = _distance(centroid, e["centroid"])
        if best_d is None or d < best_d:
            best, best_d = e["name"], d
    return best if (best_d is not None and best_d <= threshold) else ""


def reset_cache_for_tests() -> None:
    """仅测试用：清空内存缓存、磁盘句柄与可用性探测结果。"""
    global _store, _ready, _prints_store, _names_store
    with _lock:
        _memo.clear()
        _store = None
        _prints_store = None
        _names_store = None
        _ready = None
