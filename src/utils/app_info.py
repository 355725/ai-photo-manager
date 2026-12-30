"""应用版本号读取。

唯一真源是 build_mac.spec 的 CFBundleShortVersionString：
1. 打包环境（frozen）→ 读自身 Info.plist（打包时已写入）；
2. 开发/测试环境 → 读仓库 build_mac.spec；
3. 都失败 → 常量兜底。
"""
import os
import re
import sys
from pathlib import Path

_FALLBACK = "1.40.47"


def app_version() -> str:
    try:
        if getattr(sys, "frozen", False):
            plist = Path(sys.executable).parent.parent / "Info.plist"
            if plist.exists():
                import plistlib
                with open(plist, "rb") as f:
                    return plistlib.load(f).get("CFBundleShortVersionString") or _FALLBACK
        # 非 frozen：开发/测试进程，CWD 一般是仓库根
        spec = Path.cwd() / "build_mac.spec"
        if spec.exists():
            m = re.search(r'"CFBundleShortVersionString":\s*"([\d.]+)"',
                          spec.read_text(encoding="utf-8"))
            if m:
                return m.group(1)
    except Exception:
        pass
    return _FALLBACK


def app_name() -> str:
    return "AI显影"
