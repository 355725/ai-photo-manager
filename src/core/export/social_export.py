"""批量社媒导出：按 AI 评分精选 → 9:16 + 1:1 双比例裁切 → JPG (quality 90, 长边 1440)，
并顺带把已生成的社媒文案落盘。

输出目录结构（落在分析结果的精评目录下）：
    <output_dir>/社媒导出/9:16/<主干名>.jpg
    <output_dir>/社媒导出/1:1/<主干名>.jpg
    <output_dir>/社媒导出/文案/<主干名>.txt      # 每张一篇（仅已生成文案的）
    <output_dir>/社媒导出/文案汇总.txt            # 全部文案合并，便于整体复制

同名冲突：多目录导入时 `IMG_0001.JPG` 必然重名，故落盘前统一用 `unique_stems`
把重名主干改成 `IMG_0001_2`，**绝不静默覆盖**（否则导出计数会骗人、文案会丢）。

纯本地、无网络；裁切框与文案由调用方（对话框）给出，本模块只负责裁切/缩放/落盘。
支持 RAW（走 image_io.load_image 统一解码）。
"""
import os
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image

from src.core.export.social_crop import RATIO_KEYS
from src.core.image_io import load_image
from src.utils.file_utils import unique_stems
from src.utils.text_utils import clean_tags

EXPORT_SUBDIR = "社媒导出"
COPY_SUBDIR = "文案"
COPY_SUMMARY = "文案汇总.txt"
DEFAULT_LONG_EDGE = 1440
DEFAULT_QUALITY = 90


def _clamp_box(box, width: int, height: int):
    """把 (x,y,w,h) 夹到画面内，返回合法框或 None。"""
    if not box:
        return None
    x, y, w, h = (int(round(v)) for v in box)
    x = max(0, min(x, width - 1))
    y = max(0, min(y, height - 1))
    w = max(1, min(w, width - x))
    h = max(1, min(h, height - y))
    return x, y, w, h


def _resize_long_edge(img: Image.Image, long_edge: int) -> Image.Image:
    w, h = img.size
    le = max(w, h)
    if long_edge and le > long_edge:
        scale = long_edge / float(le)
        img = img.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                         Image.LANCZOS)
    return img


def export_one(pil_img: Image.Image, stem: str, boxes: Dict[str, tuple], output_dir: str,
               long_edge: int = DEFAULT_LONG_EDGE, quality: int = DEFAULT_QUALITY
               ) -> Dict[str, Optional[str]]:
    """导出单张图的两个比例。stem 为**不含扩展名**的输出主干名（调用方须保证本批内唯一）。

    返回 {ratio: 落盘路径 | None}。
    """
    stem = stem or "untitled"
    width, height = pil_img.size
    out: Dict[str, Optional[str]] = {}
    for ratio in RATIO_KEYS:
        box = _clamp_box(boxes.get(ratio), width, height)
        if box is None:
            out[ratio] = None
            continue
        x, y, w, h = box
        crop = pil_img.crop((x, y, x + w, y + h))
        crop = _resize_long_edge(crop.convert("RGB"), long_edge)
        d = os.path.join(output_dir, EXPORT_SUBDIR, ratio)
        os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, stem + ".jpg")
        crop.save(dst, format="JPEG", quality=quality)
        out[ratio] = dst
    return out


def format_copy(copy: Optional[dict]) -> str:
    """把文案 dict 渲染成纯文本：标题 / 正文 / #话题（去空行）。空则返回空串。"""
    if not copy:
        return ""
    title = (copy.get("title") or "").strip()
    body = (copy.get("body") or "").strip()
    tag_line = " ".join("#" + t for t in clean_tags(copy.get("hashtags")))
    return "\n\n".join(p for p in (title, body, tag_line) if p)


def save_copies(output_dir: str, entries: Sequence[Tuple[str, dict]]) -> Tuple[int, str]:
    """把文案落盘。

    entries: [(name, copy_dict), ...]（name 为照片文件名，用于派生 .txt 主干名）
    产出：社媒导出/文案/<主干名>.txt（每张一篇）+ 社媒导出/文案汇总.txt（合并）
    返回 (写入篇数, 文案目录)。

    同名（不同目录里的 IMG_0001.JPG）会自动改成 IMG_0001_2.txt，绝不互相覆盖。
    """
    d = os.path.join(output_dir, EXPORT_SUBDIR, COPY_SUBDIR)
    # 先滤掉空文案，再对剩下的分配唯一主干名（空文案不该占用名字）
    pairs = [(name, copy) for name, copy in entries if format_copy(copy)]
    stems = unique_stems([name for name, _ in pairs])
    saved: List[Tuple[str, str]] = []
    for (name, copy), stem in zip(pairs, stems):
        text = format_copy(copy)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, stem + ".txt"), "w", encoding="utf-8") as f:
            f.write(text + "\n")
        saved.append((os.path.basename(name or "") or stem, text))
    if saved:
        os.makedirs(d, exist_ok=True)
        summary = os.path.join(output_dir, EXPORT_SUBDIR, COPY_SUMMARY)
        with open(summary, "w", encoding="utf-8") as f:
            for name, text in saved:
                f.write(f"===== {name} =====\n{text}\n\n")
    return len(saved), d


def export_batch(items: List[dict], output_dir: str,
                 long_edge: int = DEFAULT_LONG_EDGE, quality: int = DEFAULT_QUALITY,
                 progress_cb=None, should_stop=None,
                 copies: Optional[Sequence[Tuple[str, dict]]] = None) -> Dict:
    """批量导出。

    items: [{ "path": str, "name": str, "boxes": {ratio: (x,y,w,h)} }, ...]
    copies: 可选 {item_index: copy_dict}——**按下标**关联，避免同名照片张冠李戴；
            只保存「成功导出」的那些照片的文案。
    progress_cb: 可选回调 (done:int, total:int, msg:str)
    should_stop: 可选回调 () -> bool，返回 True 时提前结束
    返回 { exported, failed, errors, dirs, total, copy_count, copy_dir, names }
    """
    total = len(items)
    # 先统一分配唯一主干名，避免同批同名互相覆盖
    stems = unique_stems([it.get("name") or os.path.basename(it.get("path") or "")
                          for it in items])
    exported = 0
    failed = 0
    errors: List[str] = []
    ok_indices = []
    for i, it in enumerate(items):
        if should_stop and should_stop():
            break
        path = it.get("path") or ""
        label = it.get("name") or os.path.basename(path)
        boxes = it.get("boxes") or {}
        try:
            pil = load_image(path)
            res = export_one(pil, stems[i], boxes, output_dir,
                             long_edge=long_edge, quality=quality)
            if any(res.get(r) for r in RATIO_KEYS):
                exported += 1
                ok_indices.append(i)
            else:
                failed += 1
                errors.append(f"{label}: 无有效裁切框")
        except Exception as e:  # 单张失败不影响整批
            failed += 1
            errors.append(f"{label}: {e}")
        if progress_cb:
            progress_cb(i + 1, total, label)

    copy_count = 0
    copy_dir = os.path.join(output_dir, EXPORT_SUBDIR, COPY_SUBDIR)
    if copies:
        try:
            # 只保存成功导出的下标；用已分配的唯一主干名落盘
            wanted = [(stems[i], copies[i]) for i in ok_indices if copies.get(i)]
            copy_count, copy_dir = save_copies(output_dir, wanted)
        except Exception as e:  # 文案写盘失败不应让图片导出算失败
            errors.append(f"文案保存失败: {e}")

    dirs = {r: os.path.join(output_dir, EXPORT_SUBDIR, r) for r in RATIO_KEYS}
    return {"exported": exported, "failed": failed, "errors": errors, "dirs": dirs,
            "total": total, "copy_count": copy_count, "copy_dir": copy_dir,
            "names": stems}
