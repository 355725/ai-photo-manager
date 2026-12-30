# -*- coding: utf-8 -*-
"""打包守卫：守住「别把重依赖带回安装包」这条铁律。

来源（2026-10-14 研究 github.com/xishouyunxing/pianke-desktop）：
那个项目的 `smoke:release-rust` / `check:no-python-bundle` 会用脚本断言
「发布包里没有 Python runtime / Flask worker / 旧 Python package」——
**用测试守住架构决策**，而不是只在 README 里求人别改。

我们的对应铁律写在 `build_mac.spec` 的注释里（零自动化）：
- **不要把 imagehash 加回来**：pHash 已改为纯 numpy 实现，imagehash 会连带
  把 scipy（约 30MB）打进安装包；
- cv2 必须保留（模糊检测的 numpy 回退与 cv2.Laplacian 数值差异约 39 倍，
  去掉会翻转「疑似模糊」的淘汰判定）。

本脚本扫描**已构建的 .app**，命中重依赖即非零退出。 deliberately 不做全量
重建（那要 50 秒），所以它守的是"当前这个包"。

用法：
    python check_bundle_deps.py [app路径]
默认检查 /Applications/AI显影.app。
"""
import os
import sys

# 命中任意一个即失败：(展示名, 在 bundle 里可能出现的文件名/路径片段)
FORBIDDEN = (
    ("scipy", "scipy"),
    ("imagehash", "imagehash"),
    ("pandas", "pandas"),
    ("matplotlib", "matplotlib"),
    ("scikit-learn", "sklearn"),
    ("PyWavelets", "pywt"),
    ("torch", "torch"),
    ("transformers", "transformers"),
)

# 允许的例外：路径里出现这些片段说明是"无关文件恰好同名"，不算命中
WHITELIST_HINTS = ("__pycache__", ".dist-info/RECORD", "METADATA")


def scan_bundle(app_path: str) -> list:
    """返回 [(展示名, 命中文件路径)]；空列表表示干净。"""
    hits = []
    for root, dirs, files in os.walk(app_path):
        for name in files:
            full = os.path.join(root, name)
            rel = os.path.relpath(full, app_path)
            if any(h in rel for h in WHITELIST_HINTS):
                continue
            low = rel.lower()
            for label, token in FORBIDDEN:
                if token.lower() in low:
                    hits.append((label, rel))
    return hits


def bundle_size_mb(app_path: str) -> float:
    """安装包体积（MB），口径与 `du -sk` 一致。

    两个坑：
    - **必须跳过符号链接**：.app 里有几百个版本库软链接（libsnappy.1.2.0.dylib 等），
      跟着走会把同一份文件计几十遍（实测 572MB vs 真实 254MB）；
    - 用 `st_blocks × 512`（实际占块）而不是 `st_size`（名义大小），
      APFS 下稀疏/压缩文件两者能差一倍。
    """
    total = 0
    for root, _, files in os.walk(app_path):
        for name in files:
            p = os.path.join(root, name)
            try:
                st = os.lstat(p)          # 不跟随链接
            except OSError:
                continue
            if not os.path.isfile(p) or os.path.islink(p):
                continue
            total += st.st_blocks * 512
    return total / 1024 / 1024


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    app = argv[0] if argv else "/Applications/AI显影.app"
    if not os.path.isdir(app):
        print(f"❌ 找不到 .app：{app}")
        print("   先构建：./venv/bin/python build_mac.py --isolated --no-clean")
        return 2

    hits = scan_bundle(app)
    print(f"检查目标：{app}")
    print(f"安装包体积：{bundle_size_mb(app):.1f} MB（du 口径，已排除符号链接）")
    if hits:
        print(f"\n❌ 打包混入了 {len(hits)} 个不该出现的重依赖：")
        for label, rel in hits[:20]:
            print(f"   · {label:<12} {rel}")
        print("\n→ pHash 是纯 numpy 实现，imagehash/scipy 一加就多约 30MB；")
        print("  见 build_mac.spec 里 hiddenimports 的注释。")
        return 1

    print(f"✅ 未检出重依赖（{' / '.join(l for l, _ in FORBIDDEN)}）")
    print("✅ cv2 / numpy / pillow 等必需依赖不在拦截名单，未被误伤")
    return 0


if __name__ == "__main__":
    sys.exit(main())
