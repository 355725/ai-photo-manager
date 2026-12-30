"""图像读取、缩略图、EXIF 提取，统一支持普通位图与相机 RAW（NEF 等）。

普通位图走 Pillow；RAW（.nef/.cr2/.arw/.dng ...）走 rawpy（基于 LibRaw）解码。
所有异常被吞掉并以安全值返回，保证批量处理不中断。
rawpy 缺失时自动回退：RAW 文件将无法解码（返回 None/空），但普通位图流程不受影响。
"""
import os
import re
import time
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np
from PIL import Image, ExifTags, ImageOps

try:
    import rawpy
except Exception:  # 某些环境未装 rawpy，降级处理
    rawpy = None

from src.utils.file_utils import RAW_EXTS, sniff_raw

# 我们关心的 EXIF 标签 → 内部字段名（普通位图，Pillow 路径）
# 注意 ISO：Pillow 的 ExifTags.TAGS 把它叫 "ISOSpeedRatings"（EXIF 2.3 起又称
# "PhotographicSensitivity"），历史上从没有叫 "ISO" 的标签名——只写 "ISO" 会导致
# **所有 JPEG 的 ISO 永远读不出来**（静默缺失）。这里把三种写法都收上。
_EXIF_MAP = {
    "Make": "camera_make",
    "Model": "camera_model",
    "LensModel": "lens",
    "FocalLength": "focal_length",
    "FNumber": "aperture",
    "ExposureTime": "shutter",
    "ISO": "iso",
    "ISOSpeedRatings": "iso",
    "PhotographicSensitivity": "iso",
    "DateTimeOriginal": "datetime_taken",
}
_RATIONAL_TAGS = {"FocalLength", "FNumber", "ExposureTime"}
# 整数型标签：必须转成 int 再存（否则走 str() 会变成 "400"，与 RAW 路径的 int 口径不一致）
_INT_TAGS = {"ISO", "ISOSpeedRatings", "PhotographicSensitivity"}

# RAW（exifread）标签映射： (exifread 标签名, 内部字段名, 数值类型)
# kind ∈ {"str", "int", "ratio"}
_EXIFREAD_MAP = [
    ("Image Make", "camera_make", "str"),
    ("Image Model", "camera_model", "str"),
    ("EXIF LensModel", "lens", "str"),
    ("EXIF FocalLength", "focal_length", "ratio"),
    ("EXIF FNumber", "aperture", "ratio"),
    ("EXIF ExposureTime", "shutter", "ratio"),
    ("EXIF ISOSpeedRatings", "iso", "int"),
    ("EXIF DateTimeOriginal", "datetime_taken", "str"),
]


@dataclass
class ImageMeta:
    path: str
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    exif: Dict[str, Any] = field(default_factory=dict)


def is_raw(path: str) -> bool:
    """判断是否为相机 RAW 文件（需 rawpy 解码）。"""
    return Path(path).suffix.lower() in RAW_EXTS


def _to_float(val: Any) -> Optional[float]:
    # 有理数可能以 (分子, 分母) 元组形式出现（某些 Pillow 版本/写入路径），
    # 直接 float(元组) 会抛 TypeError 而被吞成 None —— 表现为光圈/快门/焦距丢失。
    if isinstance(val, (tuple, list)) and len(val) == 2:
        try:
            num, den = float(val[0]), float(val[1])
            if den:
                return num / den
            return num
        except (TypeError, ValueError, ZeroDivisionError):
            return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# RAW 解码辅助
# --------------------------------------------------------------------------- #
def _raw_open(path: str):
    """返回一个已打开的 rawpy RawPy 对象（上下文管理器）；无 rawpy 时返回 None。"""
    if rawpy is None:
        return None
    try:
        return rawpy.imread(path)
    except Exception:
        return None


def _rgb_from_raw(raw) -> Optional[np.ndarray]:
    """把 RawPy 对象转成 RGB numpy 数组；失败返回 None。"""
    try:
        # half_size 减半分辨率即可满足缩略图/AI 分析，省内存
        params = rawpy.Params(
            half_size=True,
            use_camera_wb=True,
            output_color=rawpy.ColorSpace.sRGB,
            no_auto_bright=False,
        )
        return raw.postprocess(params=params)
    except Exception:
        try:
            return raw.postprocess(params=rawpy.Params(use_camera_wb=True))
        except Exception:
            return None


def _decode_raw_to_pil(path: str) -> Optional[Image.Image]:
    """用 rawpy 把 RAW 解码为 RGB PIL 图像；失败返回 None（不抛异常）。

    供 load_image / make_thumbnail / load_gray_small 在以下两种情况复用：
    1. 扩展名命中 RAW 白名单（主路径）；
    2. 扩展名不在白名单但文件头魔数像 RAW（兜底路径，见 sniff_raw）。
    """
    if rawpy is None:
        return None
    raw = _raw_open(path)
    if raw is None:
        return None
    try:
        arr = _rgb_from_raw(raw)
        if arr is not None:
            return Image.fromarray(arr)
        return None
    except Exception:
        return None
    finally:
        try:
            raw.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# EXIF 提取
# --------------------------------------------------------------------------- #
def extract_exif(path: str) -> Dict[str, Any]:
    """返回包含尺寸与拍摄参数的 dict；失败返回安全空值。"""
    if is_raw(path):
        return _extract_exif_raw(path)
    return _extract_exif_pillow(path)


def _to_int(val: Any) -> Optional[int]:
    """整数型 EXIF 值（如 ISO）→ int；非法返回 None。兼容 (分子,分母) 形式。"""
    if isinstance(val, (tuple, list)) and len(val) == 2:
        f = _to_float(val)
        return int(round(f)) if f is not None else None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def _exif_scalar(tag: str, val: Any) -> Any:
    """按标签类型归一化 EXIF 值：有理数→float，整数→int，其余→str。"""
    if tag in _RATIONAL_TAGS:
        return _to_float(val)
    if tag in _INT_TAGS:
        return _to_int(val)
    return str(val)


def _extract_exif_pillow(path: str) -> Dict[str, Any]:
    meta: Dict[str, Any] = {}
    try:
        with Image.open(path) as im:
            raw = im.getexif()
            w, h = im.width, im.height
            # EXIF 方向 5~8 = 显示时需转 90°/270°：宽高按「摆正后」的上报，
            # 与界面里实际看到的方向一致（竖拍照片不再显示成 7728 × 5152）
            if (raw.get(0x0112) or 1) in (5, 6, 7, 8):
                w, h = h, w
            meta["width"] = w
            meta["height"] = h
            meta["size_bytes"] = os.path.getsize(path)
            for tid, val in raw.items():
                tag = ExifTags.TAGS.get(tid, str(tid))
                if tag in _EXIF_MAP:
                    meta[_EXIF_MAP[tag]] = _exif_scalar(tag, val)
            # Exif 子 IFD（0x8769）：含 DateTimeOriginal / LensModel 等
            try:
                ifd = raw.get_ifd(0x8769)
                for tid, val in ifd.items():
                    tag = ExifTags.TAGS.get(tid, str(tid))
                    if tag in _EXIF_MAP:
                        meta[_EXIF_MAP[tag]] = _exif_scalar(tag, val)
            except Exception:
                pass
    except Exception:
        return meta

    cam = " ".join(str(meta.get(k, "")) for k in ("camera_make", "camera_model")).strip()
    if cam:
        meta["camera"] = cam
    return meta


def _exifread_num(tag, kind: str) -> Any:
    """从 exifread 标签对象中提取数值/字符串。"""
    if tag is None:
        return None
    try:
        vals = getattr(tag, "values", None)
        if kind == "str":
            printable = getattr(tag, "printable", None)
            s = str(printable if printable is not None else tag).strip()
            return s or None
        if vals:
            r = vals[0]
            if hasattr(r, "den"):
                return float(r.num) / float(r.den) if r.den else float(r.num)
            return float(r) if kind == "ratio" else int(r)
        return float(str(tag))
    except Exception:
        return None


def _extract_exif_raw(path: str) -> Dict[str, Any]:
    meta: Dict[str, Any] = {"width": 0, "height": 0, "size_bytes": 0}
    try:
        meta["size_bytes"] = os.path.getsize(path)
    except Exception:
        pass

    w = h = None
    try:
        import exifread
        with open(path, "rb") as fh:
            # strict=False：不少 RAW 的 EXIF 存在轻微不规范字段（GPS/厂商扩展等），
            # 宽容解析可避免整段标签解析失败而丢失尺寸/拍摄参数。
            tags = exifread.process_file(fh, details=False, strict=False)
        for src, dst, kind in _EXIFREAD_MAP:
            v = _exifread_num(tags.get(src), kind)
            if v is not None:
                meta[dst] = v
    except Exception:
        pass

    # 尺寸：优先 rawpy 头信息 raw.sizes（传感器真实尺寸，只读文件头、零解码开销）。
    # 不能用 exifread 的 ImageWidth/ImageLength——对 NEF 等文件那是**内嵌预览图**
    # 的尺寸（可能只有 160×120），会把正常 RAW 误判为「分辨率过低」。
    raw = _raw_open(path)
    if raw is not None:
        try:
            sz = getattr(raw, "sizes", None)
            if sz is not None:
                if hasattr(sz, "width") and hasattr(sz, "height"):
                    w, h = int(sz.width), int(sz.height)
                elif len(sz) >= 2:  # 兼容 tuple 形式 (height, width)
                    h, w = int(sz[0]), int(sz[1])
        except Exception:
            pass
        try:
            raw.close()
        except Exception:
            pass

    # rawpy 不可用时才退到 exifread 的 IFD0 尺寸（ exotic 格式兜底）
    if not w or not h:
        try:
            import exifread
            with open(path, "rb") as fh:
                tags = exifread.process_file(fh, details=False, strict=False)
            w = _exifread_num(tags.get("Image ImageWidth"), "int")
            h = _exifread_num(tags.get("Image ImageLength"), "int")
        except Exception:
            pass

    if w:
        meta["width"] = w
    if h:
        meta["height"] = h

    cam = " ".join(str(meta.get(k, "")) for k in ("camera_make", "camera_model")).strip()
    if cam:
        meta["camera"] = cam
    return meta


# --------------------------------------------------------------------------- #
# 像素加载
# --------------------------------------------------------------------------- #
def load_image(path: str) -> Image.Image:
    """加载为 RGB PIL 图像（普通位图或解码后的 RAW）。

    兜底策略：扩展名在 RAW 白名单 → 直接走 rawpy；否则先走 Pillow，Pillow
    打不开且文件头魔数像 RAW（sniff_raw）时，再尝试 rawpy 解码，做到
    「扩展名被改 / 不在白名单的 RAW 也能读」。
    """
    if is_raw(path):
        im = _decode_raw_to_pil(path)
        if im is not None:
            return im
        raise ValueError(f"无法解码 RAW 文件：{path}（可能缺少 rawpy 或文件损坏）")
    try:
        with Image.open(path) as im:
            # 按 EXIF 方向摆正（相机竖拍的 Orientation 6/8）：不摆正的话
            # 竖拍照片在大图/缩略图里是横躺的
            return ImageOps.exif_transpose(im).convert("RGB")
    except Exception:
        # 内容兜底：扩展名不是 RAW 但文件头像 RAW（被改名等），尝试 rawpy
        if sniff_raw(path):
            im = _decode_raw_to_pil(path)
            if im is not None:
                return im
        raise


def _pil_to_gray(im: Image.Image, longest: int) -> np.ndarray:
    """把 PIL 图像转成灰度小图数组（最长边 <= longest）。"""
    im = im.convert("L")
    w, h = im.size
    scale = min(1.0, longest / max(w, h))
    if scale < 1.0:
        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))))
    return np.array(im, dtype=np.uint8)


def _thumb_usable(im: Image.Image) -> bool:
    """内嵌预览图是否可用：太小（<256px，Laplacian 方差系统性偏低）或
    异常偏黑（均值 <5，个别相机的内嵌 JPEG 近似全黑，会误导曝光/模糊判断）
    都视为不可用，应降级为解码。"""
    if max(im.size) < 256:
        return False
    try:
        tiny = np.array(im.convert("L").resize((64, 64)), dtype=np.uint8)
        return float(tiny.mean()) >= 5.0
    except Exception:
        return False


def load_gray_small(path: str, longest: int = 512) -> np.ndarray:
    """统一加载灰度小图（最长边 <= longest），供模糊/曝光检测使用。

    RAW 优先用内嵌 JPEG 缩略图（极快）；内嵌图缺失、太小或异常偏黑时
    降级到 half_size 解码。
    """
    if is_raw(path) and rawpy is not None:
        raw = _raw_open(path)
        im = None
        if raw is not None:
            try:
                thumb = raw.extract_thumb()
                if thumb is not None and getattr(thumb, "format", None) == rawpy.ThumbFormat.JPEG:
                    with Image.open(BytesIO(thumb.data)) as t:
                        if _thumb_usable(t):
                            im = t.convert("RGB")
                if im is None:
                    arr = _rgb_from_raw(raw)
                    if arr is not None:
                        im = Image.fromarray(arr)
            except Exception:
                im = None
            finally:
                try:
                    raw.close()
                except Exception:
                    pass
        if im is not None:
            return _pil_to_gray(im, longest)
        # 内嵌图缺失且解码失败：按普通位图路径再试（通常抛错）
        return _gray_pillow(path, longest)
    # 普通位图：Pillow 优先，失败时按内容兜底尝试 rawpy
    try:
        return _gray_pillow(path, longest)
    except Exception:
        if sniff_raw(path) and rawpy is not None:
            im = _decode_raw_to_pil(path)
            if im is not None:
                return _pil_to_gray(im, longest)
        raise


def _gray_pillow(path: str, longest: int = 512) -> np.ndarray:
    with Image.open(path) as im:
        im = im.convert("L")
        w, h = im.size
        scale = min(1.0, longest / max(w, h))
        if scale < 1.0:
            im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))))
        return np.array(im, dtype=np.uint8)


def make_thumbnail(path: str, size: int = 512) -> Optional[bytes]:
    """返回 JPEG 缩略图字节（用于报告内嵌/界面展示）；失败返回 None。

    RAW 优先使用内嵌 JPEG 缩略图（零解码开销），否则解码后缩放。
    """
    if is_raw(path) and rawpy is not None:
        return _thumb_raw(path, size)
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)     # 竖拍按 EXIF 方向摆正
            im.thumbnail((size, size))
            buf = BytesIO()
            im.convert("RGB").save(buf, format="JPEG", quality=85)
            return buf.getvalue()
    except Exception:
        # 内容兜底：扩展名不是 RAW 但文件头像 RAW，尝试 rawpy 生成缩略图
        if sniff_raw(path) and rawpy is not None:
            return _thumb_raw(path, size)
        return None


def _thumb_raw(path: str, size: int = 512) -> Optional[bytes]:
    raw = _raw_open(path)
    if raw is None:
        return None
    try:
        thumb = raw.extract_thumb()
        if thumb is not None and getattr(thumb, "format", None) == rawpy.ThumbFormat.JPEG:
            with Image.open(BytesIO(thumb.data)) as im:
                # 内嵌图太小或异常偏黑（个别相机内嵌 JPEG 近全黑）时降级解码
                if _thumb_usable(im):
                    im.thumbnail((size, size))
                    buf = BytesIO()
                    im.convert("RGB").save(buf, format="JPEG", quality=85)
                    return buf.getvalue()
        # 无内嵌缩略图 / 太小：解码后缩放
        arr = _rgb_from_raw(raw)
        if arr is None:
            return None
        im = Image.fromarray(arr)
        im.thumbnail((size, size))
        buf = BytesIO()
        im.convert("RGB").save(buf, format="JPEG", quality=85)
        return buf.getvalue()
    except Exception:
        return None
    finally:
        try:
            raw.close()
        except Exception:
            pass


def encode_jpeg(path: str, longest: int = 1280) -> bytes:
    """把任意受支持图片（含 RAW）编码为用于发送给视觉模型的 JPEG 字节。

    视觉模型无法读取 RAW 原文件，必须在此统一解码为 JPEG。
    """
    im = load_image(path)
    im = im.convert("RGB")
    w, h = im.size
    scale = min(1.0, longest / max(w, h))
    if scale < 1.0:
        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    buf = BytesIO()
    im.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# 中文展示
# --------------------------------------------------------------------------- #
_HUMAN_KEYS = [
    ("camera", "相机"),
    ("lens", "镜头"),
    ("iso", "ISO"),
    ("aperture", "光圈"),
    ("shutter", "快门"),
    ("focal_length", "焦距"),
    ("datetime_taken", "拍摄时间"),
]


def humanize_exif(meta: Dict[str, Any]) -> Dict[str, str]:
    """把数值型 EXIF 整理成中文展示串。"""
    out: Dict[str, str] = {}
    if not meta:
        return out
    if meta.get("camera"):
        out["相机"] = meta["camera"]
    if meta.get("lens"):
        out["镜头"] = meta["lens"]
    if meta.get("iso"):
        out["ISO"] = str(meta["iso"])
    if meta.get("aperture"):
        out["光圈"] = f"f/{float(meta['aperture']):.1f}"
    if meta.get("shutter"):
        s = float(meta["shutter"])
        out["快门"] = f"1/{round(1 / s)}s" if s < 1 else f"{s:.1f}s"
    if meta.get("focal_length"):
        out["焦距"] = f"{float(meta['focal_length']):.0f}mm"
    if meta.get("datetime_taken"):
        out["拍摄时间"] = str(meta["datetime_taken"])
    return out


# --------------------------------------------------------------------------- #
# 照片属性（拍摄时间 / 器材参数 / 尺寸 / 文件大小 …）
# --------------------------------------------------------------------------- #
_BYTE_UNITS = ("B", "KB", "MB", "GB", "TB", "PB")


def format_bytes(n: Any) -> str:
    """字节数 → 人类可读（1024 进制，保留 1 位小数）。非法值返回 '—'。"""
    try:
        v = float(n)
    except (TypeError, ValueError):
        return "—"
    if v < 0 or v != v:  # 负数 / NaN
        return "—"
    i = 0
    while v >= 1024 and i < len(_BYTE_UNITS) - 1:
        v /= 1024.0
        i += 1
    return f"{int(v)} {_BYTE_UNITS[i]}" if i == 0 else f"{v:.1f} {_BYTE_UNITS[i]}"


# EXIF 里 DateTimeOriginal 常见的冒号日期格式：2026:09:15 10:30:00
_EXIF_TIME_RE = re.compile(r"^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})")


def normalize_exif_time(raw: Any) -> str:
    """把 EXIF 的「2026:09:15 10:30:00」规整成「2026-09-15 10:30:00」；其他原样返回。"""
    s = str(raw or "").strip()
    m = _EXIF_TIME_RE.match(s)
    if m:
        return f"{m[1]}-{m[2]}-{m[3]} {m[4]}:{m[5]}:{m[6]}"
    return s


def photo_properties(path: str, meta: Optional[Dict[str, Any]] = None) -> list:
    """汇总一张照片的属性，返回 [(中文标签, 展示值)] 有序列表（缺项自动跳过）。

    meta：可选的 `extract_exif` 结果（批量流程里已解析过就直接传，避免重复读盘）。
    顺序固定为：文件 → 尺寸/大小 → 时间 → 器材 → 路径，便于多处 UI 复用。
    任何一项取不到都不抛异常（RAW 缺 EXIF、文件已被删等情况都能安全显示）。
    """
    path = path or ""
    rows: list = [("文件名", os.path.basename(path) or path)]

    ext = Path(path).suffix.lower().lstrip(".")
    rows.append(("格式", ext.upper() if ext else "—"))

    if meta is None:
        try:
            meta = extract_exif(path)
        except Exception:
            meta = {}
    meta = meta or {}

    w = meta.get("width") or 0
    h = meta.get("height") or 0
    if w and h:
        mp = (float(w) * float(h)) / 1_000_000.0
        rows.append(("尺寸", f"{w} × {h}（{mp:.1f} MP）"))

    size = meta.get("size_bytes") or 0
    if not size:
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
    rows.append(("文件大小", format_bytes(size) if size else "—"))

    hm = humanize_exif(meta)
    if hm.get("拍摄时间"):
        rows.append(("拍摄时间", normalize_exif_time(hm["拍摄时间"])))
    try:
        rows.append(("修改时间", time.strftime("%Y-%m-%d %H:%M",
                                             time.localtime(os.path.getmtime(path)))))
    except OSError:
        pass

    for k in ("相机", "镜头", "ISO", "光圈", "快门", "焦距"):
        if hm.get(k):
            rows.append((k, hm[k]))

    rows.append(("路径", path))
    return rows


def properties_as_text(path: str, meta: Optional[Dict[str, Any]] = None) -> str:
    """把 photo_properties 渲染成纯文本（用于剪贴板/日志）。"""
    return "\n".join(f"{k}：{v}" for k, v in photo_properties(path, meta))
