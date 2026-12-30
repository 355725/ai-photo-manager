# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（macOS .app）。

构建（在 macOS 上，需先 pip install -r requirements.txt 与 pyinstaller）：
    python build_mac.py

产物：dist/AI显影.app

说明：
- 采用 onedir + BUNDLE 生成标准 .app 包，启动快、体验好。
- rawpy 在 macOS 上自带 libraw 动态库，PyInstaller 自带 rawpy hook 通常能自动收集；
  这里再用 collect_dynamic_libs 做双保险。
- 图标优先 logo.icns，缺失时回退 logo.png（macOS 下 png 也可作为 .app 图标）。
- 不签名（codesign_identity=None）：首次打开需在「访达」右键 → 打开，或在
  「系统设置 → 隐私与安全性」点击「仍要打开」。如需分发，请自行用 Apple Developer
  证书签名并公证（notarytool）。
- 不含 Windows 专有的 version_info.txt / OpenSSL DLL 修复逻辑。
"""
import os
import sys


def _app_dir():
    """兼容 `pyinstaller x.spec` 与 `python -m PyInstaller x.spec` 两种调用。"""
    try:
        return os.path.dirname(os.path.realpath(__file__))
    except NameError:
        for a in sys.argv:
            if a.endswith(".spec"):
                return os.path.dirname(os.path.realpath(a))
        return os.getcwd()


APP_DIR = _app_dir()


def _collect_rawpy_libs():
    """双保险收集 rawpy 动态库（macOS 上通常为 libraw*.dylib）。"""
    try:
        from PyInstaller.utils.hooks import collect_dynamic_libs
        return collect_dynamic_libs("rawpy")
    except Exception:
        return []


def _icon():
    for name in ("logo.icns", "logo.png", "logo.ico"):
        p = os.path.join(APP_DIR, "src", "assets", name)
        if os.path.exists(p):
            return p
    return None


_icon_path = _icon()

a = Analysis(
    [os.path.join(APP_DIR, "src", "main.py")],
    pathex=[APP_DIR],
    binaries=_collect_rawpy_libs(),
    datas=[
        (os.path.join(APP_DIR, "src", "app", "styles", "theme.qss"), "src/app/styles"),
        (os.path.join(APP_DIR, "src", "core", "report", "templates"), "src/core/report/templates"),
        (os.path.join(APP_DIR, "src", "assets"), "src/assets"),
    ],
    hiddenimports=[
        "PySide6.QtCore", "PySide6.QtWidgets", "PySide6.QtGui",
        "openai", "anthropic", "cv2", "PIL", "jinja2", "cryptography",
        "rawpy",
        # 社媒导出（9:16 / 1:1 裁切 + 文案生成）：对话框是运行期惰性导入的，
        # 这里显式声明，防止静态分析遗漏导致打包后点「导出到社媒」ImportError。
        "src.app.widgets.social_export_dialog",
        "src.app.widgets.photo_properties_dialog",
        "src.app.widgets.file_dialogs",
        "src.app.widgets.map_picker",
        "src.core.shoot_time",
        "src.core.export.social_crop",
        "src.core.export.social_export",
        "src.core.export.favorites",
        "src.core.ai.text_gen",
        # 作品元数据 + 地图选点（本功能）：work_meta/geocode 在运行时惰性导入，
        # map_picker 在属性对话框里惰性导入，均显式声明以防打包后 ImportError。
        "src.core.work_meta",
        "src.core.geocode",
        # 照片库（iCloud 照片）数据源：在按钮回调与 worker 里惰性导入，
        # 显式声明防止打包后点「📷 照片库」ImportError。
        # 人脸数识别（src/core/faces.py 里惰性导入 Vision）：不声明会在打包后
        # ImportError，界面上表现为「这台机器上暂时无法识别人脸」。
        "Vision", "Quartz", "Foundation", "objc",
        # macOS 标题栏一体化（main_window._apply_macos_fullsize_content）用
        # ctypes.util.find_library 定位 libobjc：ctypes 的子模块不会被动收集，
        # 不声明会在打包后报 "module 'ctypes' has no attribute 'util'" 并静默回退。
        "ctypes.util",
        # 注意：不要把 imagehash 加回来。pHash 已改为纯 numpy 实现
        # （src/core/preprocessing/deduplication.py），源码中已无任何 imagehash
        # 引用；一旦作为 hiddenimport 引入，会连带打包 scipy（约 30MB）。
        # 同理 cv2 必须保留：模糊检测的 numpy 回退与 cv2.Laplacian 数值差异很大
        # （轻微模糊场景差约 39 倍，会翻转阈值判定），去掉会改变淘汰行为。
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # 开发/测试与手机版后端的依赖：桌面应用用不到，显式排除以防被间接拉进包内
        # （依赖清单已拆分：运行时 requirements.txt / 开发 requirements-dev.txt /
        #  手机端 mobile/requirements.txt）。
        # 刻意不排除 setuptools / pkg_resources —— cryptography 等包的运行时 hook
        # 会用到它们，排除可能导致启动失败。
        "pytest", "_pytest", "py", "pluggy", "iniconfig",
        "flask", "werkzeug", "itsdangerous",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AI显影",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_icon_path,
)

app = BUNDLE(
    exe,
    a.binaries,
    a.datas,
    name="AI显影.app",
    icon=_icon_path,
    bundle_identifier="com.aistudio.ai-photo-manager",
    info_plist={
        "CFBundleName": "AI显影",
        "CFBundleDisplayName": "AI显影",
        "CFBundleShortVersionString": "1.40.72",
        "CFBundleVersion": "101",
        "LSMinimumSystemVersion": "11.0",
        "NSHighResolutionCapable": True,
        "NSPhotoLibraryUsageDescription": "需要访问照片以进行 AI 摄影分析。",
        "NSDesktopFolderUsageDescription": "需要访问桌面以读取/导出照片。",
        "NSDocumentsFolderUsageDescription": "需要访问文稿以读取/导出照片。",
    },
)
