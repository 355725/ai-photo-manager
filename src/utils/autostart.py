"""开机自动启动（launchd LaunchAgent）：登录后用 open 拉起主程序。

不走 SMAppService（PyObjC ServiceManagement 依赖重）；LaunchAgent 是
自制分发应用的成熟做法。开关即时生效：写 plist + launchctl load。
"""
import subprocess
import sys
from pathlib import Path

PLIST_NAME = "com.aistudio.ai-photo-manager.open.plist"


def _plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / PLIST_NAME


def _app_bundle() -> Path:
    """主程序 .app 位置：打包环境取自身 bundle；开发环境取 dist 产物。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent.parent
    return Path.cwd() / "dist" / "AI显影.app"


def is_enabled() -> bool:
    return _plist_path().exists()


def set_enabled(on: bool) -> None:
    p = _plist_path()
    if on:
        app = _app_bundle()
        if not app.exists():
            raise FileNotFoundError(f"找不到主程序：{app}")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n<dict>\n'
            f"  <key>Label</key><string>com.aistudio.ai-photo-manager.open</string>\n"
            "  <key>ProgramArguments</key>\n  <array>\n"
            "    <string>/usr/bin/open</string>\n"
            "    <string>-a</string>\n"
            f"    <string>{app}</string>\n"
            "  </array>\n"
            "  <key>RunAtStart</key><true/>\n"
            "</dict>\n</plist>\n",
            encoding="utf-8")
        subprocess.run(["/bin/launchctl", "load", str(p)],
                       check=False, capture_output=True)
    else:
        if p.exists():
            subprocess.run(["/bin/launchctl", "unload", str(p)],
                           check=False, capture_output=True)
            p.unlink(missing_ok=True)
