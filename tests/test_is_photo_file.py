# -*- coding: utf-8 -*-
"""`is_photo_file()`：拖拽/选图的**统一**扩展名判定（2026-10-08）。

背景（真踩的坑）：提示词修图页刚加拖拽时，我用 `IMAGE_EXTS` 过滤，
而 `IMAGE_EXTS` 只含普通位图（.jpg/.png/...），**不含相机 RAW** ——
于是富士 `.raf` 被悄悄挡掉，用户完全没报错只是「拖不进去」。
图库那边早就用 `ALL_IMAGE_EXTS` 支持 RAW 了，所以是**两套白名单分叉**。
这条测试锁住：往后所有「单文件能不能收」的判断都必须走 `is_photo_file()`。
"""
import pytest

from src.utils.file_utils import ALL_IMAGE_EXTS, IMAGE_EXTS, RAW_EXTS, is_photo_file


@pytest.mark.parametrize("name", ["a.RAF", "a.raf", "b.NEF", "c.CR3", "d.ARW",
                                  "e.dng", "f.JPG", "g.png", "h.webp", "i.tif"])
def test_accepts_known_photo_extensions(name):
    assert is_photo_file(name), f"{name} 应该被接受"


@pytest.mark.parametrize("name", ["a.txt", "b.pdf", "c.mov", "d", "e.", ""])
def test_rejects_non_photos(name):
    assert not is_photo_file(name), f"{name} 不该被接受"


def test_never_narrows_the_master_whitelist():
    """回归：别再退回 IMAGE_EXTS（那样会丢掉所有 RAW）。"""
    for ext in RAW_EXTS:
        assert is_photo_file(f"x{ext}"), f"RAW {ext} 必须被接受"
    assert RAW_EXTS <= ALL_IMAGE_EXTS


def test_empty_path_is_safe():
    assert is_photo_file("") is False
    assert is_photo_file(None) is False