"""Apple HIG 中性暗房主题加载（v6）。

三件事：
1. 读 theme.qss 全局样式；
2. 生成勾选指示图标（勾/横杠/单选点/下拉箭头）到用户缓存目录并注入 QSS——
   QSS 一旦给 indicator 设了 background-color，Qt 原生样式就不再绘制勾/点，
   实测 offscreen 渲染是纯蓝方块，看不出选中态；
3. 提供 apply_palette 设置 PlaceholderText 色——QSS 不支持 placeholder 颜色，
   不设的话占位文本与正文同色（实测亮白），误导用户以为已有内容。
"""
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtWidgets import QAbstractItemView


def _cache_dir() -> Path:
    """主题资源缓存目录（打包后 app 包只读，可写位置用用户缓存）。"""
    import os
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/Library/Caches")
    d = Path(base) / "com.aistudio.ai-photo-manager" / "theme"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _draw_icon(name: str, painter_fn) -> Path:
    from PySide6.QtGui import QImage, QPainter
    img = QImage(32, 32, QImage.Format_ARGB32)
    img.fill(0)                                   # 全透明底
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    painter_fn(p)
    p.end()
    path = _cache_dir() / name
    img.save(str(path))
    return path


def _ensure_indicator_images() -> None:
    """生成 QSS 引用的白色指示图标（幂等）。"""
    from PySide6.QtCore import Qt, QPointF, QRectF
    from PySide6.QtGui import QColor, QPainterPath, QPen, QPolygonF

    def _white_pen(width, cap=Qt.RoundCap):
        pen = QPen(QColor("#FFFFFF"), width)
        pen.setCapStyle(cap)
        pen.setJoinStyle(Qt.RoundJoin)
        return pen

    _ensure_nav_icons()
    needed = ["check.png", "dash.png", "dot.png", "chevron-down.png",
              "chevron-up.png", "chevron-right.png"] + [f"nav_{n}_{c}.png" for n in
              ("gallery", "search", "culling", "sparkle", "gear", "report",
               "wand", "sliders", "panel") for c in ("blue", "white")]
    d = _cache_dir()
    if all((d / n).exists() for n in needed):
        return

    def _check(p):
        p.setPen(_white_pen(4.0))
        p.drawPolyline(QPolygonF([QPointF(8, 17), QPointF(13.5, 22.5), QPointF(25, 8)]))

    def _dash(p):
        p.setPen(_white_pen(4.0))
        p.drawLine(8, 16, 24, 16)

    def _dot(p):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(11, 11, 10, 10))

    def _chevron(p):
        # 下拉箭头：小 chevron，白（QSS border 三角 hack 在 down-arrow 上不渲染）
        path = QPainterPath()
        path.moveTo(9, 13)
        path.lineTo(16, 20)
        path.lineTo(23, 13)
        p.setPen(_white_pen(3.2))
        p.drawPath(path)

    def _chevron_up(p):
        path = QPainterPath()
        path.moveTo(9, 20)
        path.lineTo(16, 13)
        path.lineTo(23, 20)
        p.setPen(_white_pen(3.2))
        p.drawPath(path)

    def _chevron_right(p):
        path = QPainterPath()
        path.moveTo(13, 9)
        path.lineTo(20, 16)
        path.lineTo(13, 23)
        p.setPen(_white_pen(3.2))
        p.drawPath(path)

    for name, fn in (("check.png", _check), ("dash.png", _dash),
                     ("dot.png", _dot), ("chevron-down.png", _chevron),
                     ("chevron-up.png", _chevron_up),
                     ("chevron-right.png", _chevron_right)):
        _draw_icon(name, fn)


def _ensure_nav_icons() -> None:
    """侧栏导航图标：统一线条视觉语言（2.2px 圆头、24 网格）绘制 8 枚，
    每枚两套色——accent 蓝（未选中，HIG sidebars.md 惯例）与白色（选中）。
    输出 40px @dpr2（显示 20px），文字标签仍由侧栏文字格承担。
    """
    from PySide6.QtCore import Qt, QPointF, QRectF
    from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPolygonF

    def painter_for(color):
        def setup(p):
            pen = QPen(QColor(color), 2.2)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
        return setup

    def _gallery(p):
        for x, y in ((4, 4), (13.5, 4), (4, 13.5), (13.5, 13.5)):
            p.drawRoundedRect(QRectF(x, y, 6.5, 6.5), 1.6, 1.6)

    def _search(p):
        p.drawEllipse(QRectF(4.5, 4.5, 10.5, 10.5))
        p.drawLine(QPointF(14.2, 14.2), QPointF(19.5, 19.5))

    def _culling(p):
        # 两叠照片：后片 + 前片（选片 = 从一叠里挑）
        p.drawRoundedRect(QRectF(7, 3.5, 13, 10), 2, 2)
        p.drawRoundedRect(QRectF(4, 9, 13, 10), 2, 2)

    def _sparkle(p):
        # 四角闪光星（AI 惯用符号）
        path = QPainterPath()
        path.moveTo(12, 3.5)
        path.cubicTo(12.9, 9.4, 14.6, 11.1, 20.5, 12)
        path.cubicTo(14.6, 12.9, 12.9, 14.6, 12, 20.5)
        path.cubicTo(11.1, 14.6, 9.4, 12.9, 3.5, 12)
        path.cubicTo(9.4, 11.1, 11.1, 9.4, 12, 3.5)
        p.drawPath(path)

    def _gear(p):
        # 齿轮：外圆 + 8 根放射短齿 + 中心孔
        import math
        p.drawEllipse(QRectF(7.2, 7.2, 9.6, 9.6))
        p.drawEllipse(QRectF(10.6, 10.6, 2.8, 2.8))
        for i in range(8):
            a = math.pi / 4 * i
            x1, y1 = 12 + 6.6 * math.cos(a), 12 + 6.6 * math.sin(a)
            x2, y2 = 12 + 9.2 * math.cos(a), 12 + 9.2 * math.sin(a)
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def _report(p):
        # 文档：页面 + 三横线
        p.drawRoundedRect(QRectF(5.5, 3.5, 13, 17), 2, 2)
        for y in (8, 12, 16):
            p.drawLine(QPointF(8.5, y), QPointF(15.5, y))

    def _wand(p):
        # 魔棒（提示词修图）：斜杆 + 顶端闪光
        p.drawLine(QPointF(5, 19), QPointF(13.5, 10.5))
        p.drawLine(QPointF(16.5, 3.5), QPointF(16.5, 9.5))
        p.drawLine(QPointF(13.5, 6.5), QPointF(19.5, 6.5))

    def _sliders(p):
        # 调节滑杆组（设置）：三横线 + 三个圆钮
        for y, dotx in ((6.5, 15), (12, 8), (17.5, 15)):
            p.drawLine(QPointF(4, y), QPointF(20, y))
            p.setBrush(QColor("#161618"))
            p.drawEllipse(QRectF(dotx - 2.4, y - 2.4, 4.8, 4.8))
            p.setBrush(Qt.NoBrush)

    def _panel(p):
        # 侧栏折叠：面板外框 + 左栏竖线 + 左向箭头
        p.drawRoundedRect(QRectF(4, 5, 16, 14), 2, 2)
        p.drawLine(QPointF(9, 5), QPointF(9, 19))
        p.drawLine(QPointF(15.5, 9), QPointF(12.5, 12))
        p.drawLine(QPointF(12.5, 12), QPointF(15.5, 15))

    SHAPES = {"gallery": _gallery, "search": _search, "culling": _culling,
              "sparkle": _sparkle, "gear": _gear, "report": _report,
              "wand": _wand, "sliders": _sliders, "panel": _panel}

    for name, shape in SHAPES.items():
        for suffix, color in (("blue", "#0A84FF"), ("white", "#FFFFFF")):
            out = _cache_dir() / f"nav_{name}_{suffix}.png"
            if out.exists():
                continue
            img = QImage(40, 40, QImage.Format_ARGB32)
            img.fill(0)
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing, True)
            painter_for(color)(p)
            p.scale(40 / 24.0, 40 / 24.0)   # 24 网格 -> 40px（dpr2，显示 20px）
            shape(p)
            p.end()
            img.save(str(out))


class _ComboBoxPopupPolish(QObject):
    """修整 QComboBox 弹出列表（macOS 下 QSS 管不到容器圆角/限高）。

    现象（用户 2026-12-23 反馈）：标签下拉有 30 项时撑满整个屏幕高度、
    外框直角、窄框把「乡村小路 · 2」这类长文字裁掉。QSS 给
    QComboBoxPrivateContainer 设 border-radius / max-height 在 macOS 原生样式下
    不生效，只能在弹窗 Show 后补一次几何与圆角 mask。
    """

    def eventFilter(self, obj, event):
        if (event.type() == QEvent.Show
                and obj.metaObject().className() == "QComboBoxPrivateContainer"):
            QTimer.singleShot(0, lambda p=obj: self._polish(p))
        return False

    @staticmethod
    def _polish(popup):
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QBitmap, QPainter, QPainterPath
        from PySide6.QtWidgets import QApplication, QComboBox
        try:
            view = popup.findChild(QAbstractItemView)
            if view is None:
                return
            view.setMinimumWidth(180)          # 长标签文字不裁切
            view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            view.setMaximumHeight(332)
            view.updateGeometry()
            popup.setMaximumHeight(340)        # 30 项不再撑满全屏，出滚动条
            popup.updateGeometry()
            h = min(popup.height(), 340)
            # 从触发该弹窗的 QComboBox 下沿展开：左边缘严格对齐、留 6px 间距、
            # 不覆盖原控件 → 视觉上「从哪来、回哪去」；下方放不下才改向上展开。
            combo = popup.parentWidget()
            if isinstance(combo, QComboBox):
                tl = combo.mapToGlobal(QPoint(0, 0))
                w = max(combo.width(), view.minimumWidth())
                y = tl.y() + combo.height() + 6
                screen = combo.screen() or QApplication.primaryScreen()
                avail = screen.availableGeometry() if screen else None
                if avail is not None and y + h > avail.bottom():
                    y = tl.y() - h - 6
                popup.setGeometry(tl.x(), y, w, h)
            else:
                popup.resize(max(popup.width(), 180), h)
            path = QPainterPath()
            path.addRoundedRect(popup.rect().adjusted(0, 0, -1, -1), 10, 10)
            mask = QBitmap(popup.size())
            mask.fill(Qt.color0)
            p = QPainter(mask)
            p.setBrush(Qt.color1)
            p.setPen(Qt.NoPen)
            p.drawPath(path)
            p.end()
            popup.setMask(mask)                # 外框圆角 10px，与外面控件一致
        except RuntimeError:                   # 弹窗已销毁
            pass


def apply_palette(app) -> None:
    """设置 QSS 管不到的 palette 角色与 QComboBox 弹窗几何/圆角。"""
    from PySide6.QtGui import QColor, QPalette
    pal = app.palette()
    pal.setColor(QPalette.PlaceholderText, QColor(170, 170, 182))
    app.setPalette(pal)
    if getattr(app, "_ai_photo_popup_filter", None) is None:
        f = _ComboBoxPopupPolish(app)
        app.installEventFilter(f)
        app._ai_photo_popup_filter = f   # 保住 Python 引用


def load_stylesheet() -> str:
    """读取同级 theme.qss，注入指示图标绝对路径后返回全局样式。"""
    _ensure_indicator_images()
    p = Path(__file__).parent / "theme.qss"
    if not p.exists():
        return ""
    qss = p.read_text(encoding="utf-8")
    icons = str(_cache_dir()).replace("\\", "/")
    return qss.replace("__ICON_DIR__", icons)
