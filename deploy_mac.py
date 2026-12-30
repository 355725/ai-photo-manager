"""把构建产物部署到 dist/ 与 /Applications（macOS，幂等）。

使用：
    python build_mac.py --isolated      # 先生成到 dist_new/（隔离输出，不动现有 dist）
    python deploy_mac.py                # 再替换部署（旧产物移入废纸篓）

为什么要"隔离构建 + 幂等部署"
----------------------------
1. **隔离输出**：直接重建会覆盖正在使用的 dist/AI显影.app，一旦构建失败就没有可用
   产物。先建到 dist_new/，验证通过再替换，失败时现有版本毫发无损。
2. **幂等**：某些执行环境（如自动化/沙箱）会把同一条命令跑两次；第二次运行时 dist_new
   已被消费。此时只要 /Applications 已是目标版本就安静跳过，避免"报错但其实已经成功"
   这种误导，也避免重复搬动导致状态损坏。

退出码：0 = 已部署或已是目标版本；1 = 需要重新构建（dist_new 缺失且版本不符）。
"""
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP_NAME = "AI显影.app"
DIST = os.path.join(HERE, "dist", APP_NAME)
DIST_NEW = os.path.join(HERE, "dist_new", APP_NAME)
BUILD = os.path.join(HERE, "build")
BUILD_NEW = os.path.join(HERE, "build_new")
APPS = os.path.join("/Applications", APP_NAME)


def version_of(app: str) -> str:
    """读取 .app 的 CFBundleShortVersionString；读不到返回空串。"""
    plist = os.path.join(app, "Contents", "Info.plist")
    if not os.path.exists(plist):
        return ""
    try:
        out = subprocess.run(
            ["/usr/libexec/PlistBuddy", "-c", "Print :CFBundleShortVersionString", plist],
            capture_output=True, text=True)
    except OSError:
        return ""
    return (out.stdout or "").strip() if out.returncode == 0 else ""


def _trash(path: str, tag: str, ts: str) -> None:
    """移到废纸篓（不直接删，保留可恢复性）。"""
    if not os.path.exists(path):
        print("  (absent)", path)
        return
    trash_dir = os.path.expanduser("~/.Trash")
    os.makedirs(trash_dir, exist_ok=True)
    dst = os.path.join(trash_dir, f"{os.path.basename(path)}.superseded_{tag}_{ts}")
    shutil.move(path, dst)
    print("  TRASH", path)


def main() -> int:
    ts = time.strftime("%Y%m%d-%H%M%S")
    target = version_of(DIST_NEW) or version_of(DIST)
    current = version_of(APPS)
    print(f"目标版本={target or '未知'}  当前 /Applications={current or '无'}")

    if not os.path.isdir(DIST_NEW):
        if target and current == target:
            print("dist_new 不存在、且 /Applications 已是目标版本 → 视为已部署，跳过")
            return 0
        print("！dist_new 不存在且版本不符 → 请先运行：python build_mac.py --isolated")
        return 1

    _trash(DIST, "dist", ts)
    _trash(BUILD, "build", ts)
    shutil.move(DIST_NEW, DIST)
    if os.path.isdir(BUILD_NEW):
        shutil.move(BUILD_NEW, BUILD)
    _trash(os.path.join(HERE, "dist_new"), "distnew", ts)

    _trash(APPS, "apps", ts)
    rc = subprocess.run(["cp", "-R", DIST, APPS]).returncode
    print("  cp -R rc =", rc)
    final = version_of(APPS)
    print("  部署后 /Applications 版本 =", final or "读取失败")
    if rc == 0 and final == target:
        print("✅ 部署完成")
        return 0
    print("⚠️  部署后版本与目标不一致，请检查")
    return 1


if __name__ == "__main__":
    sys.exit(main())
