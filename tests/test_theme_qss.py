# -*- coding: utf-8 -*-
"""主题样式表完整性（2026-11-04，v4 柔和现代）。

锁住两件容易悄悄坏掉的事：
1. 控件覆盖：v3 漏掉 QSlider / QRadioButton / QTextEdit 等，界面上会露出
   macOS 原生蓝滑块、系统灰单选圈，在暗房主题里非常突兀。
2. 基础色值：多个页面有内联 setStyleSheet 硬编码旧色值，换色板会「补丁感」。
"""
import re

from src.app.styles.theme import load_stylesheet


def test_stylesheet_is_loaded():
    qss = load_stylesheet()
    assert len(qss) > 5000
    assert "QWidget" in qss


def test_all_common_widgets_are_styled():
    qss = load_stylesheet()
    for selector in (
        "QTextEdit", "QPlainTextEdit", "QSlider::groove", "QSlider::sub-page",
        "QRadioButton::indicator", "QCheckBox::indicator", "QToolButton",
        "QGroupBox", "QScrollArea", "QProgressBar::chunk", "QSpinBox::up-button",
        "QTreeView", "QTabBar::tab", "QStatusBar", "QMenu::separator",
    ):
        assert selector in qss, f"控件 {selector} 没样式，会露出系统原生外观"


def test_interaction_states_exist():
    qss = load_stylesheet()
    for state in (":hover", ":focus", ":pressed", ":disabled", ":checked"):
        assert state in qss, f"缺交互态 {state}"


def test_no_malformed_hex_color():
    """手写 QSS 容易多打一位 hex（#D9DADDE），Qt 会静默忽略整条属性。"""
    qss = load_stylesheet()
    bad = re.findall(r"#[0-9A-Fa-f]{7}(?![0-9A-Fa-f])", qss)
    assert not bad, f"有 {len(bad)} 个非法颜色值：{bad[:3]}"


def test_v6_hig_palette_is_applied():
    """v6 Apple HIG 中性暗房色板必须真的写进 QSS。

    色值依据 dickwu/apple-design-skill tokens.md（dark appearance 语义色）：
    中性灰阶 + Apple 蓝单一强调色，背景不偏色（照片后期软件硬要求）。
    """
    qss = load_stylesheet()
    for color in ("#1C1C1E",   # 窗口底 secondarySystemBackground dark
                  "#161618",   # 侧栏
                  "#2C2C2E",   # 卡片 systemGray5 dark
                  "#3A3A3C",   # 控件填充 systemGray4 dark
                  "#0A84FF",   # accent systemBlue dark
                  "#0974DF",   # accent-fill（白字 4.5:1）
                  "#38383A",   # 分隔线
                  "#000000"):  # 看图区纯黑
        assert color in qss, f"v6 色值 {color} 缺失"


def test_v5_palette_fully_removed():
    """v5 深蓝旧色不允许残留（防止换主题出现补丁感）。"""
    qss = load_stylesheet()
    for color in ("#0D1420", "#0A101A", "#1B2A3E", "#16233A",
                  "#263B57", "#2C4666", "#FF9E45", "#EAF1FA"):
        assert color not in qss, f"v5 旧色 {color} 残留"


def test_no_stale_hardcoded_background_in_python():
    """内联 setStyleSheet 若还写着旧灰底，换主题后会留下灰色补丁。"""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "src" / "app"
    stale = []
    old = ("background:#17181A", "background:#1B1C1E",
           "background:#1E1F22", "background:#2B2C31",
           "background:#0D1420", "background:#0A101A",
           "background:#1B2A3E", "background:#16233A",
           "background:#263B57")
    for p in root.rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        for token in old:
            if token in text:
                stale.append(f"{p.name}: {token}")
    assert not stale, f"内联样式还有旧色：{stale}"


def test_no_white_surface():
    """只允许白色出现在文字/焦点边，不许出现纯白背景。"""
    qss = load_stylesheet()
    assert not re.search(r"background(?:-color)?\s*:\s*#FFFFFF", qss, re.I), "出现纯白底"


def test_indicator_icons_wired():
    """勾选/半选/单选指示与下拉箭头必须走自绘图标——

    QSS 给 indicator 设背景后 Qt 原生勾不再绘制（纯蓝方块看不出选中态），
    下拉箭头在深色主题下不可见。都是真机踩过的坑。
    """
    qss = load_stylesheet()
    for token in ("check.png", "dash.png", "dot.png", "chevron-down.png"):
        assert token in qss, f"{token} 未接线"
    # load_stylesheet 必须把占位符换成真实缓存路径
    assert "__ICON_DIR__" not in qss


def test_indicator_icon_files_generated():
    """图标文件真实生成（PNG 存在且非空）。"""
    from pathlib import Path
    from src.app.styles.theme import _cache_dir
    d = Path(_cache_dir())
    for name in ("check.png", "dash.png", "dot.png", "chevron-down.png"):
        f = d / name
        assert f.exists() and f.stat().st_size > 100, f"{name} 未生成"


def test_apply_palette_sets_placeholder():
    """placeholder 色必须与正文区分（QSS 不支持，走 palette）。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication
    from src.app.styles.theme import apply_palette
    app = QApplication.instance() or QApplication([])
    apply_palette(app)
    c = app.palette().color(QPalette.PlaceholderText)
    assert c == QColor(170, 170, 182)
