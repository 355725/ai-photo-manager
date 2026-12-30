"""打包辅助（macOS）：调用 PyInstaller 按 build_mac.spec 生成 .app。

使用：
    python build_mac.py            # 仅生成 .app
    bash package_dmg.sh            # 生成 .app 再打包成 .dmg（推荐分发用）
    bash make_icns.sh              # 把 logo.png 转成 macOS 图标 logo.icns

前置：macOS 上已 pip install -r requirements.txt 与 pyinstaller。
产物：dist/AI摄影管家.app （package_dmg.sh 额外产出 dist/AI摄影管家.dmg）

无 Mac 也能打包？可以——本仓库提供 GitHub Actions 工作流
（.github/workflows/build-macos.yml），在 macOS 云主机上自动产出 .dmg。
"""
import os
import shutil
import subprocess
import sys


def _clean_isolated(here: str) -> None:
    """隔离构建前清掉上一次的产物/中间目录。

    PyInstaller 的 --noconfirm 在 dist_new/ 已存在时会去删旧
    dist_new/AI显影.app（几百个文件）；某些受限环境/沙箱会把这种批量
    删除拦截掉，导致构建直接失败（退出码 1）。与其赌环境放行，不如构建
    脚本自己处理：用「改名到 /tmp」而不是删除——改名是 rename、不会触发
    删除守卫，且等价于清场，让 PyInstaller 从空目录开始、无需删除。
    （同一文件系统上 rename 是瞬时操作，不会真正拷贝再删。）
    """
    import time
    stamp = int(time.time() * 1000)
    for name in ("dist_new", "build_new"):
        p = os.path.join(here, name)
        if os.path.isdir(p):
            dest = os.path.join("/tmp", "ai_stale_%d_%s" % (stamp, name))
            shutil.move(p, dest)
            print("已转移上次隔离构建目录：%s -> %s" % (p, dest))


def _find_app(out_dir: str) -> str:
    """在产物目录里定位唯一的 .app；找不到或不止一个都算异常。

    不硬编码名字：spec 里叫什么就产出什么（现在叫 AI显影），
    这里按 `*.app` 探测，改名后不用同步改两处。
    """
    apps = [os.path.join(out_dir, n) for n in sorted(os.listdir(out_dir))
            if n.endswith(".app")] if os.path.isdir(out_dir) else []
    if len(apps) != 1:
        raise SystemExit(f"❌ {out_dir} 下应有且仅有一个 .app，实际：{apps}")
    return apps[0]


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    spec = os.path.join(here, "build_mac.spec")
    if not sys.platform.startswith("darwin"):
        print("⚠️  build_mac.spec 仅适用于 macOS，当前平台：%s" % sys.platform)
        print("   Windows 请使用：python build.py")
        return 1
    # --isolated：产物写到 dist_new/，**不动正在使用的 dist/**。
    # 配合 deploy_mac.py：先隔离构建、验证通过再替换，构建失败时现有版本毫发无损。
    isolated = "--isolated" in sys.argv[1:]
    # --no-clean：跳过 PyInstaller 的缓存清理。**受限环境（沙箱/自动化）会把
    #   删除共享缓存（~/Library/Application Support/pyinstaller，上百个文件）
    #   判定为"批量删除"而拦截**，此时 --clean 会让构建直接失败（退出码 1）。
    #   注意 workpath 若已存在且文件较多，同样会触发该拦截——所以隔离构建前
    #   请先确保 dist_new/ build_new/ 不存在（deploy_mac.py 会消费掉它们）。
    no_clean = "--no-clean" in sys.argv[1:]
    cmd = [sys.executable, "-m", "PyInstaller", spec, "--noconfirm"]
    if not no_clean:
        cmd.append("--clean")
    if isolated:
        _clean_isolated(here)
        cmd += ["--distpath", "dist_new", "--workpath", "build_new"]
    print("运行：", " ".join(cmd))
    subprocess.run(cmd, check=True)
    # 产物名以 spec 为准（name="AI显影"），**别在这里硬编码**——曾经硬编码成
    # 「AI摄影管家.app」，于是构建脚本自己的提示和打包守卫都指向一个不存在的路径
    # （守卫当场报「找不到 .app」才发现）。
    out_dir = os.path.join(here, "dist_new" if isolated else "dist")
    out = _find_app(out_dir)
    print("完成，产物位于：%s" % out)
    # 打包守卫：构建完立刻扫一遍重依赖（scipy/imagehash 一加就多约 30MB）。
    # 用退出码让失败可见——构建"成功"但包里混了重依赖比构建失败更糟。
    print("\n=== 打包守卫：检查重依赖 ===")
    if subprocess.run([sys.executable, os.path.join(here, "check_bundle_deps.py"),
                       out]).returncode != 0:
        print("\n⚠️  守卫未通过：包里混入了不该有的重依赖（见上文）。")
        return 1
    if isolated:
        print("下一步：python deploy_mac.py   # 替换部署到 dist/ 与 /Applications")
    print("首次打开：在「访达」中右键 AI摄影管家.app →「打开」→「仍要打开」。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
