"""社媒裁切：本地主体感知建议框（纯 numpy，不联网）+ 可选「AI 精修」调用视觉模型。

比例约定（w:h）：
- 9:16 竖图：ASPECT_9x16 = 9/16
- 1:1  方图：ASPECT_1x1  = 1.0

本地建议框不依赖 cv2 的机器学习模块（CascadeClassifier/saliency 在
opencv-python-headless 里未必可用），只用 numpy 计算梯度/局部对比 + 中心先验，
再取加权质心作为主体焦点；人像类别额外把焦点上移（脸通常在上三分之一）。
"""
import json
import re
from typing import Dict, Optional, Tuple

import numpy as np

ASPECT_9x16 = 9.0 / 16.0
ASPECT_1x1 = 1.0

RATIO_KEYS = ("9:16", "1:1")


def ratio_aspect(ratio: str) -> float:
    """比例字符串 → w/h。未知比例按 1:1 处理。"""
    if ratio in ("9:16", "9x16"):
        return ASPECT_9x16
    return ASPECT_1x1


def _to_rgb_array(img) -> np.ndarray:
    """接受 PIL.Image 或 numpy 数组，统一成 HxWx3 uint8 RGB。"""
    if isinstance(img, np.ndarray):
        arr = img
        if arr.ndim == 2:
            arr = np.stack([arr] * 3, axis=-1)
        return arr[:, :, :3].astype(np.uint8)
    return np.asarray(img.convert("RGB"), dtype=np.uint8)


def _box_blur(img: np.ndarray, k: int) -> np.ndarray:
    """均值模糊（积分图实现，无 scipy 依赖）。img 为 2D float32 数组。"""
    k = int(k)
    if k <= 1:
        return img.astype(np.float32)
    h, w = img.shape
    k = max(1, min(k, h, w))  # 核不能大于图像尺寸
    if k <= 1:
        return img.astype(np.float32)
    p = k // 2
    pad = np.pad(img.astype(np.float32), ((p, k - 1 - p), (p, k - 1 - p)), mode="edge")
    cs = np.zeros((pad.shape[0] + 1, pad.shape[1] + 1), dtype=np.float64)
    cs[1:, 1:] = np.cumsum(np.cumsum(pad, axis=0), axis=1)
    # 每个输出像素 (i,j) 对应窗口 pad[i:i+k, j:j+k]
    s = (cs[k:k + h, k:k + w] - cs[0:h, k:k + w]
         - cs[k:k + h, 0:w] + cs[0:h, 0:w])
    return (s / (k * k)).astype(np.float32)


# 主体焦点轻微向画面中心回归的权重，避免噪声把主体误判到边缘
_CENTER_PULL = 0.15


def suggest_focus(rgb, category: str = "") -> Tuple[float, float]:
    """返回主体焦点归一化坐标 (fx, fy) ∈ [0,1]。

    以"显著性加权质心"定位主体：梯度幅度（纹理/边缘）+ 局部对比（与模糊版之差）
    作为显著性代理，先做轻度平滑抑制孤立噪声；人像类别额外把权重往画面上三分之一压。
    只有当显著性几乎为零（纯色/极平画面）时才回退到画面中心。
    """
    arr = _to_rgb_array(rgb)
    h, w = arr.shape[:2]
    gray = arr.mean(axis=2).astype(np.float32)

    gy, gx = np.gradient(gray)
    edge = np.sqrt(gx * gx + gy * gy)
    contrast = np.abs(gray - _box_blur(gray, 15))
    sal = _box_blur(edge + 1.5 * contrast, 5)  # 平滑，抑制孤立噪点

    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    # 人像：脸通常在画面上三分之一，压低下半部权重
    if category == "人像":
        sal = sal * np.exp(-(((yy - h * 0.33) / (h * 0.30)) ** 2))

    total = float(sal.sum())
    # 显著性整体过弱（纯色/极平）：没有可信主体，回退中心（人像略上移）
    if total <= 1e-6 * sal.size:
        return 0.5, (0.40 if category == "人像" else 0.5)

    fx = float((sal * xx).sum() / total) / w
    fy = float((sal * yy).sum() / total) / h
    # 轻度向中心回归（保留主体偏移，但抑制边缘误判）
    fx = (1.0 - _CENTER_PULL) * fx + _CENTER_PULL * 0.5
    fy = (1.0 - _CENTER_PULL) * fy + _CENTER_PULL * 0.5
    return min(1.0, max(0.0, fx)), min(1.0, max(0.0, fy))


def crop_box_for_focus(width: int, height: int, aspect: float,
                       fx: float, fy: float) -> Tuple[int, int, int, int]:
    """在 (width×height) 内，求过焦点 (fx,fy)（归一化）的、比例 aspect 的最大内接框。

    返回像素坐标 (x, y, w, h)。
    """
    cx, cy = fx * width, fy * height
    # 以焦点为中心，比例 w/h = aspect；受四条边限制的最大高度
    h_max = min(2 * cy, 2 * (height - cy), 2 * cx / aspect, 2 * (width - cx) / aspect)
    h_max = max(1.0, float(h_max))
    bw = aspect * h_max
    x = cx - bw / 2.0
    y = cy - h_max / 2.0
    bw_i = int(min(round(bw), width))
    bh_i = int(min(round(h_max), height))
    x_i = int(round(x))
    y_i = int(round(y))
    x_i = max(0, min(x_i, width - bw_i))
    y_i = max(0, min(y_i, height - bh_i))
    return x_i, y_i, max(1, bw_i), max(1, bh_i)


def suggest_crop(rgb, aspect: float, category: str = "",
                 fx: Optional[float] = None, fy: Optional[float] = None
                 ) -> Tuple[int, int, int, int]:
    """主体感知建议裁切框（像素）。fx/fy 传 None 时自动计算焦点。"""
    arr = _to_rgb_array(rgb)
    h, w = arr.shape[:2]
    if fx is None or fy is None:
        fx, fy = suggest_focus(arr, category)
    return crop_box_for_focus(w, h, aspect, fx, fy)


# --------------------------------------------------------------------------- #
# 可选：调用视觉模型精修裁切框
# --------------------------------------------------------------------------- #
_BOX_PROMPT = """这是一张照片。请为它选择一个最适合裁切成{label}比例（{ratio}）的主体取景框，
要求把画面主体（人物/景物核心）尽量完整、居中地框进去，避免裁到主体。

只输出一个 JSON 对象，不要任何额外文字：
{{"x": 0.0, "y": 0.0, "w": 0.0, "h": 0.0}}
其中 x/y 为取景框左上角、w/h 为宽高，均为相对整图的归一化比例（0~1），
且 w/h 应约等于目标比例 {ratio}（宽高比 = {ar:.4f}）。"""


def _extract_json(raw: str) -> Dict:
    if not raw:
        return {}
    text = raw.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if m:
        text = m.group(1)
    if "{" in text and "}" in text:
        text = text[text.find("{"): text.rfind("}") + 1]
    try:
        data = json.loads(text)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _norm_box_to_px(box: Dict, width: int, height: int, aspect: float
                    ) -> Optional[Tuple[int, int, int, int]]:
    try:
        x = float(box.get("x"))
        y = float(box.get("y"))
        w = float(box.get("w"))
        h = float(box.get("h"))
    except (TypeError, ValueError):
        return None
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and 0.0 < w <= 1.0 and 0.0 < h <= 1.0):
        return None
    # 归一化 → 像素
    px, py = x * width, y * height
    pw, ph = w * width, h * height
    # 强制成目标比例，并夹在画面内
    ph = min(ph, height)
    pw = aspect * ph
    if pw > width:
        pw = width
        ph = pw / aspect
    px = max(0.0, min(px, width - pw))
    py = max(0.0, min(py, height - ph))
    return int(round(px)), int(round(py)), max(1, int(round(pw))), max(1, int(round(ph)))


def refine_with_vision(image_path: str, ratio: str, model, category: str = ""
                       ) -> Optional[Tuple[int, int, int, int]]:
    """调用视觉模型给出该比例的裁切框（像素）。失败返回 None（调用方保留本地建议）。"""
    aspect = ratio_aspect(ratio)
    label = "竖版" if ratio == "9:16" else "正方形"
    prompt = _BOX_PROMPT.format(label=label, ratio=ratio, ar=aspect)
    raw = model.respond_text(image_path, prompt, max_tokens=300)
    box = _extract_json(raw)
    if not box:
        return None
    # 需要原图尺寸来把归一化坐标转像素
    try:
        from PIL import Image
        with Image.open(image_path) as im:
            width, height = im.size
            # load_image 会按 EXIF 方向摆正，这里的宽高也要用摆正后的
            if (im.getexif().get(0x0112) or 1) in (5, 6, 7, 8):
                width, height = height, width
    except Exception:
        return None
    return _norm_box_to_px(box, width, height, aspect)
