# -*- coding: utf-8 -*-
"""玻璃心光标回归：禁止 setOverrideCursor(Qt.WaitCursor)。

2026-12-19 用户点「导出收藏」闪退两次。崩溃栈：
QGuiApplication::setOverrideCursor → QImage::toCGImage → CGImageCreate →
CFGetTypeID → PAC_EXCEPTION。这台机（macOS 27 beta + ad-hoc 签名）上 Qt 创建
WaitCursor 的位图会触发系统 pointer-authentication 陷阱，任何走这条路径的操作
都会闪退（导出收藏、旋转、社媒导出曾各有一处）。

用状态栏文字 + processEvents 代替；本测试静态守住源码里不再出现该调用。
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1] / "src"


def test_no_set_override_cursor_anywhere():
    bad = []
    for f in ROOT.rglob("*.py"):
        if "__pycache__" in f.parts:
            continue
        text = f.read_text(encoding="utf-8")
        # 注释里提到这个名字没关系，只看真实调用
        for i, line in enumerate(text.splitlines(), 1):
            code = line.split("#", 1)[0]
            if "setOverrideCursor" in code or "restoreOverrideCursor" in code:
                bad.append(f"{f.relative_to(ROOT)}:{i}: {line.strip()}")
    assert bad == [], "禁止再用 setOverrideCursor（本机闪退）：\n" + "\n".join(bad)
