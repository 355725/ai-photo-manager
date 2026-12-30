"""★ 收藏照片导出：把收藏项真正复制/另存到目标文件夹，原文件一律不动。

两种模式：
- original：逐张 copy2，像素、EXIF、文件名原样保留；
- phone：按 EXIF 方向摆正后把长边缩到 4000px，JPEG q95 + 4:4:4 无色度抽样，
  单张超过 10MB 自动降一档画质（95→88→80，下限 80）兜底。

无 Qt 依赖，便于单测；文件名冲突自动加 _1/_2 后缀，绝不覆盖已有文件。
"""
import os
import shutil
from io import BytesIO
from typing import List, Tuple

from PIL import Image, ImageOps

PHONE_LONG_EDGE = 4000
PHONE_QUALITY = 95          # q95 + 4:4:4 无色度抽样：重编码损失肉眼不可见
PHONE_MAX_BYTES = 10 * 1024 * 1024
PHONE_QUALITY_FLOOR = 80


def _unique_path(dst: str) -> str:
    if not os.path.exists(dst):
        return dst
    stem, ext = os.path.splitext(dst)
    k = 1
    while os.path.exists(f"{stem}_{k}{ext}"):
        k += 1
    return f"{stem}_{k}{ext}"


def export_favorites(paths: List[str], out_dir: str, mode: str = "original",
                     long_edge: int = PHONE_LONG_EDGE,
                     quality: int = PHONE_QUALITY) -> Tuple[List[Tuple[str, str]],
                                                            List[Tuple[str, str]]]:
    """导出到 out_dir。返回 (成功的 (源路径, 目标路径) 对, 失败的 [(文件名, 原因)])。

    手机尺寸模式下输出统一改为 .jpg（JPEG 字节写进 .png/.webp 后缀会打不开）；
    目标已有同名文件时加 _1/_2 后缀，绝不覆盖——调用方按返回的源路径打标，
    不能按文件名猜（否则重名场景会漏标/错标）。
    """
    os.makedirs(out_dir, exist_ok=True)
    done: List[Tuple[str, str]] = []
    failed: List[Tuple[str, str]] = []
    for p in paths:
        name = os.path.basename(p) if p else ""
        if not p or not os.path.isfile(p):
            failed.append((name or "(空路径)", "文件不存在"))
            continue
        out_name = name
        if mode == "phone" and os.path.splitext(out_name)[1].lower() not in (".jpg", ".jpeg"):
            out_name = os.path.splitext(out_name)[0] + ".jpg"
        dst = _unique_path(os.path.join(out_dir, out_name))
        try:
            if mode == "phone":
                with Image.open(p) as src:
                    im = ImageOps.exif_transpose(src)
                    if im.mode not in ("RGB", "L"):
                        im = im.convert("RGB")
                    w, h = im.size
                    le = max(w, h)
                    if le > long_edge:
                        scale = long_edge / float(le)
                        im = im.resize((max(1, int(round(w * scale))),
                                        max(1, int(round(h * scale)))), Image.LANCZOS)
                    exif = im.info.get("exif")   # exif_transpose 已清 Orientation
                    # 单张 10MB 上限：先按最高档编，超了再逐档降画质兜底
                    qualities = [q for q in (quality, 88, 80, 72) if q <= quality]
                    payload = None
                    for q in qualities:
                        kw = {"format": "JPEG", "quality": q, "subsampling": 0}
                        if exif:
                            kw["exif"] = exif
                        payload = BytesIO()
                        im.save(payload, **kw)
                        if len(payload.getvalue()) <= PHONE_MAX_BYTES or q <= PHONE_QUALITY_FLOOR:
                            break
                    with open(dst, "wb") as f:
                        f.write(payload.getvalue())
            else:
                shutil.copy2(p, dst)
            done.append((p, dst))
        except Exception as exc:
            failed.append((name, str(exc)))
    return done, failed
