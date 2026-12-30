"""社媒导出 单元测试：主体感知裁切 + 双比例落盘 + 文案落盘（无需 AI/网络）。"""
import os

import numpy as np
import pytest
from PIL import Image

from src.core.export.social_crop import (
    ASPECT_1x1, ASPECT_9x16, crop_box_for_focus, ratio_aspect, suggest_crop, suggest_focus,
    _box_blur,
)
from src.core.export.social_export import (
    COPY_SUBDIR, COPY_SUMMARY, EXPORT_SUBDIR, export_batch, format_copy, save_copies,
)
from src.utils.file_utils import unique_stems
from src.utils.text_utils import clean_tags


# --------------------------------------------------------------------------- #
# 比例 / 焦点 / 裁切框
# --------------------------------------------------------------------------- #
def test_ratio_aspect():
    assert ratio_aspect("9:16") == pytest.approx(ASPECT_9x16)
    assert ratio_aspect("1:1") == pytest.approx(ASPECT_1x1)
    assert ratio_aspect("未知") == pytest.approx(ASPECT_1x1)  # 未知按 1:1


def _bright_block(h=1500, w=2000, y0=900, y1=1200, x0=200, x1=600):
    a = np.full((h, w, 3), 30, np.uint8)
    a[y0:y1, x0:x1] = 240
    return a


def test_focus_follows_subject_not_center():
    """核心回归：显著性加权质心必须跟着主体走，不能被中心先验拉回画面正中。"""
    a = _bright_block()
    fx, fy = suggest_focus(a, "")
    assert fx < 0.35, fx          # 主体在左（0.2）
    assert fy > 0.60, fy          # 主体在下（0.7）
    # 焦点落在亮块范围内
    assert 200 <= fx * 2000 <= 600 and 900 <= fy * 1500 <= 1200


def test_focus_portrait_biases_upward():
    a = _bright_block(y0=700, y1=1000)
    _, fy_norm = suggest_focus(a, "")
    _, fy_port = suggest_focus(a, "人像")
    assert fy_port <= fy_norm + 1e-9


def test_focus_flat_image_falls_back_to_center():
    flat = np.full((800, 900, 3), 128, np.uint8)
    assert suggest_focus(flat, "") == (0.5, 0.5)
    fx, fy = suggest_focus(flat, "人像")
    assert fx == 0.5 and fy == pytest.approx(0.40)


def test_focus_tiny_image_does_not_crash():
    tiny = np.random.randint(0, 255, (3, 4, 3), np.uint8)
    fx, fy = suggest_focus(tiny, "")
    assert 0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0


@pytest.mark.parametrize("ratio", ["9:16", "1:1"])
@pytest.mark.parametrize("size", [(2000, 1500), (1000, 3000), (3000, 1000), (1500, 1500)])
def test_crop_box_aspect_and_bounds(ratio, size):
    w, h = size
    aspect = ratio_aspect(ratio)
    x, y, bw, bh = crop_box_for_focus(w, h, aspect, 0.5, 0.5)
    assert x >= 0 and y >= 0 and x + bw <= w and y + bh <= h
    assert bw >= 1 and bh >= 1
    assert abs(bw / bh - aspect) < 0.02, (bw / bh, aspect)


@pytest.mark.parametrize("fx,fy", [(0.05, 0.05), (0.95, 0.05), (0.05, 0.95),
                                   (0.95, 0.95), (0.5, 0.5), (0.2, 0.7)])
def test_crop_box_contains_focus_and_stays_inside(fx, fy):
    """契约：裁切框以焦点为中心，因而焦点必定落在框内，且框不越出画面。"""
    W, H = 2000, 1000
    x, y, bw, bh = crop_box_for_focus(W, H, ASPECT_9x16, fx, fy)
    assert x >= 0 and y >= 0 and x + bw <= W and y + bh <= H
    assert abs(bw / bh - ASPECT_9x16) < 0.02
    assert x - 2 <= fx * W <= x + bw + 2, (fx, x, bw)
    assert y - 2 <= fy * H <= y + bh + 2, (fy, y, bh)


def test_suggest_crop_accepts_pil_image():
    pil = Image.fromarray(_bright_block())
    x, y, bw, bh = suggest_crop(pil, ASPECT_9x16, "")
    assert x >= 0 and y >= 0 and x + bw <= 2000 and y + bh <= 1500


def test_box_blur_matches_naive_mean():
    """积分图实现必须与朴素窗口均值一致（这是裁切显著性的基础）。"""
    rng = np.random.default_rng(0)
    img = rng.random((37, 53)).astype(np.float32)
    k = 7
    got = _box_blur(img, k)
    pad = np.pad(img, ((k // 2, k - 1 - k // 2), (k // 2, k - 1 - k // 2)), mode="edge")
    ref = np.empty_like(img)
    for i in range(img.shape[0]):
        for j in range(img.shape[1]):
            ref[i, j] = pad[i:i + k, j:j + k].mean()
    assert np.allclose(got, ref, atol=1e-4)


@pytest.mark.parametrize("shape", [(1, 5), (5, 1), (1, 1)])
def test_box_blur_degenerate_dimensions(shape):
    """某边只有 1 像素时核被夹到 1，必须原样返回（不是死代码，别删）。"""
    a = np.arange(shape[0] * shape[1], dtype=np.float32).reshape(shape)
    assert np.array_equal(_box_blur(a, 7), a)


# --------------------------------------------------------------------------- #
# 文案渲染 / 落盘
# --------------------------------------------------------------------------- #
def test_format_copy():
    assert format_copy(None) == ""
    assert format_copy({}) == ""
    assert format_copy({"title": "T"}) == "T"
    out = format_copy({"title": "标题", "body": "正文", "hashtags": ["#旅行", "风景", "", "  "]})
    assert out == "标题\n\n正文\n\n#旅行 #风景"
    assert format_copy({"title": "", "body": "", "hashtags": []}) == ""


def test_save_copies_writes_per_file_and_summary(tmp_path):
    n, d = save_copies(str(tmp_path), [
        ("a.jpg", {"title": "A标题", "body": "A正文", "hashtags": ["x"]}),
        ("b.jpg", {"title": "", "body": "", "hashtags": []}),          # 空 → 跳过
        ("c.JPG", {"title": "C标题", "body": "C正文", "hashtags": []}),
    ])
    assert n == 2
    assert os.path.basename(d) == COPY_SUBDIR
    assert sorted(os.listdir(d)) == ["a.txt", "c.txt"]
    assert open(os.path.join(d, "a.txt"), encoding="utf-8").read() == "A标题\n\nA正文\n\n#x\n"
    summary = open(os.path.join(tmp_path, EXPORT_SUBDIR, COPY_SUMMARY), encoding="utf-8").read()
    assert "a.jpg" in summary and "c.JPG" in summary and "b.jpg" not in summary


def test_save_copies_empty_entries_writes_nothing(tmp_path):
    n, _ = save_copies(str(tmp_path), [("a.jpg", {})])
    assert n == 0
    assert not os.path.exists(os.path.join(tmp_path, EXPORT_SUBDIR, COPY_SUMMARY))


# --------------------------------------------------------------------------- #
# 批量导出
# --------------------------------------------------------------------------- #
def _img(path, size=(1600, 1200), color=(90, 90, 90)):
    Image.new("RGB", size, color).save(path)
    return path


def test_export_batch_sizes_and_dirs(tmp_path):
    p = _img(str(tmp_path / "big.jpg"), size=(3000, 3000))
    items = [{"path": p, "name": "big.jpg",
              "boxes": {"9:16": (0, 0, 1687, 3000), "1:1": (0, 0, 3000, 3000)}}]
    res = export_batch(items, str(tmp_path))
    assert res["exported"] == 1 and res["failed"] == 0
    for ratio in ("9:16", "1:1"):
        f = os.path.join(tmp_path, EXPORT_SUBDIR, ratio, "big.jpg")
        assert os.path.exists(f), f
        with Image.open(f) as im:
            assert max(im.size) == 1440, im.size   # 长边=1440
            assert abs(im.size[0] / im.size[1] - ratio_aspect(ratio)) < 0.02


def test_export_batch_downscales_only_above_long_edge(tmp_path):
    p = _img(str(tmp_path / "small.jpg"), size=(800, 800))
    items = [{"path": p, "name": "small.jpg", "boxes": {"1:1": (0, 0, 800, 800)}}]
    export_batch(items, str(tmp_path))
    with Image.open(os.path.join(tmp_path, EXPORT_SUBDIR, "1:1", "small.jpg")) as im:
        assert im.size == (800, 800)   # 小于长边阈值 → 不放大


def test_export_batch_writes_copies_only_for_successful_items(tmp_path):
    d1 = tmp_path / "A"
    d2 = tmp_path / "B"
    d1.mkdir()
    d2.mkdir()
    ok = _img(str(d1 / "same.jpg"))            # 成功
    bad = str(d2 / "same.jpg")                 # 同名但不存在 → 失败
    items = [
        {"path": ok, "name": "same.jpg", "boxes": {"1:1": (0, 0, 800, 800)}},
        {"path": bad, "name": "same.jpg", "boxes": {"1:1": (0, 0, 800, 800)}},
    ]
    copies = {0: {"title": "好", "body": "正", "hashtags": []},
              1: {"title": "坏", "body": "不该落盘", "hashtags": []}}
    res = export_batch(items, str(tmp_path), copies=copies)
    assert res["exported"] == 1 and res["failed"] == 1
    # 只有下标 0 成功 → 只落 1 篇；且不能因为同名把下标 1 的文案也算进来
    assert res["copy_count"] == 1, res["copy_count"]
    assert len(os.listdir(os.path.join(tmp_path, EXPORT_SUBDIR, COPY_SUBDIR))) == 1
    assert res["errors"]


def test_export_batch_duplicate_names_do_not_overwrite(tmp_path):
    """回归：多目录导入必然出现同名文件，绝不能后一张覆盖前一张。"""
    d1 = tmp_path / "trip1"
    d2 = tmp_path / "trip2"
    d1.mkdir()
    d2.mkdir()
    p1 = _img(str(d1 / "IMG_0001.jpg"), color=(200, 30, 30))
    p2 = _img(str(d2 / "IMG_0001.jpg"), color=(30, 30, 200))
    items = [{"path": p1, "name": "IMG_0001.jpg",
              "boxes": {"9:16": (0, 0, 540, 960), "1:1": (0, 0, 800, 800)}},
             {"path": p2, "name": "IMG_0001.jpg",
              "boxes": {"9:16": (0, 0, 540, 960), "1:1": (0, 0, 800, 800)}}]
    copies = {0: {"title": "第一张", "body": "A"},
              1: {"title": "第二张", "body": "B"}}
    res = export_batch(items, str(tmp_path), copies=copies)
    assert res["exported"] == 2, res
    assert res["names"] == ["IMG_0001", "IMG_0001_2"], res["names"]
    for ratio in ("9:16", "1:1"):
        files = sorted(os.listdir(os.path.join(tmp_path, EXPORT_SUBDIR, ratio)))
        assert files == ["IMG_0001.jpg", "IMG_0001_2.jpg"], (ratio, files)
    # 两篇文案都在，内容各自独立（不被覆盖）
    cdir = os.path.join(tmp_path, EXPORT_SUBDIR, COPY_SUBDIR)
    assert sorted(os.listdir(cdir)) == ["IMG_0001.txt", "IMG_0001_2.txt"]
    assert "第一张" in open(os.path.join(cdir, "IMG_0001.txt"), encoding="utf-8").read()
    assert "第二张" in open(os.path.join(cdir, "IMG_0001_2.txt"), encoding="utf-8").read()


def test_export_batch_without_copies(tmp_path):
    p = _img(str(tmp_path / "a.jpg"))
    items = [{"path": p, "name": "a.jpg", "boxes": {"1:1": (0, 0, 800, 800)}}]
    res = export_batch(items, str(tmp_path), copies=None)
    assert res["copy_count"] == 0
    assert not os.path.exists(os.path.join(tmp_path, EXPORT_SUBDIR, COPY_SUMMARY))


# --------------------------------------------------------------------------- #
# 标签清洗 / 唯一主干名（bug 回归）
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("raw,expected", [
    (None, []),
    ([], []),
    ("旅行", ["旅行"]),                          # 字符串整体一个标签，不能按字符拆
    ("# 旅行", ["旅行"]),
    (["旅", "行"], ["旅", "行"]),
    (["  # 旅行 "], ["旅行"]),                    # 前缀 # 与空白
    (["#"], []),                                 # 纯 # 是空标签
    (["", "   "], []),
    (["a", "a", " a "], ["a"]),                  # 去重
    ([1, None, 2], ["1", "2"]),
    ([b"bytes"], ["bytes"]),
])
def test_clean_tags(raw, expected):
    assert clean_tags(raw) == expected


def test_format_copy_cleans_dirty_tags():
    assert format_copy({"title": "T", "hashtags": ["  # a "]}) == "T\n\n#a"
    assert format_copy({"title": "T", "hashtags": ["#"]}) == "T"
    assert format_copy({"title": "T", "hashtags": "abc"}) == "T\n\n#abc"   # 不拆字符
    assert format_copy({"title": "T", "hashtags": [1, None]}) == "T\n\n#1"


def test_unique_stems():
    assert unique_stems(["a.jpg", "b.jpg"]) == ["a", "b"]
    assert unique_stems(["IMG.jpg", "IMG.jpg", "IMG.jpg"]) == ["IMG", "IMG_2", "IMG_3"]
    # 已存在 IMG_2 时不能撞名
    assert unique_stems(["IMG.jpg", "IMG.jpg", "IMG_2.jpg"]) == ["IMG", "IMG_2", "IMG_2_2"]
    assert unique_stems([""]) == ["untitled"]


def test_save_copies_duplicate_names_not_overwritten(tmp_path):
    """回归：同名文案必须共存，不能静默覆盖（曾经报 2 篇却只落 1 个文件）。"""
    n, d = save_copies(str(tmp_path), [
        ("IMG_1.jpg", {"title": "来自A", "body": "A"}),
        ("IMG_1.jpg", {"title": "来自B", "body": "B"}),
    ])
    files = sorted(os.listdir(d))
    assert n == 2 and files == ["IMG_1.txt", "IMG_1_2.txt"], (n, files)
    texts = [open(os.path.join(d, f), encoding="utf-8").read() for f in files]
    assert any("来自A" in t for t in texts) and any("来自B" in t for t in texts)
