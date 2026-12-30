"""图库：相册式浏览 —— 大缩略图网格 + 沉浸式大图 + 收藏/淘汰轻操作。

与选片页的分工：图库只负责「看」和轻操作（收藏、移出废片），
不做相似分组与选片决策流程；预览效率优先。

交互约定：
    双击/空格 进大图   ←/→ 切换   +/- 或 Ctrl+滚轮 缩放   0 适配窗口
    F 收藏/取消        X/2 移到「已淘汰」（有确认，可撤销）   I 信息栏   Esc 退出
    ⌘⌫ / Shift+Delete 删除原文件到「废纸篓」（有二次确认；这是本页**唯一**
    会移除原文件的操作，且只移入废纸篓，可从废纸篓放回，绝不永久删除）
    多选后同一手势（或右键「删除选中的 N 张」）即**批量删除**，确认框会写明张数，
    逐张执行，部分失败单独汇总提示。

数据源：任意文件夹（最近 5 个文件夹快捷入口，默认打开上次浏览的目录）；
扫描自动排除「已淘汰」子目录。缩略图走全局磁盘缓存，二次浏览秒开。
"""
import math
import os
import shutil
import time

from PySide6.QtCore import QThread, QRect, QRectF, QUrl, QSize, Qt, Signal, QTimer, QPointF
from PySide6.QtGui import (QColor, QFont, QIcon, QImage, QKeySequence, QPainter, QPainterPath,
                           QPen, QPixmap, QPolygonF, QShortcut, QDesktopServices)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QListView,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
    QStackedWidget,
)

from src.app.widgets.file_dialogs import pick_directory
from src.app.widgets.flow_layout import FlowLayout, flow_pair, make_flow_host
from src.app.widgets.home_page import DragDirLineEdit
from src.app.widgets.waterfall_view import WaterfallView
from src.app.workers.cull_workers import (
    DirScanWorker, FaceLoader, FacePrintLoader, GpsLoader, PreviewLoader,
    ShootTimeLoader, TagWorker, ThumbLoader,
)
from src.config.settings import SettingsManager
from src.core import shoot_time
from src.core import gallery_meta as location
from src.core import work_meta
from src.core import photo_marks
from src.core import virtual_albums
from src.core import faces
from src.core.ai import tagger
from src.core.ai.score_cache import load_score
from src.core.culling.thumb_cache import ThumbCache
from src.core.image_io import photo_properties, extract_exif
from src.core.scoring.scorer import grade
from src.utils.file_utils import trash_file
from src.utils.logger import get_logger

logger = get_logger()

GICON = QSize(240, 240)
GGRID = QSize(252, 286)
DISCARD_DIR_NAME = "已淘汰"

# 用户标注色标调色板：photo_marks.color 存 key，查看器色板 / 缩略图描边共用同一映射。
_COLOR_HEX = {
    "red": "#FF453A", "orange": "#FF9F0A", "yellow": "#FFD60A",
    "green": "#30D158", "blue": "#0A84FF", "purple": "#BF5AF2",
}
_COLOR_ORDER = ["red", "orange", "yellow", "green", "blue", "purple"]
_COLOR_NAMES = {"red": "红", "orange": "橙", "yellow": "黄",
                "green": "绿", "blue": "蓝", "purple": "紫"}
# 旗标角标：glyph + 颜色（pick=绿勾 / reject=红叉）
_FLAG_BADGE = {"pick": ("✓", "#30D158"), "reject": ("✕", "#FF453A")}


def _mark_args(path):
    """取该图的 (旗标, 色标)。只读 peek，不给未标注照片落空条目。"""
    m = photo_marks.peek(path)
    return m.get("flag", ""), m.get("color", "")


def _is_exported(path) -> bool:
    """是否已导出（photo_marks 唯一标注源）。只读 peek。"""
    return bool(photo_marks.peek(path).get("exported"))


def _stars_of(path) -> int:
    """该图的人工星级（photo_marks 唯一标注源）。只读 peek，不落空条目。"""
    return int(photo_marks.peek(path).get("stars") or 0)


def _is_fav(path) -> bool:
    """该图是否收藏 ♥（photo_marks.fav，与 pick 旗标相互独立）。"""
    return bool(photo_marks.peek(path).get("fav"))

FILTER_ALL, FILTER_FAV, FILTER_SCORED, FILTER_STARS3 = "all", "fav", "scored", "stars3"
FILTER_PICK, FILTER_REJECT = "pick", "reject"
FILTER_EXPORTED = "exported"
FILTER_SOLO, FILTER_GROUP = "solo", "group"   # 按人脸数：单人 / 合影（2 张以上）
FILTER_EYES_CLOSED = "eyes_closed"            # 疑似闭眼（保守阈值，供人工复核）
CAT_GPS = "__gps__"   # 分类下拉里的「有定位」哨兵值
# 注意区分两个「时间」：
#   SORT_SHOT —— 拍摄时间（读 EXIF DateTimeOriginal），摄影上用这个才合理
#   SORT_TIME —— 文件时间（文件 mtime），拷贝/编辑/导出都会改变它
SORT_NAME, SORT_SHOT, SORT_TIME, SORT_SCORE, SORT_FAV, SORT_STARS = "name", "shot", "time", "score", "fav", "stars"
# 浏览布局：网格=方格+文件名+日期分组头；卡片=网格+拍摄时刻信息带；瀑布流=不等高多列纯照片流
LAYOUT_GRID, LAYOUT_WATERFALL, LAYOUT_CARD = "grid", "waterfall", "card"
CARD_BAND = 32     # 卡片模式底部信息带高度

# 等级 → 角标底色（与报告三档配色一致）
_GRADE_COLOR = {
    "S": QColor("#FFD60A"),
    "A": QColor("#30D158"),
    "B": QColor("#0A84FF"),
    "C": QColor("#FF9F0A"),
    "D": QColor("#8E8E93"),
}
_MISSING = object()

# 支持直接旋转的位图格式（RAW 不在内：像素旋转需重编码且丢信息）
ROTATABLE = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
_PREVIEW_LONG = 2600               # 大图预览的最长边（解码线程与 1:1 计算共用，别各写各的）


def _rotate_file(path: str, clockwise: bool) -> str:
    """把图片文件原地旋转 90° 并写回磁盘（退出大图 / 重启后仍是旋转后的方向）。
    返回空串=成功，否则为失败原因。

    先按 EXIF 方向摆正再转（相机竖拍的照片不会转错方向）；转完 EXIF 的
    Orientation 已被清掉，像素即最终方向——否则系统相册/预览会按旧标记再转一次。
    transpose 是无损几何变换（像素重排，不插值）；JPEG 回存 q95/4:4:4
    并保留原 EXIF，画质损失可忽略。RAW 走 XMP 旋转太复杂，直接提示不支持。
    """
    ext = os.path.splitext(path)[1].lower()
    if ext not in ROTATABLE:
        return f"该格式（{ext or '未知'}）不支持旋转"
    try:
        from PIL import Image, ImageOps
        with Image.open(path) as src:
            im = ImageOps.exif_transpose(src)
            im = im.transpose(
                Image.Transpose.ROTATE_270 if clockwise else Image.Transpose.ROTATE_90)
            kwargs = {}
            if ext in (".jpg", ".jpeg"):
                kwargs.update(quality=95, subsampling=0)
                exif = im.info.get("exif")      # exif_transpose 已清掉 Orientation
                if exif:
                    kwargs["exif"] = exif
            im.save(path, **kwargs)
    except Exception as exc:
        return str(exc)
    return ""


def _tool_icon(name: str, color: str = "#FFFFFF", size: int = 24) -> QIcon:
    """查看器底部工具条的矢量图标（QPainter 自绘，2x 位图保证 Retina 清晰）。

    不再拿 ⟲ ⟳ ⓘ ⌫ ✓ ✕ 这类特殊字符当按钮文字：macOS 上 fallback 字体把它们
    画得过大又被按钮裁掉，真机上看起来像乱码（「c 3 I 3」）。自绘图标任何机器
    上都是同一张清晰的图。
    """
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    s = float(size)
    col = QColor(color)

    def _pen(w):
        pn = QPen(col, max(1.5, s * w))
        pn.setCapStyle(Qt.RoundCap)
        pn.setJoinStyle(Qt.RoundJoin)
        return pn

    def _line(x1, y1, x2, y2, w):
        p.setPen(_pen(w))
        p.setBrush(Qt.NoBrush)
        p.drawLine(QPointF(x1 * s, y1 * s), QPointF(x2 * s, y2 * s))

    def _poly(points, w):
        p.setPen(_pen(w))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline(QPolygonF([QPointF(x * s, y * s) for x, y in points]))

    if name in ("rot_ccw", "rot_cw"):
        cx, cy, r = 0.5, 0.52, 0.29
        p.setPen(_pen(0.085))
        p.setBrush(Qt.NoBrush)
        # Qt 角度：0°=3 点钟，正值逆时针（视觉上）
        start, span = (0.0, 280.0) if name == "rot_ccw" else (180.0, -280.0)
        p.drawArc(QRectF((cx - r) * s, (cy - r) * s, 2 * r * s, 2 * r * s),
                  int(start * 16), int(span * 16))
        end = math.radians(start + span)
        ex, ey = cx + r * math.cos(end), cy - r * math.sin(end)
        # 圆弧末端切线方向（Qt y 轴向下）：逆时针 = (-sin, -cos)，顺时针取反
        if name == "rot_ccw":
            tx, ty = -math.sin(end), -math.cos(end)
        else:
            tx, ty = math.sin(end), math.cos(end)
        ang = math.atan2(ty, tx)
        head = math.radians(30)
        L = 0.25 * s
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawPolygon(QPolygonF([
            QPointF(ex * s, ey * s),
            QPointF(ex * s + L * math.cos(ang + math.pi - head),
                    ey * s + L * math.sin(ang + math.pi - head)),
            QPointF(ex * s + L * math.cos(ang - math.pi + head),
                    ey * s + L * math.sin(ang - math.pi + head)),
        ]))
    elif name == "info":
        p.setPen(_pen(0.085))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(0.5 * s, 0.5 * s), 0.36 * s, 0.36 * s)
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawEllipse(QPointF(0.5 * s, 0.31 * s), 0.062 * s, 0.062 * s)
        p.setPen(_pen(0.11))
        p.drawLine(QPointF(0.5 * s, 0.44 * s), QPointF(0.5 * s, 0.70 * s))
    elif name == "trash":
        _line(0.19, 0.27, 0.81, 0.27, 0.085)                       # 盖
        _poly([(0.40, 0.27), (0.40, 0.19), (0.60, 0.19), (0.60, 0.27)], 0.08)   # 提手
        _poly([(0.27, 0.36), (0.31, 0.83), (0.69, 0.83), (0.73, 0.36)], 0.085)  # 桶身
        _line(0.43, 0.46, 0.43, 0.72, 0.07)
        _line(0.57, 0.46, 0.57, 0.72, 0.07)
    elif name in ("prev", "next"):
        # 翻页箭头（矢量）：上一张 ◀ / 下一张 ▶，与收藏按钮并排
        if name == "prev":
            _poly([(0.62, 0.22), (0.34, 0.50), (0.62, 0.78)], 0.13)
        else:
            _poly([(0.38, 0.22), (0.66, 0.50), (0.38, 0.78)], 0.13)
    elif name == "check":
        _poly([(0.20, 0.54), (0.42, 0.74), (0.80, 0.27)], 0.13)
    elif name == "cross":
        _line(0.25, 0.25, 0.75, 0.75, 0.13)
        _line(0.75, 0.25, 0.25, 0.75, 0.13)
    elif name in ("heart", "heart_fill"):
        path = QPainterPath()
        path.moveTo(0.50 * s, 0.86 * s)
        path.cubicTo(0.14 * s, 0.58 * s, 0.10 * s, 0.30 * s, 0.28 * s, 0.21 * s)
        path.cubicTo(0.40 * s, 0.15 * s, 0.50 * s, 0.25 * s, 0.50 * s, 0.35 * s)
        path.cubicTo(0.50 * s, 0.25 * s, 0.60 * s, 0.15 * s, 0.72 * s, 0.21 * s)
        path.cubicTo(0.90 * s, 0.30 * s, 0.86 * s, 0.58 * s, 0.50 * s, 0.86 * s)
        if name == "heart_fill":
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawPath(path)
        else:
            p.setPen(_pen(0.085))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
    p.end()
    return QIcon(pm)


def _unique_path(dst: str) -> str:
    if not os.path.exists(dst):
        return dst
    stem, ext = os.path.splitext(dst)
    k = 1
    while os.path.exists(f"{stem}_{k}{ext}"):
        k += 1
    return f"{stem}_{k}{ext}"


def _draw_badges(p: QPainter, size: QSize, favorite: bool, score=None,
                 grade_str="", stars: int = 0, flag: str = "", color: str = "",
                 exported: bool = False):
    """在已画好照片的画布上叠加角标：左下评分 + 右上收藏星 + 右下人工星级
    + 左上旗标（pick/reject）+ 色标描边 + 左下「已导出」（photo_marks 用户标注）。

    小米相册风格：全部用半透明黑底白字/白星，不再用金色实心方块。
    位置全部锚定画布角，与画布比例无关。
    """
    if exported:
        # 左下「已导出」小标：放在评分上方，避免与右上收藏星/左上旗标/右下星级重叠
        txt = "已导出"
        f = QFont()
        f.setPixelSize(11)
        f.setBold(True)
        p.setFont(f)
        tw = p.fontMetrics().horizontalAdvance(txt) + 10
        th = 17
        x, y = 5, size.height() - th - 5
        if score is not None and grade_str:
            y -= 22                       # 评分也占左下，往上挪一层
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(36, 138, 61, 220))
        p.drawRoundedRect(x, y, tw, th, 5, 5)
        p.setPen(QColor("#FFFFFF"))
        p.drawText(x, y, tw, th, Qt.AlignCenter, txt)
    if score is not None and grade_str:
        txt = f"{int(round(score))} {grade_str}"
        f = QFont()
        f.setPixelSize(13)
        f.setBold(True)
        p.setFont(f)
        tw = p.fontMetrics().horizontalAdvance(txt) + 12
        th = 20
        x = 5
        y = size.height() - th - 5
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 140))
        p.drawRoundedRect(x, y, tw, th, 5, 5)
        p.setPen(QColor("#FFFFFF"))
        p.drawText(x, y, tw, th, Qt.AlignCenter, txt)
    if favorite:
        w = h = 24
        x, y = size.width() - w - 5, 5
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 120))
        p.drawRoundedRect(x, y, w, h, 12, 12)
        p.setPen(QColor("#FFD60A"))
        f = QFont()
        f.setPixelSize(14)
        f.setBold(True)
        p.setFont(f)
        p.drawText(x, y, w, h, Qt.AlignCenter, "★")
    if stars:
        txt = "★" * int(stars)
        f = QFont()
        f.setPixelSize(13)
        f.setBold(True)
        p.setFont(f)
        tw = p.fontMetrics().horizontalAdvance(txt) + 10
        th = 20
        x = size.width() - tw - 5
        y = size.height() - th - 5
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 140))
        p.drawRoundedRect(x, y, tw, th, 5, 5)
        p.setPen(QColor("#FFD60A"))
        p.drawText(x, y, tw, th, Qt.AlignCenter, txt)
    # 左上：旗标（pick 绿勾 / reject 红叉），半透明圆底 + 着色 glyph
    if flag in _FLAG_BADGE:
        glyph, col = _FLAG_BADGE[flag]
        w = h = 24
        x, y = 5, 5
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 120))
        p.drawRoundedRect(x, y, w, h, 12, 12)
        p.setPen(QColor(col))
        f = QFont()
        f.setPixelSize(14)
        f.setBold(True)
        p.setFont(f)
        p.drawText(x, y, w, h, Qt.AlignCenter, glyph)
    # 色标：整图内侧描边（inset ~1.5px，贴合照片 6px 圆角）
    if color in _COLOR_HEX:
        p.setPen(QPen(QColor(_COLOR_HEX[color]), 3))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(1.5, 1.5, size.width() - 3, size.height() - 3), 6, 6)


def _decorate(thumb: QPixmap, favorite: bool, score=None, grade_str="",
              canvas_size: QSize = GICON, stars: int = 0,
              flag: str = "", color: str = "", card_time: str = "",
              exported: bool = False) -> QPixmap:
    """网格/卡片缩略图成品图：**画布紧贴照片比例、零留白**。

    旧实现是方形画布 + KeepAspectRatio 居中 + 12px 内缩 → 横图上下、
    竖图左右全是底色（用户红框吐槽的空间浪费）。现在改为：
    宽度取 canvas_size.width()，高度按照片自身比例算（限制在 0.5~1.9 倍宽，
    防全景/长竖图把行高拉爆），照片铺满画布；卡片模式信息带紧贴照片下沿。

    canvas_size.width() 只取宽度用；返回画布的实际尺寸可与输入不同。
    """
    band = 48 if card_time else 0
    w = max(80, canvas_size.width())
    ratio = thumb.height() / max(1, thumb.width())
    photo_h = max(40, min(int(w * 1.9), max(40, round(w * max(0.5, ratio)))))
    canvas = QPixmap(w, photo_h + band)
    canvas.fill(QColor("#1C1C1E"))
    p = QPainter(canvas)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    # 小米相册式圆角照片：10px 圆角裁剪（Photos.app 观感）
    from PySide6.QtGui import QPainterPath
    radius = 10.0
    clip = QPainterPath()
    clip.addRoundedRect(0, 0, w, photo_h, radius, radius)
    p.setClipPath(clip)
    p.drawPixmap(0, 0, w, photo_h, thumb)      # 铺满，零边距
    p.setClipping(False)
    _draw_badges(p, QSize(w, photo_h), favorite, score, grade_str, stars, flag, color, exported)
    if card_time:
        top = photo_h
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#232325"))
        p.drawRect(0, top, w, band)
        f = QFont()
        f.setPixelSize(13)
        p.setFont(f)
        p.setPen(QColor(235, 235, 245, 150))
        p.drawText(QRect(10, top, w - 20, band),
                   Qt.AlignVCenter | Qt.AlignLeft, card_time)
        if stars:
            p.setPen(QColor("#FFD60A"))
            p.drawText(QRect(10, top, w - 20, band),
                       Qt.AlignVCenter | Qt.AlignRight, "★" * int(stars))
    p.end()
    return canvas


def _decorate_flow(thumb: QPixmap, width: int, favorite: bool, score=None,
                   grade_str="", stars: int = 0, flag: str = "", color: str = "",
                   exported: bool = False) -> QPixmap:
    """瀑布流成品图：按缩略图自身宽高比出画布（不裁切不补边），叠加角标。

    缩略图本身是按比例生成的 JPEG，比例即原图比例；宽度取列宽基准，
    绘制时由视图再缩放到实际列宽，质量足够。
    """
    if thumb.isNull():
        return QPixmap()
    w = max(120, int(width))
    h = max(60, round(w * thumb.height() / max(1, thumb.width())))
    canvas = QPixmap(w, h)
    canvas.fill(QColor("#1C1C1E"))
    p = QPainter(canvas)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    from PySide6.QtGui import QPainterPath
    clip = QPainterPath()
    clip.addRoundedRect(0, 0, w, h, 10.0, 10.0)
    p.setClipPath(clip)
    p.drawPixmap(0, 0, w, h, thumb)
    p.setClipping(False)
    _draw_badges(p, QSize(w, h), favorite, score, grade_str, stars, flag, color, exported)
    p.end()
    return canvas


def _rounded(pm: "QPixmap", radius: int = 12) -> "QPixmap":
    """给封面加圆角（相册封面是圆角卡片，不是硬方块）。四角透明+抗锯齿。"""
    from PySide6.QtGui import QPainter, QPainterPath

    out = QPixmap(pm.size())
    out.fill(Qt.transparent)
    path = QPainterPath()
    path.addRoundedRect(0, 0, pm.width(), pm.height(), radius, radius)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setClipPath(path)
    p.drawPixmap(0, 0, pm)
    p.end()
    return out


class _GalleryGrid(QListWidget):
    """图库网格：让「物理 Ctrl 键 + 点击」也能多选切换。

    Qt 在 macOS 上把 ControlModifier 映射到 ⌘(Command)，ExtendedSelection
    只认 ⌘；用户习惯按 Ctrl —— 这里把物理 Ctrl(MetaModifier) 手动按
    「切换选中」处理。Shift 范围选、⌘ 行为保持系统默认。
    """

    def mousePressEvent(self, event):
        if (event.button() == Qt.LeftButton
                and event.modifiers() & Qt.MetaModifier
                and not event.modifiers() & Qt.ControlModifier):
            item = self.itemAt(event.position().toPoint())
            if item is not None and item.flags() & Qt.ItemIsSelectable:
                item.setSelected(not item.isSelected())
                event.accept()
                return
        super().mousePressEvent(event)


class _ScaledImageLabel(QLabel):
    """大图查看器的画布：pixmap 按「控件几何」缩放绘制。

    缩放策略（v1.35.11 起）：控件里永远只放**原始预览 pixmap**（≤2600），
    控件尺寸 = 显示尺寸（预览 × zoom，可远大于 pixmap 像素数）；绘制时由
    painter 一次性把预览缩放到显示尺寸——**只画可见视口**，成本 ∝ 视口像素、
    与 zoom 无关 → 缩放只改几何、零重渲染，深放大也跟手不卡顿。
    放大超过 2× 后切换为最近邻：显示真实像素（锐利），而非纯插值的糊。
    """

    def paintEvent(self, event):
        pm = self.pixmap()
        if pm is None or pm.isNull():
            super().paintEvent(event)      # 无图（解码中…/加载失败）→ 走默认文本绘制
            return
        p = QPainter(self)
        mag = self.width() / max(1, pm.width())   # 显示倍率（相对预览）
        p.setRenderHint(QPainter.SmoothPixmapTransform, mag <= 2.0)
        p.drawPixmap(QRectF(self.rect()), pm, QRectF(pm.rect()))


class _GalleryViewer(QDialog):
    """沉浸式大图浏览：滚轮区缩放、EXIF 侧栏、收藏与移出。

    收藏/移出动作通过信号交回 GalleryPage 落地（设置持久化 / 文件移动），
    对话框自身只管显示与快捷键。
    """
    favorite_toggled = Signal(str, bool)     # path, on
    rating_set = Signal(str, int)            # path, 1-5（0=清除）
    flag_set = Signal(str, str)              # path, ""/"pick"/"reject"（photo_marks）
    color_set = Signal(str, str)             # path, "" 或色标 key
    discarded = Signal(str)                  # path
    delete_requested = Signal(str)           # path → 删除原文件（移入废纸篓，二次确认）
    rotate_requested = Signal(str, bool)     # path, clockwise

    def __init__(self, paths, current_path, favorites: dict, ratings: dict = None,
                 flags: dict = None, colors: dict = None, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._favorites = dict(favorites)
        self._ratings = dict(ratings or {})
        self._flags = dict(flags or {})
        self._colors = dict(colors or {})
        self._pos = max(0, self._paths.index(current_path)) if current_path in self._paths else 0
        self._loader = None
        self._pending = None
        self._token = 0
        self._pixmap = None
        self._zoom = 0.0          # 0 = 适配窗口；>0 为缩放系数
        self._panning = False      # 左键拖拽平移进行中
        self._pan_start = None     # 拖拽起点（全局坐标）
        self._pan_sb = (0, 0)      # 拖拽起点的滚动条位置
        self._anchor = None        # 缩放锚点：(光标位置, 旧zoom, 新zoom)，渲染后应用
        # 渲染合并：一次捏合/滚轮会连发几十个事件，逐个重渲染巨型 pixmap 会
        # 把主线程堵死（表现为停止手势后画面还在动、且拖不动）。用 singleShot(0)
        # 把「更新 zoom」与「重渲染」解耦——每帧最多渲染一次。
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._apply_zoom)
        self.setWindowTitle("图库预览")
        # 小米相册式沉浸预览：纯黑背景、上下半透明悬浮条、单击隐藏 UI
        self.setStyleSheet(
            "QDialog{background:#000000;color:#FFFFFF;}"
            "QLabel{color:#FFFFFF;background:transparent;}"
        )
        self._ui_visible = True   # 单击图片切换上下浮层
        self._strip_loader = None
        self._strip_token = 0
        self._old_strip_loaders = []   # 旋转重建缩略图条时换下来的旧线程，关窗前要等
        self._previews = {}            # 完整预览 LRU {path: (mtime, QPixmap)}
        try:
            sm = SettingsManager()
            self._preload_on = sm.get_viewer_preload()
            self._preview_long = sm.get_preview_long()   # 预览清晰度（设置可选）
        except Exception:
            self._preload_on = True
            self._preview_long = _PREVIEW_LONG
        self._orig_dims = {}           # {path: (w, h)} 原始尺寸缓存（缩放百分比用）
        self._pre_loader = None        # 相邻照片预解码线程
        self._pre_token = 0
        self._pre_path = ""
        self._build_ui()
        self._init_strip()
        self._show_current()

    def _make_star_icon(self, ch, color, size=24):
        """用 QPainter 直接把星号画到透明位图，避开按钮文字动态样式不渲染的问题。"""
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.setPen(QColor(color))
        f = QFont()
        f.setPixelSize(int(size * 0.92))
        p.setFont(f)
        p.drawText(pm.rect(), Qt.AlignCenter, ch)
        p.end()
        return QIcon(pm)

    def _make_x_icon(self, color, size=22):
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor(color), 2)
        p.setPen(pen)
        m = size * 0.28
        p.drawLine(int(m), int(m), int(size - m), int(size - m))
        p.drawLine(int(size - m), int(m), int(m), int(size - m))
        p.end()
        return QIcon(pm)

    def _init_strip(self):
        """底部缩略图条：为每张照片建 item，后台流式加载小缩略图。"""
        from src.core.culling.thumb_cache import ThumbCache
        from src.app.workers.cull_workers import ThumbLoader
        old = getattr(self, "_strip_loader", None)
        if old is not None and not old.isFinished():   # 旋转后重建：先停旧线程，避免关窗时线程未结束
            old.stop()
            old.wait(2000)
            if not old.isFinished():
                self._old_strip_loaders.append(old)   # 还没退完：关窗时统一等
        self._strip_cache = ThumbCache(size=120)
        self._strip.clear()
        for p in self._paths:
            it = QListWidgetItem()
            it.setData(Qt.UserRole, p)
            it.setToolTip(os.path.basename(p))
            # 必须给明确 sizeHint，否则 IconMode 下 item sizeHint=(-1,-1) 全堆叠在左边
            it.setSizeHint(QSize(60, 64))
            self._strip.addItem(it)
        self._strip_token += 1
        loader = ThumbLoader(self._strip_cache, self._paths, self._strip_token, self)
        loader.thumb_ready.connect(self._on_strip_thumb)
        loader.done.connect(lambda _t: None)

        def _on_fin():
            if self._strip_loader is loader:
                self._strip_loader = None
            loader.deleteLater()

        loader.finished.connect(_on_fin)
        self._strip_loader = loader
        loader.start()

    def _on_strip_thumb(self, token, idx, data):
        if token != self._strip_token:
            return
        if idx >= self._strip.count():
            return
        pm = QPixmap()
        pm.loadFromData(data)
        if pm.isNull():
            return
        it = self._strip.item(idx)
        if it is not None:
            it.setIcon(QIcon(pm))

    def _on_strip_click(self, item):
        p = item.data(Qt.UserRole)
        if p and p in self._paths:
            new_pos = self._paths.index(p)
            if new_pos == self._pos:
                return          # 点的就是当前项，不重复加载
            self._pos = new_pos
            self._show_current()

    def _sync_strip(self):
        """切换照片后：缩略图条高亮当前项并滚动到它。"""
        if 0 <= self._pos < self._strip.count():
            self._strip.blockSignals(True)
            self._strip.setCurrentRow(self._pos)
            self._strip.blockSignals(False)
            self._strip.scrollToItem(self._strip.item(self._pos),
                                    QListWidget.PositionAtCenter)

    # ---------------- UI ----------------
    def _build_ui(self):
        # 小米相册式沉浸预览：纯黑底 + 顶部/底部半透明悬浮条，单击图片隐藏 UI
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        main_v = QVBoxLayout()
        main_v.setContentsMargins(0, 0, 0, 0)
        main_v.setSpacing(0)

        # ---- 顶部悬浮条 ----
        self._top_bar = QWidget()
        self._top_bar.setStyleSheet("background:rgba(0,0,0,180);")
        top = QHBoxLayout(self._top_bar)
        top.setContentsMargins(16, 10, 16, 10)
        top.setSpacing(10)
        self._title = QLabel()
        self._title.setStyleSheet("font-size:14px;color:#FFFFFF;")
        top.addWidget(self._title, 1)
        # 缩放指示 + 快捷档位：鼠标党不用记 0/± 键也能一键回适配或 1:1
        self._zoom_label = QLabel("适配")
        self._zoom_label.setStyleSheet(
            "font-size:12px;color:rgba(235,235,245,160);background:rgba(255,255,255,14);"
            "border-radius:8px;padding:3px 8px;")
        self._zoom_label.setMinimumWidth(52)
        self._zoom_label.setAlignment(Qt.AlignCenter)
        top.addWidget(self._zoom_label)

        def _pill(text, tip, slot):
            b = QPushButton(text)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(tip)
            b.setStyleSheet(
                "QPushButton{background:rgba(255,255,255,22);color:#FFFFFF;border:none;"
                "border-radius:12px;padding:5px 12px;font-size:12px;}"
                "QPushButton:hover{background:rgba(255,255,255,50);}")
            b.clicked.connect(slot)
            return b

        top.addWidget(_pill("适配", "适配窗口（0）", self._show_fit))
        top.addWidget(_pill("1:1", "按原图 100% 显示（先看清晰度用）", self._show_100))
        btn_close = QPushButton()
        btn_close.setFixedSize(32, 32)
        btn_close.setIcon(_tool_icon("cross", "#FFFFFF", size=18))
        btn_close.setIconSize(QSize(16, 16))
        btn_close.setToolTip("关闭（Esc / 空格）")
        btn_close.setCursor(Qt.PointingHandCursor)
        btn_close.setStyleSheet(
            "QPushButton{background:rgba(255,255,255,30);border:none;"
            "border-radius:16px;}"
            "QPushButton:hover{background:rgba(255,255,255,60);}")
        btn_close.clicked.connect(self.close)
        top.addWidget(btn_close)
        main_v.addWidget(self._top_bar)

        # ---- 中间：左箭头 + 图片区 + 右箭头 ----
        mid = QHBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(0)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(False)
        self._scroll.setAlignment(Qt.AlignCenter)
        self._scroll.setStyleSheet("QScrollArea{background:#000000;border:none;}"
                                   "QScrollArea > QWidget > QWidget{background:#000000;}")
        self._image = _ScaledImageLabel("解码中…")
        self._image.setAlignment(Qt.AlignCenter)
        self._image.setStyleSheet("background:transparent;color:rgba(235,235,245,105);")
        self._scroll.setWidget(self._image)
        self._scroll.setFocusPolicy(Qt.NoFocus)
        self._image.setFocusPolicy(Qt.NoFocus)
        self._scroll.installEventFilter(self)
        self._scroll.viewport().installEventFilter(self)
        mid.addWidget(self._scroll, 1)
        main_v.addLayout(mid, 1)

        # ---- 底部悬浮条：缩略图条 + 操作按钮 ----
        self._bot_bar = QWidget()
        self._bot_bar.setStyleSheet("background:rgba(0,0,0,190);")
        bot_v = QVBoxLayout(self._bot_bar)
        bot_v.setContentsMargins(0, 0, 0, 0)
        bot_v.setSpacing(0)

        # 缩略图条（小米相册预览标志性元素：横向小图，点击/滑动快速定位）
        self._strip = QListWidget()
        self._strip.setViewMode(QListWidget.IconMode)
        self._strip.setIconSize(QSize(56, 56))
        # 必须强制单行 + 固定尺寸：IconMode 默认会换行，52 张图排成两行后
        # 垂直滚动条又是关掉的 → 当前张在高亮时视觉上落到别的小图上，
        # 表现为「大图和底部小缩略图对应不上」。单行横向滚动才与 _pos 一一对应。
        self._strip.setWrapping(False)
        self._strip.setResizeMode(QListView.Fixed)
        self._strip.setMovement(QListWidget.Static)
        self._strip.setSpacing(4)
        self._strip.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._strip.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._strip.setSelectionMode(QListWidget.SingleSelection)
        self._strip.setFixedHeight(74)
        self._strip.setFocusPolicy(Qt.NoFocus)
        self._strip.setStyleSheet(
            "QListWidget{background:transparent;border:none;}"
            "QListWidget::item{padding:0;margin:2px;border-radius:4px;background:transparent;}"
            "QListWidget::item:selected{background:rgba(10,132,255,120);border:2px solid #0A84FF;}")
        self._strip.itemClicked.connect(self._on_strip_click)
        bot_v.addWidget(self._strip)

        # 分隔线
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background:rgba(255,255,255,35);")
        bot_v.addWidget(sep)

        # 操作按钮行
        bot = QHBoxLayout()
        bot.setContentsMargins(16, 6, 16, 8)
        bot.setSpacing(6)

        def _circle_btn(icon, tip, slot, size=40):
            b = QPushButton()
            b.setFixedSize(size, size)
            b.setIcon(icon)
            b.setIconSize(QSize(int(size * 0.55), int(size * 0.55)))
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(tip)
            b.setStyleSheet(
                "QPushButton{background:rgba(255,255,255,22);border:none;"
                "border-radius:%dpx;}"
                "QPushButton:hover{background:rgba(255,255,255,55);}"
                "QPushButton:disabled{color:rgba(255,255,255,80);"
                "background:rgba(255,255,255,10);}" % (size // 2))
            b.clicked.connect(slot)
            return b

        def _cell(widget, text, row_h=40):
            """按钮 + 底部功能文字：图标一眼认不出也能看懂每个按钮是干嘛的。"""
            box = QWidget()
            box.setObjectName("viewerCell")
            box.setStyleSheet("QWidget#viewerCell{background:transparent;}")
            v = QVBoxLayout(box)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(3)
            row = QWidget()
            row.setObjectName("viewerCellRow")
            row.setStyleSheet("QWidget#viewerCellRow{background:transparent;}")
            row.setFixedHeight(row_h)
            rl = QVBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.addWidget(widget, 0, Qt.AlignHCenter | Qt.AlignBottom)
            v.addWidget(row)
            cap = QLabel(text)
            cap.setAlignment(Qt.AlignCenter)
            cap.setStyleSheet("color:rgba(235,235,245,160);font-size:12px;background:transparent;")
            v.addWidget(cap)
            return box

        # 翻页和收藏并排：鼠标不用在大图两侧和底部之间来回跑
        self._prev_btn = _circle_btn(_tool_icon("prev"), "上一张（←）", self._go_prev)
        bot.addWidget(_cell(self._prev_btn, "上一张"))
        self._fav_icon_off = _tool_icon("heart", "#FFFFFF")
        self._fav_icon_on = _tool_icon("heart_fill", "#FFD60A")
        self._fav_btn = _circle_btn(self._fav_icon_off, "收藏（F）", lambda: self._toggle_favorite())
        bot.addWidget(_cell(self._fav_btn, "收藏"))
        self._next_btn = _circle_btn(_tool_icon("next"), "下一张（→）", self._go_next)
        bot.addWidget(_cell(self._next_btn, "下一张"))
        bot.addSpacing(8)
        self._rot_ccw_btn = _circle_btn(_tool_icon("rot_ccw"), "逆时针旋转 90°（L）",
                                        lambda: self._request_rotate(False))
        self._rot_cw_btn = _circle_btn(_tool_icon("rot_cw"), "顺时针旋转 90°（R）",
                                       lambda: self._request_rotate(True))
        bot.addWidget(_cell(self._rot_ccw_btn, "左转"))
        bot.addWidget(_cell(self._rot_cw_btn, "右转"))
        self._props_btn = _circle_btn(_tool_icon("info"), "属性（P）", self._show_props)
        bot.addWidget(_cell(self._props_btn, "属性"))
        self._del_btn = _circle_btn(_tool_icon("trash", "#FF453A"),
                                    "删除到废纸篓（⌘⌫）", self._request_delete)
        bot.addWidget(_cell(self._del_btn, "删除"))

        bot.addSpacing(14)
        # 星级用 QIcon 显示（★/☆ 作为按钮文字在动态样式下真机不渲染，改图标最稳）
        self._icon_star_on = self._make_star_icon("\u2605", "#FFD60A")
        self._icon_star_off = self._make_star_icon("\u2606", "#8E8E93")
        self._star_btns = []
        star_row = QWidget()
        star_row.setObjectName("viewerStarRow")
        star_row.setStyleSheet("QWidget#viewerStarRow{background:transparent;}")
        star_lay = QHBoxLayout(star_row)
        star_lay.setContentsMargins(0, 0, 0, 0)
        star_lay.setSpacing(2)
        for i in range(1, 6):
            b = QPushButton()
            b.setFixedSize(28, 28)
            b.setIconSize(QSize(22, 22))
            b.setToolTip(f"{i} 星（按 {i}）")
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(
                "QPushButton{background:transparent;border:none;border-radius:14px;}"
                "QPushButton:hover{background:rgba(255,255,255,30);}")
            b.clicked.connect(lambda _=False, n=i: self._request_rating(n))
            self._star_btns.append(b)
            star_lay.addWidget(b)
        bot.addWidget(_cell(star_row, "评分"))
        clr = QPushButton()
        clr.setFixedSize(28, 28)
        clr.setIconSize(QSize(20, 20))
        clr.setToolTip("清除星级（0）")
        clr.setCursor(Qt.PointingHandCursor)
        clr.setIcon(self._make_x_icon("#8E8E93"))
        clr.setStyleSheet(
            "QPushButton{background:transparent;border:none;border-radius:14px;}"
            "QPushButton:hover{background:rgba(255,255,255,30);}")
        clr.clicked.connect(lambda: self._request_rating(0))
        bot.addWidget(_cell(clr, "清除"))

        # ---- 旗标 pick/reject + 色标（photo_marks 用户标注，与星级/收藏独立）----
        bot.addSpacing(14)
        self._pick_btn = _circle_btn(_tool_icon("check"), "标为精选 pick（[）",
                                     lambda: self._set_flag("pick"))
        self._rej_btn = _circle_btn(_tool_icon("cross"), "标为淘汰 reject（]）",
                                    lambda: self._set_flag("reject"))
        bot.addWidget(_cell(self._pick_btn, "精选"))
        bot.addWidget(_cell(self._rej_btn, "淘汰"))
        bot.addSpacing(6)
        self._color_btns = {}
        for i, _name in enumerate(_COLOR_ORDER):
            cb = QPushButton()
            cb.setFixedSize(24, 24)
            # 提示快捷键：Shift+1..Shift+6 直接打色标，与 1-5 评星 / 0 清评分不冲突
            cb.setToolTip(f"色标：{_COLOR_NAMES[_name]}（Shift+{i + 1}）")
            cb.setCursor(Qt.PointingHandCursor)
            cb.setStyleSheet(
                "QPushButton{background:%s;border:none;border-radius:12px;}"
                "QPushButton:hover{border:2px solid rgba(255,255,255,140);}" % _COLOR_HEX[_name])
            cb.clicked.connect(lambda _=False, n=_name: self._set_color(n))
            self._color_btns[_name] = cb
            bot.addWidget(_cell(cb, _COLOR_NAMES[_name]))

        bot.addStretch(1)
        bot_v.addLayout(bot)
        # 底条响应式：窄窗口下按钮群不挤压变形——包一层横向滚动容器
        #（滚动条隐藏，双指/Shift+滚轮可平移；正常宽度下完全无感）。
        bot_scroll = QScrollArea()
        bot_scroll.setWidgetResizable(True)
        bot_scroll.setFrameShape(QScrollArea.NoFrame)
        bot_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        bot_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        bot_scroll.setFixedHeight(self._bot_bar.sizeHint().height())
        bot_scroll.setWidget(self._bot_bar)
        main_v.addWidget(bot_scroll)

        root.addLayout(main_v, 1)

        # 右侧属性侧栏（P 键 / ⌘I 切换）
        self._side = QLabel()
        self._side.setWordWrap(True)
        self._side.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self._side.setFixedWidth(260)
        self._side.setStyleSheet("color:rgba(235,235,245,220);font-size:13px;background:rgba(0,0,0,220);padding:16px;")
        self._side.setVisible(False)
        root.addWidget(self._side)
        self.resize(1400, 900)

    def _toggle_ui(self):
        """小米相册式沉浸：单击图片切换上下悬浮条显隐（翻页键已在底部条里）。"""
        self._ui_visible = not self._ui_visible
        self._top_bar.setVisible(self._ui_visible)
        self._bot_bar.setVisible(self._ui_visible)
        self._apply_zoom()   # 上下条隐/显后视口高度变了，重新适配

    def _copy_current(self):
        """⌘C 复制当前预览图到剪贴板（发微信/粘贴用）。

        用预览级（长边 2600px）而非 40MP 原图：剪贴板 PNG 数据大、序列化慢；
        聊天窗口发图预览级足够。要完整画质走「导出收藏」。
        """
        if self._pixmap is None or self._pixmap.isNull():
            return
        from PySide6.QtGui import QGuiApplication
        QGuiApplication.clipboard().setImage(self._pixmap.toImage())
        self._title.setText("✓ 已复制到剪贴板（预览尺寸）")
        self._title.repaint()
        QTimer.singleShot(1200, self._restore_title)

    def _restore_title(self):
        try:
            path = self._current_path()
            if path is not None:
                self._title.setText(
                    f"{os.path.basename(path)}    {self._pos + 1} / {len(self._paths)}")
        except RuntimeError:
            pass

    def _pop_fav_heart(self):
        """点亮收藏时心形脉动一下（HIG Delight：短暂、有目的、不打断）。"""
        from PySide6.QtCore import QVariantAnimation
        btn = self._fav_btn
        base = btn.iconSize().width()

        def on_tick(t):
            size = int(round(base + 8 * __import__("math").sin(3.14159265 * t)))
            btn.setIconSize(QSize(size, size))

        anim = QVariantAnimation(self)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setDuration(240)
        anim.valueChanged.connect(on_tick)
        anim.finished.connect(anim.deleteLater)
        anim.start()

    def _toggle_favorite(self):
        path = self._current_path()
        if path is None:
            return
        on = not self._favorites.get(path)
        self._favorites[path] = on
        self.favorite_toggled.emit(path, on)
        # 只更新收藏按钮，不重新加载图片（否则 RAW 重新解码会闪烁、卡顿）
        self._update_fav_btn()
        if on:
            self._pop_fav_heart()

    def _update_fav_btn(self):
        path = self._current_path()
        on = bool(path and self._favorites.get(path))
        self._fav_btn.setIcon(self._fav_icon_on if on else self._fav_icon_off)
        bg, hov = (("rgba(232,147,63,80)", "rgba(232,147,63,130)") if on
                   else ("rgba(255,255,255,22)", "rgba(255,255,255,55)"))
        self._fav_btn.setStyleSheet(
            "QPushButton{background:%s;border:none;border-radius:20px;}"
            "QPushButton:hover{background:%s;}" % (bg, hov))

    # ---------------- 星级 ----------------
    def _request_rating(self, stars):
        path = self._current_path()
        if path is None:
            return
        stars = max(0, min(5, int(stars)))
        if stars:
            self._ratings[path] = stars
        else:
            self._ratings.pop(path, None)
        self.rating_set.emit(path, stars)
        self._update_star_styles(path)

    def _update_star_styles(self, path=None):
        path = path or self._current_path()
        stars = self._ratings.get(path, 0) if path else 0
        for i, b in enumerate(self._star_btns, 1):
            # 选中黄星 / 未选中灰星，全部走 QIcon
            b.setIcon(self._icon_star_on if i <= stars else self._icon_star_off)
        self._update_fav_btn()

    # ---------------- 旗标 / 色标（photo_marks，与星级/收藏独立）----------------
    def _set_flag(self, flag):
        path = self._current_path()
        if path is None:
            return
        cur = self._flags.get(path, "")
        new = "" if cur == flag else flag      # 再点一次当前旗标 = 清除
        if new:
            self._flags[path] = new
        else:
            self._flags.pop(path, None)
        self.flag_set.emit(path, new)
        self._update_mark_styles(path)

    def _set_color(self, color):
        path = self._current_path()
        if path is None:
            return
        cur = self._colors.get(path, "")
        new = "" if cur == color else color
        if new:
            self._colors[path] = new
        else:
            self._colors.pop(path, None)
        self.color_set.emit(path, new)
        self._update_mark_styles(path)

    def _update_mark_styles(self, path=None):
        path = path or self._current_path()
        flag = self._flags.get(path, "") if path else ""
        color = self._colors.get(path, "") if path else ""
        self._pick_btn.setStyleSheet(
            "QPushButton{background:%s;border:none;border-radius:20px;}"
            "QPushButton:hover{background:rgba(255,255,255,55);}"
            % ("rgba(48,209,88,60)" if flag == "pick" else "rgba(255,255,255,22)"))
        self._rej_btn.setStyleSheet(
            "QPushButton{background:%s;border:none;border-radius:20px;}"
            "QPushButton:hover{background:rgba(255,255,255,55);}"
            % ("rgba(255,69,58,60)" if flag == "reject" else "rgba(255,255,255,22)"))
        for name, cb in self._color_btns.items():
            ring = "border:3px solid #FFFFFF;" if color == name else "border:3px solid transparent;"
            cb.setStyleSheet("QPushButton{background:%s;%sborder-radius:12px;}"
                             % (_COLOR_HEX[name], ring))

    # ---------------- 导航 ----------------
    def _current_path(self):
        return self._paths[self._pos] if self._paths else None

    def _show_current(self):
        path = self._current_path()
        if path is None:
            return
        self._title.setText(
            f"{os.path.basename(path)}    {self._pos + 1} / {len(self._paths)}")
        self._update_star_styles(path)
        self._update_mark_styles(path)
        self._update_nav_buttons()
        if hasattr(self, "_strip"):
            self._sync_strip()
        self._fill_side(path)
        self._zoom = 0.0
        self._pixmap = None
        if path not in self._orig_dims:
            try:
                meta = extract_exif(path)
                self._orig_dims[path] = (int(meta.get("width") or 0),
                                         int(meta.get("height") or 0))
            except Exception:
                self._orig_dims[path] = (0, 0)
        # 切图不再先黑屏「解码中…」：优先用缓存的完整预览，其次用 320px 缩略图
        # 撑满画面做占位（模糊但瞬时），等解码完成再无缝换清晰图。
        self._image.setPixmap(QPixmap())
        self._image.setText("")
        self._image.adjustSize()
        cached = self._previews.get(path)
        if cached is not None and cached[0] == self._mtime_of(path):
            self._pixmap = cached[1]
            self._image.setPixmap(cached[1])
            self._apply_zoom()
            self._schedule_preload()
            return
        # token 只在「要走解码」的路径才递增：缓存命中直接 return，提前加
        # 反而制造语义噪音（测试断言命中不计数）。
        self._token += 1
        token = self._token
        ph_pm = self._placeholder_pm(path)
        if ph_pm is not None:
            self._pixmap = ph_pm
            self._image.setPixmap(ph_pm)
            self._apply_zoom()
        else:
            self._image.setText("解码中…")
            self._image.adjustSize()
        self._schedule_preload()
        # isRunning() 在线程刚 start 的 Starting 态会返回 False，连点翻页时会
        # 误判空闲 → 旧解码线程被 deleteLater 掉。统一用 not isFinished() 判忙。
        if self._loader is not None and not self._loader.isFinished():
            self._pending = (path, token)
            return
        self._pending = None
        self._start_loader(path, token)

    def _mtime_of(self, path) -> float:
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0.0

    def _placeholder_pm(self, path):
        """320px 磁盘缩略图（与图库网格同一份缓存，通常秒出）→ 放大做占位。"""
        from src.core.culling.thumb_cache import ThumbCache
        try:
            data = ThumbCache(size=320).get(path)
        except Exception:
            return None
        except Exception:
            return None
        if not data:
            return None
        pm = QPixmap()
        if not pm.loadFromData(data):
            return None
        return pm

    def _previews_put(self, path, pm):
        """完整预览 LRU（保留当前 ± 相邻共 ~4 张，内存约 70MB 上限）。"""
        try:
            self._previews.pop(path, None)
            self._previews[path] = (self._mtime_of(path), pm)
            while len(self._previews) > 4:
                self._previews.popitem(last=False)
        except OSError:
            pass

    def _schedule_preload(self):
        """后台预解码左右相邻各一张（一次派一张，完成后续派）：翻页直接命中 LRU，秒开。"""
        if len(self._paths) < 2:
            return
        if getattr(self, "_pre_loader", None) is not None and not self._pre_loader.isFinished():
            return
        targets = []
        for off in (1, -1):
            i = self._pos + off
            if 0 <= i < len(self._paths):
                p = self._paths[i]
                c = self._previews.get(p)
                if c is None or c[0] != self._mtime_of(p):
                    targets.append(p)
        if not targets:
            return
        path = targets[0]
        self._pre_path = path
        token = self._pre_token + 1
        self._pre_token = token
        worker = PreviewLoader(path, token, longest=self._preview_long, parent=self)
        self._pre_loader = worker
        worker.ready.connect(self._on_pre_ready)
        worker.finished.connect(lambda w=worker: self._on_pre_finished(w))
        worker.start()

    def _on_pre_ready(self, token, data):
        if token != self._pre_token:
            return
        path = getattr(self, "_pre_path", "")
        if not path:
            return
        pm = QPixmap()
        if pm.loadFromData(data):
            self._previews_put(path, pm)

    def _on_pre_finished(self, worker):
        worker.deleteLater()
        if self._pre_loader is worker:
            self._pre_loader = None
        # 还有没预解码完的相邻张（每次只派一张），接着派
        self._schedule_preload()

    def _fill_side(self, path):
        lines = [f"<b>{os.path.basename(path)}</b>"]
        # 统一走 photo_properties：文件名/路径单独放，其余含尺寸、文件大小、
        # 拍摄时间、修改时间、格式、器材参数（避免各处各写一份、口径不一）
        try:
            for k, v in photo_properties(path):
                if k in ("文件名", "路径"):
                    continue
                lines.append(f"{k}：{v}")
        except Exception:
            pass
        # AI 评分（读集中缓存，按 mtime 失效）
        try:
            from src.core.ai.score_cache import load_score
            from src.core.scoring.scorer import grade
            mtime = os.path.getmtime(path)
            data = load_score(path, mtime)
            if data and data.get("total") is not None:
                g = grade(float(data["total"]))
                lines.append(f"AI 评分：{round(float(data['total']), 1)} 分（{g}）")
                cat = data.get("category")
                if cat:
                    lines.append(f"题材：{cat}")
                rev = data.get("review")
                if rev:
                    lines.append(f"点评：{rev}")
        except Exception:
            pass
        lines.append("路径：" + path)
        self._side.setText("<br>".join(lines))

    def _start_loader(self, path, token):
        worker = PreviewLoader(path, token, longest=self._preview_long, parent=self)
        self._loader = worker
        worker.ready.connect(self._on_ready)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(lambda w=worker: self._on_finished(w))
        worker.start()

    def _on_finished(self, worker):
        if self._loader is worker:
            self._loader = None
            pending = self._pending
            self._pending = None
            worker.deleteLater()
            if pending:
                self._start_loader(*pending)
        else:
            worker.deleteLater()

    def _on_ready(self, token, data):
        if token != self._token:
            return
        pm = QPixmap()
        pm.loadFromData(data)
        if pm.isNull():
            self._image.setText("无法显示该图片")
            return
        old_pm = self._pixmap
        self._pixmap = pm
        self._image.setPixmap(pm)      # 画布只放原始预览；缩放全在绘制时完成
        self._apply_zoom()
        cur = self._current_path()     # 顺手进预览 LRU：下次翻回这张秒开
        if cur is not None:
            self._previews_put(cur, pm)

    def _on_failed(self, token, message):
        if token == self._token:
            self._image.setText(f"无法显示：{message}")

    # ---------------- 缩放 ----------------
    def eventFilter(self, obj, event):
        """滚动区（含 viewport）上的按键与滚轮统一转回对话框处理，
        否则 ←/→ 被滚动条吃掉、Ctrl+滚轮被 QScrollArea 截胡。
        注意：滚轮一律自己处理（Ctrl=缩放 / 无修饰=滚动条平移），
        不交给 QScrollArea——macOS 原生滚动带惯性动画，会吞掉鼠标、
        导致缩放/拖动时「画面还在动、且拖不动」。"""
        if obj in (self._scroll, self._scroll.viewport()):
            t = event.type()
            if t == event.Type.KeyPress:
                self.keyPressEvent(event)
                return True
            if t == event.Type.Wheel:
                if event.modifiers() & Qt.ControlModifier:
                    self.wheelEvent(event)
                else:
                    d = event.angleDelta()
                    # 图适配窗口时：水平滑动切换照片（小米手势）；放大时：平移
                    if not self._can_pan() and abs(d.x()) > abs(d.y()):
                        if not hasattr(self, "_swipe_accum"):
                            self._swipe_accum = 0
                        self._swipe_accum += d.x()
                        # 触控板单次水平 delta 较大（约 ±30~80），阈值 60
                        if self._swipe_accum <= -60:
                            self._go_next(); self._swipe_accum = 0
                        elif self._swipe_accum >= 60:
                            self._go_prev(); self._swipe_accum = 0
                    else:
                        hb = self._scroll.horizontalScrollBar()
                        vb = self._scroll.verticalScrollBar()
                        hb.setValue(hb.value() - d.x())
                        vb.setValue(vb.value() - d.y())
                return True
            # 左键拖拽平移：放大后用手拖动看不同区域（按滚动条移动）。
            # 注意：MouseButtonPress 必须 accept（return True），否则 QScrollArea
            # 仍会抢事件、拖拽与默认行为打架。
            if t == event.Type.MouseButtonPress and event.button() == Qt.LeftButton:
                self._press_pos = event.globalPosition().toPoint()
                if not self._can_pan():      # 图已适配窗口，无需平移 → 单击切换 UI
                    return super().eventFilter(obj, event)
                self._pan_start = event.globalPosition().toPoint()
                self._pan_sb = (self._scroll.horizontalScrollBar().value(),
                                self._scroll.verticalScrollBar().value())
                self._panning = True
                self._scroll.viewport().setCursor(Qt.ClosedHandCursor)
                return True
            if t == event.Type.MouseMove and self._panning:
                p = event.globalPosition().toPoint()
                dx = p.x() - self._pan_start.x()
                dy = p.y() - self._pan_start.y()
                self._scroll.horizontalScrollBar().setValue(self._pan_sb[0] - dx)
                self._scroll.verticalScrollBar().setValue(self._pan_sb[1] - dy)
                return True
            if t == event.Type.MouseButtonRelease and event.button() == Qt.LeftButton:
                was_panning = self._panning
                self._panning = False
                self._scroll.viewport().setCursor(
                    Qt.OpenHandCursor if self._can_pan() else Qt.ArrowCursor)
                # 单击（位移 < 6px）且不是平移结束 → 切换上下悬浮条
                if hasattr(self, "_press_pos"):
                    moved = (event.globalPosition().toPoint() - self._press_pos).manhattanLength()
                    if not was_panning or moved < 6:
                        self._toggle_ui()
                return True
            # 双击放大/还原（小米相册手势）
            if t == event.Type.MouseButtonDblClick and event.button() == Qt.LeftButton:
                self._dbl_click_zoom(event)
                return True
        return super().eventFilter(obj, event)

    def _dbl_click_zoom(self, event):
        """双击：适配窗口 ↔ 2× 放大（以双击位置为锚点，小米相册手势）。"""
        if self._pixmap is None:
            return
        if self._zoom <= 0:
            # 适配 → 放大到 2×（基于当前适配倍率 ×2）
            base = self._fit_scale()
            new = self._clamp_zoom(base * 2.0)
            self._anchor = (event.position(), base, new)
            self._zoom = new
            self._render_timer.start(0)
        else:
            # 已放大 → 回到适配
            self._zoom = 0.0
            self._apply_zoom()

    def _can_pan(self) -> bool:
        """当前图是否比视口大（需要/可以拖拽平移）。"""
        if self._pixmap is None:
            return False
        img = self._image.size()
        vp = self._scroll.viewport().size()
        return img.width() > vp.width() or img.height() > vp.height()

    def _apply_zoom(self):
        """缩放 = 纯几何（改 label 尺寸），零重渲染。

        画布（_ScaledImageLabel）里永远是那张原始预览 pixmap；显示尺寸由这里
        resize 决定，pixmap→显示尺寸的缩放发生在绘制时（只画可见视口）。
        旧实现每次缩放都 `scaled(SmoothTransformation)` 重渲染 2600→4096 +
        巨型控件失效重画 → 一次捏合几十步、每步都是重活 →「非常不跟手、卡顿」。

        _zoom 语义：相对**原始像素**（1:1 = 1.0），与占位图/完整预览的像素
        宽度无关——否则占位(320px)和完整预览(2600px)切换时同一 zoom 值会
        跳变，1:1 也算不准。原始尺寸未知时退回预览像素（旧语义）。
        """
        if self._pixmap is None:
            return
        pw = max(1, self._pixmap.width())
        ph = max(1, self._pixmap.height())
        path = self._current_path()
        ow, oh = (self._orig_dims.get(path) or (0, 0)) if path else (0, 0)
        if not ow:
            ow, oh = pw, ph
        if self._zoom <= 0:
            self._anchor = None
            # 适配窗口：预览等比塞进视口（纯算术求显示尺寸，不渲染）
            area = self._scroll.viewport().size() - QSize(12, 12)
            scale = min(area.width() / pw, area.height() / ph)
            self._image.resize(max(1, int(pw * scale)), max(1, int(ph * scale)))
        else:
            # 显示尺寸 = 原始像素 × 倍率（pixmap 始终只有那张预览，不爆内存）；
            # 显示宽高封顶「预览长边 × 最大倍率」（与旧实现 8.3 万像素宽一致），
            # 防止极端缩放把 QLabel 撑爆。
            cap = self._preview_long * self._ZOOM_MAX
            self._image.resize(max(1, min(int(ow * self._zoom), cap)),
                               max(1, min(int(oh * self._zoom), cap)))
        self._scroll.viewport().setCursor(
            Qt.OpenHandCursor if self._can_pan() else Qt.ArrowCursor)
        # 缩放后把滚动条拨到锚点：让光标下的内容点停在原位（避免「不跟手」）。
        # 渲染后滚动条范围已随图片 resize 刷新，此处定位才准确。
        if self._anchor is not None and not self._panning:
            pos, old, new = self._anchor
            r = new / old                       # 内容尺寸缩放比
            hb = self._scroll.horizontalScrollBar()
            vb = self._scroll.verticalScrollBar()
            cx = hb.value() + pos.x()            # 光标下的「旧内容坐标」
            cy = vb.value() + pos.y()
            hb.setValue(int(round(cx * r - pos.x())))
            vb.setValue(int(round(cy * r - pos.y())))
            self._anchor = None
        self._update_zoom_label()

    def _update_zoom_label(self):
        """顶部缩放指示：_zoom 即相对原图的倍率（1:1=100%）；适配态带「适配」前缀。"""
        try:
            path = self._current_path()
            ow = (self._orig_dims.get(path) or (0, 0))[0] if path else 0
            disp = self._image.width()
            if not (ow and disp):
                self._zoom_label.setText("适配")
                return
            pct = f"{disp / ow * 100:.0f}%"
            self._zoom_label.setText(f"适配 · {pct}" if self._zoom <= 0 else pct)
        except RuntimeError:
            pass

    def _show_fit(self):
        self._zoom = 0.0
        self._apply_zoom()

    def _show_100(self):
        """按原图 100% 显示（相对「摆正后」的原始像素，看锐度用）。

        _zoom 现在以原始像素为基准（1:1 = 1.0），与占位图/完整预览的像素
        宽度无关——占位只有 320px，按它算会放大好几倍。
        """
        self._zoom = self._clamp_zoom(1.0)
        self._apply_zoom()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_zoom()

    _ZOOM_MIN, _ZOOM_MAX = 0.1, 32.0    # 下限防缩没；上限给足深放大（显示尺寸纯几何，pixmap 恒为一张预览，不爆内存）
    _ZOOM_PER_NOTCH = 1.07              # 每「一格」滚轮（delta=120）的比例变化（值越小越慢、越细腻）

    @classmethod
    def _clamp_zoom(cls, z: float) -> float:
        return max(cls._ZOOM_MIN, min(cls._ZOOM_MAX, z))

    def _fit_scale(self) -> float:
        """「适配窗口」对应的等效倍率（相对**原始像素**：1:1 = 1.0）。

        打开大图时 _zoom=0 表示适配模式；从适配进入缩放时第一档必须以该
        倍率为基准——否则会从「适配大小」直接跳到 1.0×预览，大图上
        第一滚就「一下放得特别大」（用户实测 bug）。
        原始尺寸未知（如单测手工塞 pixmap）时退回预览像素，保持旧语义。
        """
        path = self._current_path()
        ow, oh = (self._orig_dims.get(path) or (0, 0)) if path else (0, 0)
        if (not ow or self._pixmap is None):
            if self._pixmap is None:
                return 1.0
            ow, oh = self._pixmap.width(), self._pixmap.height()
        area = self._scroll.viewport().size() - QSize(12, 12)
        if area.width() <= 0 or area.height() <= 0 or not ow:
            return 1.0
        return max(1e-3, min(area.width() / ow, area.height() / oh))

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                # 按**滚动量**换算，而不是「每个事件固定 ±0.15」：
                # 触控板一次滑动会连发几十个 wheelEvent（每个 delta 很小），
                # 旧写法每个事件都加 0.15 → 滚一点就放得特别大。
                # 这里以 120 = 一格、用乘性步长 → 鼠标与触控板手感一致，
                # 且缩放手感与当前倍率无关（大倍率时不会变得拖沓）。
                # 适配模式（_zoom<=0）下第一档从「当前适配倍率」起步，
                # 而不是跳到 1.0×预览——否则第一滚就从适配大小猛跳一大截。
                old = self._zoom if self._zoom and self._zoom > 0 else self._fit_scale()
                new = self._clamp_zoom(
                    old * (self._ZOOM_PER_NOTCH ** (delta / 120.0)))
                if new != old:
                    # 以**光标为锚点**缩放：否则图绕中心放大，指针下的内容会
                    # 滑走 → 手感「不跟手」。先记下锚点（光标位置 + 新旧倍率），
                    # 等真正重渲染后再把滚动条拨到「同一内容点仍停在光标下」。
                    self._anchor = (event.position(), old, new)
                    self._zoom = new
                    # 关键：渲染解耦——只更新 zoom，合并到下一帧一次性重绘，
                    # 避免一次捏合连发几十次重渲染把主线程堵死（→ 停手后还在动）。
                    self._render_timer.start(0)
            event.accept()
            return
        super().wheelEvent(event)

    # ---------------- 列表维护 ----------------
    def remove_path(self, path):
        """文件已被移出：从浏览列表摘除并跳到相邻一张；空了就关。"""
        self._previews.pop(path, None)     # 预览缓存同步清理
        if path not in self._paths:
            return
        idx = self._paths.index(path)
        self._paths.remove(path)
        if not self._paths:
            self.close()
            return
        if self._pos >= len(self._paths):
            self._pos = len(self._paths) - 1
        elif idx <= self._pos and self._pos > 0:
            self._pos -= 1
        self._show_current()

    # ---------------- 导航 ----------------
    def _go_next(self):
        if self._pos < len(self._paths) - 1:
            self._pos += 1
            self._show_current()

    def _go_prev(self):
        if self._pos > 0:
            self._pos -= 1
            self._show_current()

    def _update_nav_buttons(self):
        self._prev_btn.setEnabled(self._pos > 0)
        self._next_btn.setEnabled(self._pos < len(self._paths) - 1)

    def _request_rotate(self, clockwise: bool):
        path = self._current_path()
        if path is not None:
            self.rotate_requested.emit(path, clockwise)

    def _request_delete(self):
        """请求删除当前张的原文件（交回 GalleryPage 二次确认 + 移入废纸篓）。"""
        path = self._current_path()
        if path is not None:
            self.delete_requested.emit(path)

    # ---------------- 快捷键 ----------------
    def keyPressEvent(self, event):
        key = event.key()
        path = self._current_path()
        if key == Qt.Key_Escape or key == Qt.Key_Space:  # 空格开关预览 = macOS Quick Look 惯例
            self.close()
            return
        if key == Qt.Key_Right:
            self._go_next()
            return
        if key == Qt.Key_Left:
            self._go_prev()
            return
        if key in (Qt.Key_Plus, Qt.Key_Equal):
            # 与滚轮统一为「乘性」缩放：按一次 = 放大 25%
            # 适配模式下同样从「当前适配倍率」起步（否则一按就跳到 1.25×预览）
            base = self._zoom if self._zoom and self._zoom > 0 else self._fit_scale()
            self._zoom = self._clamp_zoom(base * 1.25)
            self._apply_zoom()
            return
        if key == Qt.Key_Minus:
            base = self._zoom if self._zoom and self._zoom > 0 else self._fit_scale()
            self._zoom = self._clamp_zoom(base / 1.25)
            self._apply_zoom()
            return
        if key == Qt.Key_F and path is not None:
            on = not self._favorites.get(path)
            self._favorites[path] = on
            self.favorite_toggled.emit(path, on)
            # 只更新收藏按钮，不重新解码图片（避免闪烁卡顿）
            self._update_fav_btn()
            return
        # 色标快捷：Shift+1..Shift+6 → _COLOR_ORDER（红/橙/黄/绿/蓝/紫）。
        # 必须放在「普通数字评星」之前：Shift+数字时 key 仍是 Key_1..Key_6，
        # 若先走评星分支会被误判成打分。再按同色 = 切换清除。
        if (event.modifiers() & Qt.ShiftModifier) and Qt.Key_1 <= key <= Qt.Key_6:
            idx = int(key) - int(Qt.Key_1)
            if 0 <= idx < len(_COLOR_ORDER):
                self._set_color(_COLOR_ORDER[idx])
                return
        if path is not None and key in (Qt.Key_1, Qt.Key_2, Qt.Key_3, Qt.Key_4, Qt.Key_5):
            self._request_rating(int(key) - int(Qt.Key_0))
            return
        if path is not None and key == Qt.Key_0:
            self._request_rating(0)
            return
        # ⌘⌫（macOS 删除手势）= 删除原文件到废纸篓，须放在「X/Delete 移出」之前判断，
        # 否则会被下面的 move-out 分支先吃掉。Shift+Delete 也支持（Windows 习惯）。
        if path is not None and (
                (key == Qt.Key_Backspace and event.modifiers() & Qt.ControlModifier)
                or (key == Qt.Key_Delete and event.modifiers() & Qt.ShiftModifier)):
            self.delete_requested.emit(path)
            return
        if key in (Qt.Key_X, Qt.Key_Delete, Qt.Key_Backspace) and path is not None:
            self.discarded.emit(path)
            return
        if key == Qt.Key_Home:
            self._pos = 0
            self._show_current()
            return
        if key == Qt.Key_End:
            self._pos = len(self._paths) - 1
            self._show_current()
            return
        if key == Qt.Key_C and (event.modifiers() & Qt.ControlModifier):
            self._copy_current()
            return
        if key == Qt.Key_I:
            self._side.setVisible(not self._side.isVisible())
            return
        if key == Qt.Key_P and path is not None:
            self._show_props()
            return
        if key == Qt.Key_R and path is not None:
            self.rotate_requested.emit(path, True)
            return
        if key == Qt.Key_L and path is not None:
            self.rotate_requested.emit(path, False)
            return
        if path is not None and key == Qt.Key_BracketLeft:
            self._set_flag("pick")
            return
        if path is not None and key == Qt.Key_BracketRight:
            self._set_flag("reject")
            return
        super().keyPressEvent(event)

    def _show_props(self):
        """查看当前照片的完整属性（模态）。"""
        path = self._current_path()
        if not path:
            return
        from src.app.widgets.photo_properties_dialog import PhotoPropertiesDialog
        PhotoPropertiesDialog([path], self).exec()

    def closeEvent(self, event):
        self._pending = None
        # 先移除事件过滤器，避免 C++ 对象删除后回调崩溃
        try:
            self._scroll.removeEventFilter(self)
            self._scroll.viewport().removeEventFilter(self)
        except RuntimeError:
            pass
        # 停止缩略图条后台加载
        try:
            loader = self._strip_loader
            if loader is not None and not loader.isFinished():
                loader.stop()
                loader.wait(3000)
        except RuntimeError:
            self._strip_loader = None
        # 相邻照片预解码线程（PreviewLoader 无 stop 标志，等它自然跑完）
        try:
            pre = getattr(self, "_pre_loader", None)
            if pre is not None and not pre.isFinished():
                pre.wait(3000)
        except RuntimeError:
            self._pre_loader = None
        # 旋转重建时换下来的旧加载线程：退不干净的等到位，防 QThread 销毁崩溃
        try:
            stale = [l for l in getattr(self, "_old_strip_loaders", [])]
            self._old_strip_loaders = []
            for old in stale:
                if not old.isFinished():
                    old.stop()
                    old.wait(3000)
        except RuntimeError:
            self._old_strip_loaders = []
        if self._loader is not None and not self._loader.isFinished():
            self._image.setText("正在结束预览…")
            if not self._loader.wait(10000):
                event.ignore()
                return
        event.accept()


class GalleryPage(QWidget):
    """图库页：文件夹 → 大缩略图网格 → 大图预览（收藏/移出轻操作）。"""

    def __init__(self):
        super().__init__()
        self._settings = SettingsManager()
        self._cache = ThumbCache(size=320)
        self._root = ""
        self._paths = []
        self._token = 0
        self._thumb_loader = None
        self._thumb_pending = None
        self._thumbs = {}
        self._thumb_visible = []    # 本批次缩略图加载的可见列表快照
        self._moved = []            # [(src, dst)] 本次会话移出记录，用于撤销
        self._score_map = {}        # path -> (total, grade) | None，按 mtime 失效
        self._shoot = {}            # path -> 拍摄时间串（EXIF），按 mtime 失效
        self._shoot_worker = None
        self._shoot_token = 0
        self._scan_worker = None      # 后台目录扫描
        self._scan_token = 0
        self._pending_folder = ""
        self._thumb_size = self._settings.get_gallery_thumb_size()   # 缩略图边长 px
        self._layout_mode = self._settings.get_gallery_layout()      # 浏览布局
        self._cat_map = {}            # path -> AI 类别（随评分缓存读出）
        self._gps = {}                # path -> (lat, lon) | ""（确认无定位）
        self._gps_worker = None
        self._gps_token = 0
        self._faces = {}              # path -> 人脸数（-1 = 判定不了）
        self._faces_worker = None
        self._faces_token = 0
        self._people = []             # [{"paths": [...], "cover": path, "count": n}]（同一人分组）
        self._people_paths = []       # 人物视图当前基于哪些照片（改名字后重画要用）
        self._people_worker = None
        self._people_token = 0
        self._book_mode = "albums"    # 相册簿列表当前装的是「册」还是「人物」
        self._back_to_people = False  # 返回按钮该回哪个列表
        self._tag_worker = None
        self._tag_token = 0
        # 相册（自己的图库）：常看的文件夹合并显示，重开自动恢复
        self.setAcceptDrops(True)          # 允许把文件夹直接拖进相册簿
        self._album_mode = False
        self._album_queue = []
        self._album_current = ""
        self._virtual_current = ""   # 当前正在看的自建相册名（不在自建册里就是空）
        self._book_items = {}      # 目录 -> 该册的照片列表
        self._build_ui()
        # 有相册就直接打开 ——「不用每次都选择文件夹，关掉再开还在」
        if self._album_dirs():
            QTimer.singleShot(0, self.open_album)

    # ---------------- UI ----------------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        row_path = QHBoxLayout()
        row_path.setSpacing(8)
        row_path.addWidget(QLabel("文件夹"))
        self._dir_edit = DragDirLineEdit()
        self._dir_edit.setPlaceholderText("把照片文件夹拖到这里，或点「选择」")
        row_path.addWidget(self._dir_edit, 1)
        self._recent = QComboBox()
        self._recent.addItem("最近…", "")
        for d in self._settings.get_recent_gallery_dirs():
            if os.path.isdir(d):
                self._recent.addItem(os.path.basename(d) or d, d)
        self._recent.activated.connect(self._on_recent)
        row_path.addWidget(self._recent)
        # 相册：记住常看的几个文件夹，重开自动加载（不必每次选目录）
        self._album = QComboBox()
        self._album.setToolTip(
            "相册（自己的图库）：把常看的照片文件夹加进来，之后打开就自动显示，\n"
            "关掉软件再打开也还在。选「管理相册…」可添加/移除。")
        self._album.activated.connect(self._on_album_pick)
        self._reload_album_combo()      # 初始填「相册」占位项（无相册时不是空白框）
        row_path.addWidget(self._album)
        btn_album = QPushButton("管理相册…")
        btn_album.clicked.connect(self._manage_albums)
        row_path.addWidget(btn_album)
        btn_dir = QPushButton("选择")
        btn_dir.clicked.connect(self._choose_dir)
        row_path.addWidget(btn_dir)
        self._open_btn = QPushButton("打开")
        self._open_btn.setObjectName("primaryBtn")
        self._open_btn.clicked.connect(self._open_folder)
        row_path.addWidget(self._open_btn)
        root.addLayout(row_path)

        # 动作行：「对比 / AI 打标签」回答的是「对照片做什么」，
        # 与下面那行的「看什么」不是一类；2026-10-08 按他的要求挪到「看什么」行**上面**。
        # 流式布局自动换行、不裁切（固定 QHBoxLayout 在窄窗口会把控件压扁）。
        row_act = FlowLayout(h_spacing=8, v_spacing=6)
        self._compare_btn = QPushButton("对比")
        self._compare_btn.setToolTip("选中 2-4 张照片后并排对比")
        self._compare_btn.clicked.connect(self._open_side_by_side)
        row_act.addWidget(self._compare_btn)
        self._tag_btn = QPushButton("AI 打标签")
        self._tag_btn.setToolTip("用视觉模型给没打过的照片补语义标签（每张 1 次调用，"
                                 "结果永久缓存；后台执行可中途停止）")
        self._tag_btn.clicked.connect(self._start_tagging)
        row_act.addWidget(self._tag_btn)
        self._export_btn = QPushButton("导出收藏…")
        self._export_btn.setToolTip(
            "把所有 ★ 收藏的照片真正复制到文件夹（原图或手机尺寸），原文件不动。\n"
            "这是给手机/微信传图用的：导出的是真文件，不是虚拟相册标记。")
        self._export_btn.clicked.connect(self._export_favorites)
        row_act.addWidget(self._export_btn)
        root.addWidget(make_flow_host(row_act))

        # 视图状态行：筛选/分类/标签/排序/布局/缩略图 —— 都是「看什么」
        row_view = FlowLayout(h_spacing=8, v_spacing=6)
        self._filter = QComboBox()
        self._filter.addItem("全部", FILTER_ALL)
        self._filter.addItem("收藏 ★", FILTER_FAV)
        self._filter.addItem("已评分", FILTER_SCORED)
        self._filter.addItem("★★★ 及以上", FILTER_STARS3)
        self._filter.addItem("精选 pick ✓", FILTER_PICK)
        self._filter.addItem("淘汰 reject ✕", FILTER_REJECT)
        self._filter.addItem("已导出", FILTER_EXPORTED)
        self._filter.addItem("单人", FILTER_SOLO)
        self._filter.addItem("合影 2+", FILTER_GROUP)
        self._filter.addItem("疑似闭眼（复核）", FILTER_EYES_CLOSED)
        self._filter.currentIndexChanged.connect(self._rebuild_grid)
        # 切到按人脸数的筛选时，按需在后台补齐人脸数（Vision，先吃缓存）
        self._filter.currentIndexChanged.connect(self._on_filter_changed)
        row_view.addWidget(flow_pair("筛选", self._filter))
        self._cat_filter = QComboBox()
        self._cat_filter.addItem("全部", "")
        from src.core.gallery_meta import CATEGORY_KEYS
        for c in CATEGORY_KEYS:
            self._cat_filter.addItem(c, c)
        self._cat_filter.addItem("有定位", CAT_GPS)
        self._cat_filter.setToolTip(
            "智能相册：人像/风景等来自 AI 评分结果；「有定位」读取照片 EXIF 中的 GPS"
            "（RAW 多数不含定位）。选「有定位」会后台扫描一次。")
        self._cat_filter.currentIndexChanged.connect(self._on_cat_changed)
        row_view.addWidget(flow_pair("分类", self._cat_filter))
        self._tag_filter = QComboBox()
        self._refresh_tag_combo()
        self._tag_filter.currentIndexChanged.connect(self._rebuild_grid)
        row_view.addWidget(flow_pair("标签", self._tag_filter))
        self._sort = QComboBox()
        self._sort.addItem("名称", SORT_NAME)
        self._sort.addItem("拍摄时间（新→旧）", SORT_SHOT)
        self._sort.addItem("文件时间（新→旧）", SORT_TIME)
        self._sort.addItem("评分（高→低）", SORT_SCORE)
        self._sort.addItem("收藏优先", SORT_FAV)
        self._sort.addItem("星级（高→低）", SORT_STARS)
        self._sort.setToolTip("「拍摄时间」读的是照片 EXIF 里的拍摄时刻，与拷贝/编辑时间无关")
        self._sort.blockSignals(True)
        self._sort.setCurrentIndex(max(0, self._sort.findData(self._settings.get_gallery_sort())))
        self._sort.blockSignals(False)
        self._sort.currentIndexChanged.connect(self._on_sort_changed)
        row_view.addWidget(flow_pair("排序", self._sort))
        self._layout_combo = QComboBox()
        self._layout_combo.addItem("网格", LAYOUT_GRID)
        self._layout_combo.addItem("瀑布流", LAYOUT_WATERFALL)
        self._layout_combo.addItem("卡片", LAYOUT_CARD)
        self._layout_combo.setToolTip(
            "网格：方格+文件名+日期分组（整理用）；瀑布流：按宽高比多列排布，沉浸看片；"
            "卡片：网格基础上加拍摄时刻信息带")
        self._layout_combo.blockSignals(True)
        self._layout_combo.setCurrentIndex(max(0, self._layout_combo.findData(self._layout_mode)))
        self._layout_combo.blockSignals(False)
        self._layout_combo.currentIndexChanged.connect(self._on_layout_changed)
        row_view.addWidget(flow_pair("布局", self._layout_combo))
        self._thumb_minus = QPushButton()
        self._thumb_minus.setFixedSize(34, 30)
        self._thumb_minus.setIcon(self._bar_icon(minus=False))
        self._thumb_minus.setIconSize(QSize(16, 16))
        self._thumb_minus.setToolTip("缩小缩略图（-20px）")
        self._thumb_minus.clicked.connect(lambda: self._bump_thumb_size(-20))
        self._thumb_size_label = QLabel(str(self._thumb_size))
        self._thumb_size_label.setFixedWidth(34)
        self._thumb_size_label.setAlignment(Qt.AlignCenter)
        self._thumb_plus = QPushButton()
        self._thumb_plus.setFixedSize(34, 30)
        self._thumb_plus.setIcon(self._bar_icon(minus=False, cross=True))
        self._thumb_plus.setIconSize(QSize(16, 16))
        self._thumb_plus.setToolTip("放大缩略图（+20px）")
        self._thumb_plus.clicked.connect(lambda: self._bump_thumb_size(20))
        row_view.addWidget(flow_pair("缩略图", self._thumb_minus,
                                      self._thumb_size_label, self._thumb_plus))
        root.addWidget(make_flow_host(row_view))

        self._progress = QProgressBar()
        self._progress.setVisible(False)
        root.addWidget(self._progress)

        self._grid = _GalleryGrid()
        self._grid.setObjectName("galleryGrid")   # 小米相册式照片墙：QSS 里去掉 item padding/margin
        self._grid.setViewMode(QListWidget.IconMode)
        self._grid.setIconSize(self._icon_canvas())
        # 不设全局 gridSize：日期分组头要独占一整行（宽度=视口），
        # 照片的格子由各自 sizeHint(GGRID) 决定，布局效果不变
        self._grid.setResizeMode(QListWidget.Adjust)
        self._grid.setMovement(QListWidget.Static)
        self._grid.setWrapping(True)
        self._grid.setSpacing(1)   # 小米相册式紧凑照片墙：1px 间隙
        # 性能：批量 addItem 时一次性布局到位，避免默认每 100 个重排一次。
        # 注意：**不能开 setUniformItemSizes**——网格里有「日期分组头」
        # （sizeHint 是整行宽 34 高，与照片格不同），开了会让 Qt 按照片格
        # 尺寸渲染分组头，日期时间戳跟着格子走（1.33.0 回归教训）。
        self._grid.setBatchSize(1000)
        # 响应式排版：放不下自动换行，绝不出横向滚动
        from PySide6.QtWidgets import QFrame
        self._grid.setFrameShape(QFrame.NoFrame)   # 去掉自带 4px 边框余量
        self._grid.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._grid.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._grid.setTextElideMode(Qt.ElideRight)
        self._grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self._grid.customContextMenuRequested.connect(self._context_menu)
        self._grid.itemDoubleClicked.connect(lambda _it: self._open_viewer())
        # 浏览布局容器：第 0 页网格/卡片（QListWidget，日期分组），第 1 页瀑布流（自绘）
        self._stack = QStackedWidget()
        self._stack.addWidget(self._grid)
        self._wf = WaterfallView()
        self._wf.open_requested.connect(lambda p: self._open_viewer(path=p))
        self._wf.context_requested.connect(self._show_menu)
        self._wf.selection_changed.connect(self._rebuild_grid_status)
        self._stack.addWidget(self._wf)
        # 相册簿：像手机相册那样，**一个文件夹一本册**（封面 + 名称 + 张数），
        # 点进去才看里面的照片—— 不要把所有照片平铺在一页。
        self._book = QListWidget()
        self._book.setViewMode(QListWidget.IconMode)
        self._book.setResizeMode(QListWidget.Adjust)
        self._book.setIconSize(QSize(150, 150))
        self._book.setMovement(QListWidget.Static)
        self._book.setSpacing(10)
        self._book.setWordWrap(True)
        self._book.setSelectionMode(QAbstractItemView.SingleSelection)
        self._book.setTextElideMode(Qt.ElideMiddle)
        self._book.itemDoubleClicked.connect(self._on_album_book_open)
        # 右键：重命名 / 置顶 / 上移下移 / 恢复自动封面 / 在访达中显示 / 从相册簿移除
        self._book.setContextMenuPolicy(Qt.CustomContextMenu)
        self._book.customContextMenuRequested.connect(self._book_menu)
        book_wrap = QWidget()
        bw = QVBoxLayout(book_wrap)
        bw.setContentsMargins(0, 0, 0, 0)
        # 智能分类入口（手机相册第一屏那一排）：跨相册看某一类
        smart_row = QHBoxLayout()
        smart_row.setSpacing(8)
        self._smart_btns = {}
        for _label, _key, _tip in self.SMART_FILTERS:
            b = QPushButton(_label)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(_tip)
            b.clicked.connect(lambda _=False, k=_key: self._smart_open(k))
            self._smart_btns[_key] = b
            smart_row.addWidget(b)
        smart_row.addStretch(1)
        bw.addLayout(smart_row)
        top = QHBoxLayout()
        top.addWidget(QLabel("相册簿（可把文件夹直接拖进来）"))
        btn_new_album = QPushButton("新建相册")
        btn_new_album.setToolTip("自己挑照片组一本册：跨文件夹挑，不动磁盘上的文件")
        btn_new_album.clicked.connect(self._new_virtual_album)
        top.addWidget(btn_new_album)
        top.addStretch(1)
        top.addWidget(QLabel("封面"))
        self._cover_combo = QComboBox()
        for label, key in self.COVER_MODES:
            self._cover_combo.addItem(label, key)
        self._cover_combo.setToolTip("相册封面用哪张：最新修改 / 最新拍摄 / 评分最高")
        self._cover_combo.currentIndexChanged.connect(self._on_cover_mode_changed)
        top.addWidget(self._cover_combo)
        bw.addLayout(top)
        bw.addWidget(self._book, 1)
        self._book_wrap = book_wrap
        self._stack.addWidget(book_wrap)
        self._stack.setCurrentIndex(1 if self._layout_mode == LAYOUT_WATERFALL else 0)
        root.addWidget(self._stack, 1)

        # 相册簿里的「返回相册簿」按钮（进入某个相册后才出现）
        self._back_book_btn = QPushButton("‹ 返回相册簿")
        self._back_book_btn.setVisible(False)
        self._back_book_btn.clicked.connect(self._back_from_book_view)
        row_path.insertWidget(0, self._back_book_btn)
        # ⌘I / Ctrl+I：查看所选照片属性（与 macOS「显示简介」一致的手感）
        sc_props = QShortcut(QKeySequence("Ctrl+I"), self)
        sc_props.setContext(Qt.WidgetWithChildrenShortcut)
        sc_props.activated.connect(lambda: self._show_properties())
        # ⌘⌫ / Shift+Delete：删除**当前选中**（多选即批量）。与大图内保持同一手势；
        # 仍要走废纸篓 + 二次确认（确认框会写明张数），不会一按就删。
        for seq in ("Ctrl+Backspace", "Shift+Delete"):
            sc_del = QShortcut(QKeySequence(seq), self)
            sc_del.setContext(Qt.WidgetWithChildrenShortcut)
            sc_del.activated.connect(self._delete_selection)

        bottom = QHBoxLayout()
        self._status = QLabel("选择一个文件夹开始浏览")
        self._status.setObjectName("pageSub")
        bottom.addWidget(self._status, 1)
        self._undo_btn = QPushButton("撤销移出")
        self._undo_btn.setEnabled(False)
        self._undo_btn.clicked.connect(self._undo_move)
        bottom.addWidget(self._undo_btn)
        root.addLayout(bottom)

        # 默认目录：上次浏览的 > 上次输出的 > 图片库
        for d in (self._settings.get_gallery_dir(),
                  self._settings.get_output_dir(),
                  os.path.expanduser("~/Pictures")):
            if d and os.path.isdir(d):
                self._dir_edit.setText(d)
                break

        # 打开软件自动载入上一次打开的文件夹（可在设置里关）；目录已失效
        # （如 SD 卡未插）则跳过，输入框回落到上面找得到的候选，等用户手动选。
        if self._settings.get_gallery_auto_open():
            _last = self._settings.get_gallery_dir()
            if _last and os.path.isdir(_last):
                self._dir_edit.setText(_last)
                QTimer.singleShot(0, self._open_folder)

    # ---------------- 打开文件夹 ----------------
    def _choose_dir(self):
        start = self._dir_edit.text().strip() or os.path.expanduser("~/Pictures")
        d = pick_directory(self, "选择要浏览的文件夹", start)
        if d:
            self._dir_edit.setText(d)
            self._open_folder()

    # ---------------- 相册（自己的图库）----------------
    # ---- 拖文件夹到相册簿 ----
    def dragEnterEvent(self, event):
        if self._dropped_dirs(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        got = self._dropped_dirs(event.mimeData())
        if got:
            self._add_album_dirs(got)
            event.acceptProposedAction()

    @staticmethod
    def _dropped_dirs(mime) -> list:
        out = []
        for url in mime.urls():
            p = url.toLocalFile()
            if p and os.path.isdir(p):
                out.append(p)
        return out

    def _add_album_dirs(self, dirs):
        """把拖进来的文件夹加进相册簿（只记路径，不复制任何文件）。"""
        known = set(self._settings.get_album_dirs())
        fresh = [d for d in (dirs or []) if d not in known]
        if not fresh:
            self._status.setText("这些文件夹已经在相册簿里了")
            return 0
        self._settings.set_album_dirs(list(known) + fresh)
        self._reload_album_combo()
        self.open_album()
        self._status.setText(f"已加入 {len(fresh)} 个文件夹到相册簿，正在统计…")
        return len(fresh)

    def _album_dirs(self):
        """只保留还存在的目录（外接盘/桌面没挂时自动消失）。"""
        dirs = [d for d in self._settings.get_album_dirs() if os.path.isdir(d)]
        return dirs

    def _album_meta(self) -> dict:
        """相册簿每册的元数据（显示别名 / 置顶 / 手动封面）。"""
        return self._settings.get_album_meta()

    def _album_name(self, d: str) -> str:
        """相册显示名：改过名就用别名，否则用文件夹名。"""
        alias = (self._album_meta().get(d) or {}).get("alias") or ""
        return alias or os.path.basename(d.rstrip(os.sep)) or d

    def _ordered_albums(self, albums: list) -> list:
        """置顶的排前面；同组内保持用户在相册簿里的顺序。"""
        meta = self._album_meta()
        pinned = [d for d in albums if (meta.get(d) or {}).get("pinned")]
        return pinned + [d for d in albums if d not in pinned]

    def _reload_album_combo(self, current=""):
        self._album.blockSignals(True)
        self._album.clear()
        self._album.addItem("相册", "__album__")
        for d in self._ordered_albums(self._album_dirs()):
            self._album.addItem(self._album_name(d), d)
        if current:
            i = self._album.findData(current)
            if i >= 0:
                self._album.setCurrentIndex(i)
        self._album.blockSignals(False)

    def _on_album_pick(self, idx):
        data = self._album.itemData(idx) if idx >= 0 else ""
        if data == "__album__":
            self.open_album()
        elif data:
            self._dir_edit.setText(data)
            self._open_folder()

    def _manage_albums(self):
        """打开「管理相册」窗口。构建与 exec 分开：构建部分可被测试直接调用。"""
        self._album_dialog().exec()

    def _album_dialog(self):
        """构建「管理相册」对话框：添加当前文件夹 / 移除选中项（**只改相册清单，不动任何文件**）。"""
        dirs = self._album_dirs()
        box = QDialog(self)
        box.setWindowTitle("管理相册")
        box.resize(560, 380)
        lay = QVBoxLayout(box)
        lay.addWidget(QLabel("相册里的文件夹（重开软件自动加载）："))
        lst = QListWidget()
        lst.addItems([os.path.basename(d) or d for d in dirs])
        for i, d in enumerate(dirs):
            lst.item(i).setToolTip(d)
        lay.addWidget(lst, 1)
        row = QHBoxLayout()
        b_add_cur = QPushButton("把当前文件夹加入")
        b_add_pick = QPushButton("选择文件夹…")
        b_rm = QPushButton("移除选中")
        row.addWidget(b_add_cur)
        row.addWidget(b_add_pick)
        row.addWidget(b_rm)
        row.addStretch(1)
        b_close = QPushButton("完成")
        b_close.clicked.connect(box.accept)
        row.addWidget(b_close)
        lay.addLayout(row)

        def _commit(new_dirs):
            self._settings.set_album_dirs(new_dirs)
            self._reload_album_combo()

        def _add(d):
            if not d:
                return
            if d in dirs:
                QMessageBox.information(box, "管理相册", "这个文件夹已在相册里。")
                return
            dirs.append(d)
            _commit(dirs)
            lst.addItem(os.path.basename(d) or d)

        def _add_current():
            d = self._dir_edit.text().strip()
            if not d or not os.path.isdir(d):
                QMessageBox.information(box, "管理相册",
                                        "先在上面选一个已打开的照片文件夹，或用「选择文件夹…」。")
                return
            _add(d)

        def _pick():
            d = pick_directory(box, "选择要加入相册的文件夹",
                               self._dir_edit.text().strip() or os.path.expanduser("~/Pictures"))
            _add(d)

        def _remove():
            row_sel = lst.currentRow()
            if 0 <= row_sel < len(dirs):
                dirs.pop(row_sel)
                _commit(dirs)
                lst.takeItem(row_sel)

        b_add_cur.clicked.connect(_add_current)
        b_add_pick.clicked.connect(_pick)
        b_rm.clicked.connect(_remove)
        return box

    def open_album(self):
        """打开**相册簿**（一个文件夹一本册），不是把所有照片平铺在一页。

        每个相册 = 一个文件夹，显示封面（该文件夹最新的一张）+ 名称 + 张数；
        双击才进入该相册的照片网格。这才是手机相册的样子。
        """
        dirs = self._album_dirs()
        if not dirs and not virtual_albums.names():
            QMessageBox.information(
                self, "相册簿",
                "相册簿还是空的。点「管理相册」，把常看的照片文件夹加进来；\n"
                "或者点「新建相册」，自己挑照片组一本册（不用先建文件夹）。")
            self._reload_album_combo()
            return
        self._stop_scan_worker()
        self._scan_token += 1
        self._album_mode = True
        self._album_queue = list(dirs)
        self._book_items = {}          # dir -> [paths]
        self._book_cover = {}          # dir -> 封面图路径
        self._gps = {}
        self._faces = {}
        self._cat_map = {}
        self._refresh_tag_combo()
        self._open_btn.setEnabled(False)
        self._scan_next_album_dir()

    def show_album_book(self):
        """已扫完：把每个文件夹渲染成一本相册，再并列渲染自建相册。"""
        self._open_btn.setEnabled(True)
        self._album_queue = []
        self._back_book_btn.setVisible(False)
        self._back_book_btn.setText("‹ 返回相册簿")
        self._virtual_current = ""
        self._book_mode = "albums"
        self._back_to_people = False
        self._book.clear()
        v_albums = self._ordered_virtual(virtual_albums.list_albums())
        v_paths = {e["name"]: virtual_albums.existing_paths(e["name"]) for e in v_albums}
        if not self._book_items and not v_albums:
            self._book.addItem(QListWidgetItem("相册簿还是空的 —— 把文件夹拖进来"))
            self._refresh_smart_row([])
            self._stack.setCurrentWidget(self._book_wrap)
            self._status.setText("相册簿是空的")
            return
        from PySide6.QtGui import QIcon, QPixmap
        covers = []          # 与 _book 相册 item 顺序一一对应的封面路径

        # 「全部照片」= 胶片视图：各册合并去重后按时间倒序浏览
        # （手机相册第一屏就是它；下面才是「一个文件夹一本册」）
        # 只有一本相册时不显示 —— 它和那本册内容完全一样，纯冗余（截图为证）
        all_paths = self._all_book_paths()
        self._refresh_smart_row(all_paths)
        albums = self._ordered_albums(
            [d for d in self._album_dirs() if self._book_items.get(d)])
        if all_paths and len(albums) > 1:
            it = QListWidgetItem(f"全部照片\n{len(all_paths)} 张")
            it.setData(Qt.UserRole, "__all__")
            it.setToolTip("各相册合并后按时间倒序浏览（胶片视图）")
            self._book.addItem(it)
            covers.append(self._pick_cover(all_paths))
        for d in albums:
            paths = self._book_items.get(d)
            name = self._album_name(d)
            n = len(paths)
            pinned = (self._album_meta().get(d) or {}).get("pinned")
            item = QListWidgetItem(("📌 " if pinned else "") + f"{name}\n{n} 张")
            item.setData(Qt.UserRole, d)
            item.setToolTip(f"{name}\n{d}\n{n} 张照片（右键：重命名 / 置顶 / 移除）")
            cover = self._pick_cover(paths, d)
            item.setData(Qt.UserRole + 1, cover)
            self._book.addItem(item)
            covers.append(cover)
        for e in v_albums:
            name = e["name"]
            paths = v_paths[name]
            item = QListWidgetItem(("📌 " if e["pinned"] else "")
                                   + f"{name}\n{len(paths)} 张 · 自建")
            item.setData(Qt.UserRole, ("v", name))
            item.setToolTip(f"{name}（自建相册：跨文件夹挑出来的照片，不动磁盘文件）\n"
                            f"{len(paths)} 张（右键：重命名 / 置顶 / 删除相册）")
            cover = e["cover"] if e["cover"] in paths else self._pick_cover(paths)
            item.setData(Qt.UserRole + 1, cover)
            self._book.addItem(item)
            covers.append(cover)
        self._stack.setCurrentWidget(self._book_wrap)
        # 只统计**还活着**的册子（失效目录/被删的盘不该计入，否则状态栏虚高）
        live = [d for d in albums if self._book_items.get(d)]
        total = sum(len(self._book_items[d]) for d in live) + sum(len(v) for v in v_paths.values())
        self._status.setText(f"相册簿：{len(live) + len(v_albums)} 本相册 · 共 {total} 张"
                             f"（双击进入；「全部照片」= 按时间流浏览全部，含自建册）")
        # 封面后台流式生成（原来在主线程同步解码，相册多/大图时会卡住界面）
        self._start_book_covers(covers)

    @staticmethod
    def _ordered_virtual(albums):
        """自建册同样置顶优先，其余保持用户排序。"""
        return [e for e in albums if e["pinned"]] + [e for e in albums if not e["pinned"]]

    # 首屏智能分类入口（手机相册第一屏那一排）：跨相册看某一类。
    # 复用图库已有的筛选（不另造一套判定），点一下就进网格并套上对应条件。
    SMART_FILTERS = (
        ("♥ 收藏", "fav", "跨相册看收藏的照片"),
        ("✓ 精选", "pick", "跨相册看标了 pick 的照片"),
        ("✕ 已淘汰", "reject", "跨相册看标了 reject 的照片"),
        ("★ 三星以上", "stars3", "跨相册看打了 3 星及以上的照片"),
        ("已评分", "scored", "跨相册看 AI 已评过分的照片"),
        ("有定位", "gps", "跨相册看带 GPS 的照片（进入后读取 EXIF）"),
        ("单人", "solo", "跨相册看只有一张人脸的照片（进入后识别，第一次稍慢）"),
        ("合影 2+", "group", "跨相册看两张及以上人脸的照片（进入后识别）"),
        ("疑似闭眼", "eyes_closed",
         "跨相册看疑似闭眼的照片（保守阈值，仅供人工复核，不会自动淘汰任何照片）"),
        ("人物", "people", "把照片里出现的人聚成「同一个人」，点进去看他的照片（首次较慢）"),
    )
    SMART_TO_FILTER = {"fav": FILTER_FAV, "pick": FILTER_PICK, "reject": FILTER_REJECT,
                       "stars3": FILTER_STARS3, "scored": FILTER_SCORED,
                       "solo": FILTER_SOLO, "group": FILTER_GROUP,
                       "eyes_closed": FILTER_EYES_CLOSED}

    def _smart_counts(self, paths) -> dict:
        """各分类的张数。有定位/人脸数要读盘，这里不预读，张数记 None（不显示）。"""
        c = {"fav": 0, "pick": 0, "reject": 0, "stars3": 0, "scored": 0,
             "gps": None, "solo": None, "group": None, "eyes_closed": None,
             "people": None}
        for p in paths:
            m = photo_marks.peek(p)
            if m.get("fav"):
                c["fav"] += 1
            if m.get("flag") == "pick":
                c["pick"] += 1
            elif m.get("flag") == "reject":
                c["reject"] += 1
            if int(m.get("stars") or 0) >= 3:
                c["stars3"] += 1
            if self._score_for(p) is not None:
                c["scored"] += 1
        return c

    def _refresh_smart_row(self, paths):
        """刷新智能入口的张数与可用状态（这一类一张都没有就置灰）。"""
        counts = self._smart_counts(paths)
        for label, key, tip in self.SMART_FILTERS:
            b = getattr(self, "_smart_btns", {}).get(key)
            if b is None:
                continue
            n = counts.get(key)
            b.setText(label if n is None else f"{label} {n}")
            b.setEnabled(bool(paths) if n is None else n > 0)
            b.setToolTip(tip if n is None else f"{tip}（{n} 张）")

    def _smart_open(self, key):
        """点智能入口：进「全部照片」那套网格并套上对应筛选（跨相册看某一类）。"""
        paths = self._all_book_paths()
        if not paths:
            self._status.setText("相册簿还是空的 —— 把文件夹拖进来，或在图库里选照片加入")
            return
        if key == "people":
            self._open_people(paths)      # 「人物」是另一个列表视图，不是筛选
            return
        paths = sorted(paths, key=lambda p: (self._shoot_key(p), self._mtime(p)), reverse=True)
        # 先装载照片、再套筛选：按需补齐的 GPS / 人脸数要作用于**刚装载**的这批
        self._apply_folder("智能分类", paths, persist=False)
        self._stack.setCurrentIndex(1 if self._layout_mode == LAYOUT_WATERFALL else 0)
        # 只让一个维度生效：切入口时清掉上一次的筛选，否则两个条件会叠成空集
        if key == "gps":
            self._filter.setCurrentIndex(0)
            self._cat_filter.setCurrentIndex(self._cat_filter.findData(CAT_GPS))
            self._ensure_gps()
        else:
            self._cat_filter.setCurrentIndex(0)
            self._filter.setCurrentIndex(self._filter.findData(self.SMART_TO_FILTER[key]))
            if key in ("solo", "group", "eyes_closed"):
                self._ensure_faces()

    COVER_MODES = (("最新修改", "mtime"), ("最新拍摄", "shoot"), ("评分最高", "score"))

    def _cover_mode(self) -> str:
        return str(self._cover_combo.currentData() if hasattr(self, "_cover_combo")
                   else "mtime")

    def _pick_cover(self, paths, d=""):
        """挑封面：手动指定的优先（还在这册里就用它），否则按当前策略自动挑。"""
        if not paths:
            return ""
        manual = (self._album_meta().get(d) or {}).get("cover") if d else ""
        if manual and manual in paths:
            return manual
        mode = self._cover_mode()
        if mode == "shoot":
            keyed = [p for p in paths if self._shoot_key(p)]
            if keyed:
                return max(keyed, key=self._shoot_key)
        elif mode == "score":
            scored, best = None, None
            for p in paths:
                sc = self._score_for(p)
                if sc is None:
                    continue
                val = sc[0] if isinstance(sc, (tuple, list)) else sc
                if best is None or val > best:
                    best, scored = val, p
            if scored:
                return scored
        return max(paths, key=self._mtime)          # 兜底：还是最新修改

    def _on_cover_mode_changed(self, _idx=0):
        """切换封面策略 → 只重挑封面，不用重新扫目录。"""
        if self._book_items:
            self.show_album_book()

    def _start_book_covers(self, covers):
        from src.app.workers.cull_workers import ThumbLoader
        # 停止上一批封面加载
        if getattr(self, "_book_cover_loader", None) is not None:
            try:
                if self._book_cover_loader.isRunning():
                    self._book_cover_loader.stop()
                    self._book_cover_loader.wait(2000)
            except RuntimeError:
                self._book_cover_loader = None
        if not covers:
            return
        self._book_cover_token = getattr(self, "_book_cover_token", 0) + 1
        loader = ThumbLoader(self._cache, covers, self._book_cover_token, self)
        loader.thumb_ready.connect(self._on_book_cover)

        def _fin():
            if getattr(self, "_book_cover_loader", None) is loader:
                self._book_cover_loader = None
            loader.deleteLater()

        loader.finished.connect(_fin)
        self._book_cover_loader = loader
        loader.start()

    def _back_from_book_view(self):
        """「返回」回到**你来的那个列表**：从人物进来的回人物，否则回相册簿。"""
        if getattr(self, "_back_to_people", False) and self._people:
            self._render_people(self._people_paths)
        else:
            self.show_album_book()

    def _all_book_paths(self) -> list:
        """相册簿里「全部照片」= 文件夹册 ∪ 自建册（去重）。

        用并集而不是只取文件夹册：只存在于自建册里的照片（加进来的文件夹没登记成
        相册册）也该被智能入口和「全部照片」看见。去重靠 set，不会重复计数。
        """
        paths = set(p for ps in self._book_items.values() for p in ps)
        for name in virtual_albums.names():
            paths.update(virtual_albums.existing_paths(name))
        return sorted(paths)

    def _on_book_cover(self, token, idx, data):
        if token != getattr(self, "_book_cover_token", 0):
            return
        if idx >= self._book.count():
            return
        pm = QPixmap()
        pm.loadFromData(data)
        if pm.isNull():
            return
        it = self._book.item(idx)
        square = None
        if self._book_mode == "people":
            # 人物列表：封面裁到人脸（像手机相册那样一眼认出是谁）
            square = self._people_cover_crop(pm, it)
        if square is None or square.isNull():
            # 中心裁剪成正方形再缩放（小米相册封面填满方格，不留黑边）
            side = min(pm.width(), pm.height())
            square = pm.copy((pm.width() - side) // 2, (pm.height() - side) // 2,
                             side, side)
        target = max(self._book.iconSize().width(), 1) * 2   # Retina 2x 清晰
        square = square.scaled(target, target, Qt.KeepAspectRatio,
                               Qt.SmoothTransformation)
        if it is not None:
            it.setIcon(QIcon(_rounded(square, radius=target // 10)))

    def _people_cover_crop(self, pm, item):
        """人物列表的封面：裁到该组代表照片的人脸（外留一圈边距）。

        取不到人脸框（没缓存 / 该图无人脸）返回 None，调用方回退成中心裁剪。
        人脸框是 Vision 的归一化坐标、**原点在左下**，缩略图保持原图比例，
        所以直接按宽高换算即可。
        """
        path = item.data(Qt.UserRole + 1) if item is not None else None
        box = faces.cached_face_box(path) if path else None
        if not box:
            return None
        W, H = pm.width(), pm.height()
        x, y, w, h = box
        cx = (x + w / 2.0) * W
        cy = (1.0 - y - h / 2.0) * H          # Vision 原点在左下 → 翻转 y
        side = max(w * W, h * H) * 1.8        # 人脸外留边距，避免贴边
        side = max(side, min(W, H) * 0.2)
        side = min(side, W, H)
        left = int(max(0, min(W - side, cx - side / 2.0)))
        top = int(max(0, min(H - side, cy - side / 2.0)))
        return pm.copy(left, top, int(side), int(side))

    def _on_album_book_open(self, item):
        """双击进入。

        - 「全部照片」→ 各册合并去重，按时间倒序（胶片视图 = 手机相册第一屏）；
        - 某本相册 → 进入该文件夹的照片网格。
        """
        d = item.data(Qt.UserRole)
        if d == "__all__":
            paths = self._all_book_paths()
            title = "全部照片"
            self._virtual_current = ""
        elif isinstance(d, tuple) and d and d[0] == "person":
            idx = int(d[1])
            if not (0 <= idx < len(self._people)):
                return
            paths = list(self._people[idx]["paths"])
            title = faces.match_person_name(self._people[idx].get("centroid") or []) \
                or f"人物 {idx + 1}"
            self._virtual_current = ""
        elif isinstance(d, tuple) and d and d[0] == "v":
            # 自建相册：跨文件夹挑出来的照片，跟磁盘目录无关
            title = d[1]
            paths = virtual_albums.existing_paths(title)
            self._virtual_current = title
        else:
            paths = self._book_items.get(d) or []
            title = ""
            self._virtual_current = ""
        if not paths:
            return
        self._album_mode = False
        if d != "__all__" and not isinstance(d, tuple):
            self._dir_edit.setText(d)
        # 时间倒序：EXIF 拍摄时间优先，没有就退回 mtime
        paths = sorted(paths, key=lambda p: (self._shoot_key(p), self._mtime(p)),
                       reverse=True)
        # persist=False：相册模式不写「上次目录/最近」，否则下次启动会恢复成空目录
        self._apply_folder(title or d, paths, persist=False)
        # 返回按钮回到「来的那个列表」：从人物点进来的就回人物，否则回相册簿
        self._back_to_people = bool(isinstance(d, tuple) and d and d[0] == "person")
        self._back_book_btn.setText("‹ 返回人物" if self._back_to_people else "‹ 返回相册簿")
        self._back_book_btn.setVisible(True)
        self._stack.setCurrentIndex(1 if self._layout_mode == LAYOUT_WATERFALL else 0)

    def _shoot_key(self, path) -> str:
        """排序用的时间键：EXIF 拍摄时间优先（缓存里没有就是空串）。"""
        return str((self._shoot or {}).get(path) or "")

    # ---------------- 相册簿：册级管理（重命名 / 置顶 / 排序 / 移除）----------------
    def _book_menu(self, pos):
        """相册簿右键菜单。只作用于真册子；「全部照片」是视图不是册，不给册级操作。"""
        item = self._book.itemAt(pos)
        if item is None:
            return
        d = item.data(Qt.UserRole)
        if not d or d == "__all__":
            return
        if isinstance(d, tuple) and d and d[0] == "person":
            self._person_menu(int(d[1]), self._book.mapToGlobal(pos))
            return          # 人物组不是册子，没有册级操作
        is_virtual = isinstance(d, tuple) and d and d[0] == "v"
        entry = (virtual_albums.get(d[1]) if is_virtual else None) or {}
        meta = {"pinned": bool(entry.get("pinned")), "cover": entry.get("cover") or ""} \
            if is_virtual else (self._album_meta().get(d) or {})
        menu = QMenu(self)
        act_rename = menu.addAction("重命名…")
        act_pin = menu.addAction("取消置顶" if meta.get("pinned") else "置顶")
        # 置顶册固定在相册簿最前，此时「上移/下移」在视觉上不会有变化 →
        # 直接不给这两项，避免点了没反应；想手动排序先取消置顶。
        act_up = act_down = None
        if not meta.get("pinned"):
            act_up = menu.addAction("上移")
            act_down = menu.addAction("下移")
        menu.addSeparator()
        act_clear_cover = menu.addAction("恢复自动封面") if meta.get("cover") else None
        act_reveal = None if is_virtual else menu.addAction("在访达中显示")
        menu.addSeparator()
        act_remove = menu.addAction("删除相册" if is_virtual else "从相册簿移除")
        chosen = menu.exec(self._book.mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is act_rename:
            self._rename_album(d)
        elif chosen is act_pin:
            if is_virtual:
                virtual_albums.set_pinned(d[1], not meta.get("pinned"))
            else:
                self._settings.set_album_meta(d, pinned=not meta.get("pinned"))
                self._reload_album_combo()
            self.show_album_book()
        elif act_up is not None and chosen is act_up:
            self._move_album(d, -1)
        elif act_down is not None and chosen is act_down:
            self._move_album(d, +1)
        elif act_clear_cover is not None and chosen is act_clear_cover:
            if is_virtual:
                virtual_albums.set_cover(d[1], "")
            else:
                self._settings.set_album_meta(d, cover="")
            self.show_album_book()
        elif act_reveal is not None and chosen is act_reveal:
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))
        elif chosen is act_remove:
            self._remove_album(d)

    def _move_album(self, d, delta):
        """相册簿里上移/下移一本册（文件夹册与自建册各走各的存储）。"""
        if isinstance(d, tuple) and d and d[0] == "v":
            virtual_albums.move(d[1], delta)
        else:
            self._settings.move_album_dir(d, delta)
            self._reload_album_combo()
        self.show_album_book()

    def _new_virtual_album(self):
        """新建自建相册（空册）；之后浏览任意照片时右键「加入相册…」即可添加。"""
        name, ok = QInputDialog.getText(self, "新建相册", "相册名称：")
        if not ok:
            return
        name = (name or "").strip()
        if not name:
            return
        if not virtual_albums.create(name):
            self._status.setText(f"已有同名相册「{name}」")
            return
        self._refresh_book()
        self._status.setText(f"已新建相册「{name}」：浏览照片时右键「加入相册…」即可添加")

    def _remove_from_virtual_album(self, paths):
        """把照片从当前自建册里移出（只出册，不删文件），并立刻刷新视图。"""
        name = getattr(self, "_virtual_current", "")
        if not name or not paths:
            return
        n = virtual_albums.remove_paths(name, paths)
        drop = set(paths)
        self._apply_folder(self._root, [p for p in self._paths if p not in drop],
                           persist=False)      # 留在册里，不跳回相册簿
        self._status.setText(f"已从「{name}」移除 {n} 张（文件没动）")

    def _export_favorites(self):
        """★ 收藏 → 真文件：选目标文件夹 + 原图/手机尺寸，导出副本，原文件不动。"""
        from src.core.export.favorites import export_favorites
        from src.core import photo_marks as marks

        paths = marks.favorite_paths()
        if not paths:
            QMessageBox.information(self, "导出收藏",
                                "还没有 ★ 收藏的照片。先在图库里点亮照片的 ★，再来导出。")
            return
        # 先问尺寸，再选目标文件夹（两个对话框，避免一个弹窗塞两种选择）
        mode_box = QMessageBox(self)
        mode_box.setWindowTitle("导出收藏")
        mode_box.setText(f"共 {len(paths)} 张 ★ 收藏。选择导出尺寸：")
        mode_box.setInformativeText(
            "原图：完整画质、体积大（约 20 MB/张）\n"
            "手机尺寸：长边 4000px、约 3-6 MB/张（单张超 10MB 自动降档），"
            "肉眼几乎无损，传得快")
        b_phone = mode_box.addButton("手机尺寸（推荐）", QMessageBox.AcceptRole)
        b_orig = mode_box.addButton("原图", QMessageBox.ActionRole)
        mode_box.addButton("取消", QMessageBox.RejectRole)
        mode_box.setDefaultButton(b_phone if self._settings.get_export_mode() == "phone"
                                  else b_orig)
        mode_box.exec()
        clicked = mode_box.clickedButton()
        if clicked is b_phone:
            mode = "phone"
        elif clicked is b_orig:
            mode = "original"
        else:
            return

        last_dir = self._settings.get_export_dir() or os.path.expanduser("~/Desktop")
        out = pick_directory(self, "选择导出文件夹", last_dir)
        if not out:
            return
        self._settings.set_export_dir(out)
        # 不用 setOverrideCursor：PySide6 在这台机（macOS 27 beta + ad-hoc 签名）
        # 创建 WaitCursor 会走 CGImageCreate → PAC_EXCEPTION 闪退。用状态栏提示代替。
        self._status.setText(f"正在导出 {len(paths)} 张收藏…")
        from PySide6.QtWidgets import QApplication
        QApplication.processEvents()
        try:
            done, failed = export_favorites(paths, out, mode=mode,
                                            long_edge=self._settings.get_export_long_edge())
        except Exception as exc:      # 目标目录建不了（权限/磁盘满）等，别让槽函数静默炸
            QMessageBox.warning(self, "导出失败",
                                f"无法写入目标文件夹：\n{out}\n\n{type(exc).__name__}: {exc}")
            return
        # 成功导出的打「已导出」标记（按返回的源路径对，不按文件名猜——
        # 目标重名会加 _1 后缀，按 basename 匹配会漏标/错标）
        exported_src = [src for src, _dst in done]
        marks.export_many(exported_src, True)
        for p in exported_src:
            self._refresh_badge(p)
        if self._filter.currentData() == FILTER_EXPORTED:
            self._rebuild_grid()      # 正在筛「已导出」：新标记的照片要进列表
        if failed:
            detail = "\n".join(f"{n}：{e}" for n, e in failed[:5])
            if len(failed) > 5:
                detail += f"\n……另有 {len(failed) - 5} 张失败"
            QMessageBox.warning(self, "导出完成（有失败）",
                                f"成功 {len(done)} 张，失败 {len(failed)} 张。\n\n{detail}")
        else:
            QMessageBox.information(self, "导出完成",
                                    f"已导出 {len(done)} 张到：\n{out}")
        self._status.setText(f"已导出 {len(done)} 张收藏到 {out}"
                             f"（{'手机尺寸' if mode == 'phone' else '原图'}）")

    def _add_to_virtual_album(self, paths):
        """把选中的照片加进某本自建相册（可当场新建一本）。只记路径，不动文件。"""
        paths = [p for p in (paths or []) if p]
        if not paths:
            return
        new_label = "＋ 新建相册…"
        items = [new_label] + virtual_albums.names()
        choice, ok = QInputDialog.getItem(self, "加入相册", "选一本相册：", items, 0, False)
        if not ok or not choice:
            return
        if choice == new_label:
            name, ok2 = QInputDialog.getText(self, "新建相册", "相册名称：")
            name = (name or "").strip()
            if not ok2 or not name:
                return
            if not virtual_albums.create(name):
                self._status.setText(f"已有同名相册「{name}」")
                return
        else:
            name = choice
        n = virtual_albums.add_paths(name, paths)
        self._refresh_book()
        self._status.setText(f"已把 {n} 张加入「{name}」" if n
                             else f"这些照片已经在「{name}」里了")

    def _refresh_book(self):
        """相册簿正显示时重画一次（张数/封面/顺序可能变了）。"""
        if self._stack.currentWidget() is getattr(self, "_book_wrap", None):
            self.show_album_book()

    def _rename_album(self, d):
        """改相册名。文件夹册只记别名（不动磁盘文件夹名）；自建册直接改名。"""
        is_virtual = isinstance(d, tuple) and d and d[0] == "v"
        old = d[1] if is_virtual else self._album_name(d)
        name, ok = QInputDialog.getText(self, "重命名相册", "相册名称：", text=old)
        if not ok:
            return
        name = (name or "").strip()
        if is_virtual:
            warn = ""
            if name and name != old and not virtual_albums.rename(old, name):
                warn = f"已有同名相册「{name}」"
            if getattr(self, "_virtual_current", "") == old:
                self._virtual_current = name
            self.show_album_book()
            if warn:
                self._status.setText(warn)      # 必须放在重画之后，否则被状态栏覆盖
            return
        base = os.path.basename(d.rstrip(os.sep)) or d
        # 名字与文件夹同名 = 没改，直接清掉别名，少留一份冗余状态
        self._settings.set_album_meta(d, alias="" if name == base else name)
        self._reload_album_combo()
        self.show_album_book()

    def _remove_album(self, d):
        """移除/删除一本册（只改清单，磁盘上的照片一张都不动）。"""
        is_virtual = isinstance(d, tuple) and d and d[0] == "v"
        name = d[1] if is_virtual else self._album_name(d)
        box = QMessageBox(self)
        box.setWindowTitle("删除相册" if is_virtual else "从相册簿移除")
        box.setIcon(QMessageBox.Question)
        box.setText(f"删除自建相册「{name}」？" if is_virtual
                    else f"把「{name}」从相册簿移除？")
        box.setInformativeText("只删掉这份相册清单，磁盘上的照片不会被删除或移动。")
        box.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        if box.exec() != QMessageBox.Ok:
            return
        if is_virtual:
            virtual_albums.delete(name)
            if getattr(self, "_virtual_current", "") == name:
                self._virtual_current = ""
            self.show_album_book()
            return
        keep = [x for x in self._settings.get_album_dirs() if x != d]
        self._settings.set_album_dirs(keep)      # 顺带清掉这册的别名/置顶/封面
        self._book_items.pop(d, None)
        self._reload_album_combo()
        self.show_album_book()

    def _scan_next_album_dir(self):
        """逐个目录扫描（串行）：一个扫完再起下一个，避免多线程扫盘。"""
        if not self._album_queue:
            self.show_album_book()
            return
        d = self._album_queue.pop(0)
        if not os.path.isdir(d):
            self._scan_next_album_dir()
            return
        self._album_current = d          # 回调要知道这批路径属于哪本相册
        total = len(self._album_queue) + 1
        done = total - len(self._album_queue)
        self._status.setText(f"正在统计相册 {done}/{total}：{os.path.basename(d) or d} …")
        worker = DirScanWorker(d, exclude_dirs=[os.path.join(d, DISCARD_DIR_NAME)],
                              token=self._scan_token, parent=self)
        worker.done.connect(self._on_album_dir_done)
        worker.finished.connect(lambda w=worker: w.deleteLater())
        self._scan_worker = worker
        worker.start()

    def _on_album_dir_done(self, token, paths):
        if token != self._scan_token:
            return
        d = self._album_current
        if d:
            # 本相册内部去重；跨相册不去重（簿子里本来就是分开的两本册）
            self._book_items[d] = sorted(set(paths or []))
        if self._album_queue:
            self._scan_next_album_dir()
        else:
            self.show_album_book()

    def _on_recent(self, _idx):
        d = self._recent.currentData()
        if d and os.path.isdir(d):
            self._dir_edit.setText(d)
            self._open_folder()

    def _open_folder(self):
        """开始后台扫描，扫描完成后在 `_apply_folder` 里真正加载。

        扫描放线程 + 进度 + 可取消，是因为 `list_images` 在大目录下会阻塞很久
        （实测扫主目录 17.8 秒），同步做就是"点了没反应/假死"。
        """
        self._album_mode = False          # 手动开某个文件夹 → 退出相册模式
        self._album_queue = []
        folder = self._dir_edit.text().strip()
        if not folder or not os.path.isdir(folder):
            QMessageBox.warning(self, "选择文件夹", "请选择有效的照片文件夹。")
            return
        self._stop_scan_worker()
        self._scan_token += 1
        self._pending_folder = folder
        self._gps = {}
        self._faces = {}
        self._cat_map = {}
        self._refresh_tag_combo()
        self._open_btn.setEnabled(False)
        self._status.setText(f"正在扫描 {os.path.basename(folder) or folder} …")
        worker = DirScanWorker(folder,
                               exclude_dirs=[os.path.join(folder, DISCARD_DIR_NAME)],
                               token=self._scan_token, parent=self)
        worker.progress.connect(self._on_scan_progress)
        worker.done.connect(self._on_scan_done)
        worker.finished.connect(lambda w=worker: w.deleteLater())
        self._scan_worker = worker
        worker.start()

    def _on_scan_progress(self, token, found, dirs, current):
        if token != self._scan_token:
            return
        where = f"（{current}）" if current else ""
        self._status.setText(f"正在扫描…已找到 {found} 张 · 已扫 {dirs} 个目录{where}")

    def _on_scan_done(self, token, paths):
        if token != self._scan_token:
            return
        folder = self._pending_folder
        self._open_btn.setEnabled(True)
        self._apply_folder(folder, paths)

    def _apply_folder(self, folder, paths, persist=True):
        """载入一批照片。`persist=False`：相册模式（胶片/单册）不写「上次目录/最近」，
        否则会把相册路径或空字符串存进设置，下次启动恢复出错。"""
        self._root = folder
        self._paths = paths
        self._thumbs.clear()
        self._score_map.clear()
        self._stop_shoot_worker()                       # 目录已换，丢弃上一批的读取
        self._shoot = shoot_time.cached_many(paths)     # 先吃磁盘缓存，零读盘
        self._token += 1
        self._thumb_pending = None
        # 普通打开（persist=True）= 不是从相册簿进来的 → 收起「返回相册簿」，
        # 否则它会残留在普通浏览里，点一下莫名其妙跳回相册簿。
        self._back_book_btn.setVisible(not persist)
        if persist:
            self._settings.set_gallery_dir(folder)
            self._settings.add_recent_gallery_dir(folder)
            self._recent.blockSignals(True)
            while self._recent.count() > 1:
                self._recent.removeItem(1)
            for d in self._settings.get_recent_gallery_dirs():
                if os.path.isdir(d):
                    self._recent.addItem(os.path.basename(d) or d, d)
            self._recent.blockSignals(False)
        self._ensure_shoot_times()      # 当前排序=拍摄时间时，立即后台补齐
        if paths:
            self._rebuild_grid()
        else:
            self._grid.clear()
            self._status.setText("没有找到可识别的照片 —— 试试换一个文件夹")

    def _running(self, w):
        """线程包装器的 C++ 对象可能已被 deleteLater 销毁，
        直接调 isRunning() 会抛 RuntimeError —— 这里安全兜底。"""
        if w is None:
            return False
        try:
            return w.isRunning()
        except RuntimeError:
            return False

    def _stop_scan_worker(self):
        self._album_queue = []          # 取消时连相册的待扫队列一起清（否则会接着扫下一个目录）
        if self._running(self._scan_worker):
            self._scan_worker.stop()
            self._scan_worker.wait(3000)
        self._scan_worker = None   # 已销毁/已停止的引用清掉，防止野引用
        # 扫描被取消时不会有 done 回调，这里负责把按钮恢复，避免一直灰着
        self._open_btn.setEnabled(True)

    # ---------------- 网格 ----------------
    def _score_for(self, path):
        """返回 (total, grade) 或 None；按 mtime 失效，结果在会话内缓存。"""
        cached = self._score_map.get(path, _MISSING)
        if cached is not _MISSING:
            return cached
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            self._score_map[path] = None
            return None
        data = load_score(path, mtime)
        if data and data.get("total") is not None:
            total = float(data["total"])
            result = (total, grade(total))
        else:
            result = None
        # 类别随评分缓存一起记下（智能相册筛选用），无评分 → 空串
        self._cat_map[path] = str((data or {}).get("category", "") or "")
        self._score_map[path] = result
        return result

    def _score_args(self, path):
        s = self._score_for(path)
        return (s[0], s[1]) if s else (None, "")

    def _mtime(self, path):
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0

    # ---------------- 拍摄时间（EXIF）排序 ----------------
    def _on_sort_changed(self):
        """排序切换：选了「拍摄时间」就按需后台补齐 EXIF，再重建网格；并记住为默认。"""
        self._settings.set_gallery_sort(self._sort.currentData())
        self._ensure_shoot_times()
        self._rebuild_grid()

    def _shoot_note(self) -> str:
        """给状态栏用的「拍摄时间读取情况」后缀。"""
        if self._sort.currentData() != SORT_SHOT or not self._paths:
            return ""
        n = sum(1 for p in self._paths if self._shoot.get(p))
        total = len(self._paths)
        if n >= total:
            return f" · 按拍摄时间排序（{n} 张均含拍摄信息）"
        return f" · 按拍摄时间排序（{n}/{total} 张有拍摄信息，其余按文件时间）"

    def _ensure_shoot_times(self, force=False):
        """按拍摄时间排序/日期分组时，把尚未缓存的照片交给后台读取——**绝不在主线程读盘**。"""
        if not force and self._sort.currentData() != SORT_SHOT:
            return
        if not self._paths:
            return
        # 先吃缓存（命中磁盘缓存时这里就齐了，零读盘）
        self._shoot.update(shoot_time.cached_many(self._paths))
        missing = [p for p in self._paths if p not in self._shoot]
        if not missing:
            return
        if self._running(self._shoot_worker):
            self._shoot_worker.stop()       # 列表/目录已变，丢弃旧批次
        self._shoot_token += 1
        worker = ShootTimeLoader(missing, self._shoot_token, self)
        worker.progress.connect(self._on_shoot_progress)
        worker.done.connect(self._on_shoot_done)
        worker.finished.connect(lambda w=worker: w.deleteLater())
        self._shoot_worker = worker
        self._status.setText(f"正在读取拍摄时间…（0/{len(missing)}）")
        worker.start()

    def _on_shoot_progress(self, token, done, total):
        if token != self._shoot_token:
            return
        self._status.setText(f"正在读取拍摄时间…（{done}/{total}）")

    def _on_shoot_done(self, token):
        if token != self._shoot_token:
            return
        self._shoot.update(shoot_time.cached_many(self._paths))
        self._rebuild_grid()      # 状态栏后缀由 _shoot_note() 统一附上，不在这里重复拼

    def _stop_shoot_worker(self):
        if self._running(self._shoot_worker):
            self._shoot_worker.stop()
            self._shoot_worker.wait(3000)
        self._shoot_worker = None

    # ---------------- 智能相册：GPS 定位 ----------------
    def _refresh_tag_combo(self):
        """标签下拉：沉淀在缓存里的全部标签（按热度），外加「全部标签」。"""
        from src.core.ai import tagger
        cur = self._tag_filter.currentData() if hasattr(self, "_tag_filter") else None
        self._tag_filter.blockSignals(True)
        self._tag_filter.clear()
        self._tag_filter.addItem("全部标签", "")
        for tag, n in tagger.all_tags():
            self._tag_filter.addItem(f"{tag} · {n}", tag)
        if cur:
            i = self._tag_filter.findData(cur)
            if i >= 0:
                self._tag_filter.setCurrentIndex(i)
        self._tag_filter.blockSignals(False)

    # ---------------- 缩略图大小（实时可调） ----------------
    def _bar_icon(self, minus=False, cross=False, color="#FFFFFF"):
        """绘制的 −/＋ 图标：横竖臂严格等长（字体字形做不到）。"""
        from PySide6.QtGui import QColor, QPainter
        size = 20
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        c = QColor(color)
        t = max(2, size // 7)
        p.fillRect(0, (size - t) // 2, size, t, c)
        if cross:
            p.fillRect((size - t) // 2, 0, t, size, c)
        p.end()
        return QIcon(pm)

    def _canvas_w(self) -> int:
        """照片画布宽度基准：网格=缩略图边长；卡片=更大的卡片宽。"""
        if self._layout_mode == LAYOUT_CARD:
            return min(340, self._thumb_size + 70)
        return self._thumb_size

    def _cell_size(self, thumb=None):
        """照片格 sizeHint：**贴照片比例、零留白**（画布多高格子多高 + 文字行）。

        thumb 未到位时用方形兜底；横竖图格子高度不同（QListWidget IconMode
        顶对齐排布，即照片墙形态），彻底消灭旧方形画布四周的底色空白。
        """
        w = self._canvas_w()
        if thumb is not None and not thumb.isNull() and thumb.width() > 0:
            ratio = thumb.height() / thumb.width()
            photo_h = max(40, min(int(w * 1.9), max(40, round(w * max(0.5, ratio)))))
        else:
            photo_h = w
        if self._layout_mode == LAYOUT_CARD:
            return QSize(w, photo_h + CARD_BAND + 56)   # 信息带 + 最多 3 行文字
        return QSize(w, photo_h)                       # 小米照片墙：无文件名，格子贴照片

    def _icon_canvas(self):
        """QIcon 显示上界框：icon 会按自身比例适配此框，实际尺寸由画布决定。
        高度取宽松上界（2 倍宽），保证竖图 icon 不被缩小。"""
        w = self._canvas_w()
        return QSize(w, w * 2 + CARD_BAND)

    def _on_thumb_size_changed(self, v):
        """滑杆拖动实时生效：改 icon 尺寸 + 重设所有照片项格子（日期头保持整行）。"""
        self._thumb_size = int(v)
        self._settings.set_gallery_thumb_size(self._thumb_size)
        if hasattr(self, "_thumb_size_label"):
            self._thumb_size_label.setText(str(self._thumb_size))
        self._apply_thumb_size()
        self._rebuild_grid()      # 卡片画布/瀑布流列宽随尺寸变化，重建出正确成品图

    def _bump_thumb_size(self, delta):
        self._on_thumb_size_changed(min(360, max(140, self._thumb_size + delta)))

    def _apply_thumb_size(self):
        self._grid.setIconSize(self._icon_canvas())
        for i in range(self._grid.count()):
            it = self._grid.item(i)
            if it is None:
                continue
            if it.data(Qt.UserRole) is None:      # 日期头：保持整行
                it.setSizeHint(QSize(max(200, self._grid.viewport().width() - 18), 26))
            else:
                it.setSizeHint(self._cell_size(self._thumbs.get(it.data(Qt.UserRole))))
        self._grid.update()
        if self._layout_mode == LAYOUT_WATERFALL:
            self._wf.set_column_width(self._thumb_size)

    def _on_layout_changed(self):
        """布局切换：持久化 + 切页 + 重建（缩略图走缓存，秒回）。"""
        self._layout_mode = self._layout_combo.currentData()
        self._settings.set_gallery_layout(self._layout_mode)
        self._stack.setCurrentIndex(1 if self._layout_mode == LAYOUT_WATERFALL else 0)
        self._rebuild_grid()

    def _open_side_by_side(self):
        # 选中来源按当前布局取：瀑布流查 WaterfallView，网格/卡片查 QListWidget。
        # 此前只查网格 → 瀑布流里选了照片点对比永远提示「请先选中」。
        seen, paths = set(), []
        if self._layout_mode == LAYOUT_WATERFALL:
            src = list(self._wf.selected_paths())
        else:
            src = []
            for r in self._grid.selectedIndexes():
                it = self._grid.item(r.row())
                p = it.data(Qt.UserRole) if it else None
                if p:
                    src.append(p)
        for p in src:
            if p not in seen:
                seen.add(p)
                paths.append(p)
        if not (2 <= len(paths) <= 4):
            QMessageBox.information(self, "对比视图", "请先选中 2-4 张照片（Ctrl/⌘ 多选）。")
            return
        dlg = _SideBySideDialog(paths, self._score_map,
                                {p: _stars_of(p) for p in paths}, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.show()

    def _tags_of(self, path) -> list:
        from src.core.ai import tagger
        d = tagger.cached(path) or {}
        return list(d.get("tags") or [])

    def _start_tagging(self):
        if not self._paths:
            QMessageBox.information(self, "AI 打标签", "请先打开一个照片文件夹。")
            return
        if self._running(self._tag_worker):
            QMessageBox.information(self, "AI 打标签", "打标已在后台进行，请等它跑完。")
            return
        s = self._settings
        if not s.get_api_key():
            QMessageBox.warning(self, "AI 打标签", "请先在「设置」里配置视觉模型 API Key。")
            return
        missing = [p for p in self._paths if not self._tags_of(p)]
        if not missing:
            QMessageBox.information(self, "AI 打标签",
                                    "当前目录的照片都已有标签。新照片会自动纳入，"
                                    "换目录后点一次即可。")
            self._refresh_tag_combo()
            return
        n = len(missing)
        if QMessageBox.question(
                self, "AI 打标签",
                f"将对 {n} 张未打标照片调用视觉模型（每张 1 次调用，结果永久缓存）。\n"
                f"后台执行，可随时关窗停止。现在开始？") != QMessageBox.Yes:
            return
        self._tag_btn.setEnabled(False)
        self._status.setText(f"AI 打标签中…（0/{n}）")
        self._tag_token += 1
        w = TagWorker((s.get_model_id(), s.get_api_key(), s.get_base_url(),
                       s.get_model_override()), missing, self._tag_token, self)
        w.progress.connect(self._on_tag_progress)
        w.done.connect(self._on_tag_done)
        w.failed.connect(self._on_tag_failed)
        w.finished.connect(lambda ww=w: ww.deleteLater())
        self._tag_worker = w
        w.start()

    def _on_tag_progress(self, token, done, total):
        if token != self._tag_token:
            return
        self._status.setText(f"AI 打标签中…（{done}/{total}）")

    def _on_tag_done(self, token, result, err_n):
        if token != self._tag_token:
            return
        self._tag_btn.setEnabled(True)
        self._refresh_tag_combo()
        ok = sum(1 for v in result.values() if v)
        note = f"，{err_n} 张失败" if err_n else ""
        self._status.setText(f"AI 打标签完成：新增 {ok} 张{note}。标签下拉已更新。")
        self._rebuild_grid()

    def _on_tag_failed(self, msg):
        self._tag_btn.setEnabled(True)
        self._status.setText(f"AI 打标签未生效：{msg}")

    def _on_cat_changed(self):
        self._rebuild_grid()
        self._rebuild_grid_status()

    def _ensure_gps(self):
        """选「有定位」时按需补齐 GPS：先吃缓存，缺的交给后台 worker。"""
        if not self._paths:
            return
        self._gps.update(location.cached_many(self._paths))
        missing = [p for p in self._paths if p not in self._gps]
        if not missing:
            return
        if self._running(self._gps_worker):
            self._gps_worker.stop()
        self._gps_token += 1
        worker = GpsLoader(missing, self._gps_token, self)
        worker.progress.connect(self._on_gps_progress)
        worker.done.connect(self._on_gps_done)
        worker.finished.connect(lambda w=worker: w.deleteLater())
        self._gps_worker = worker
        self._status.setText(f"正在读取照片定位…（0/{len(missing)}）")
        worker.start()

    def _on_gps_progress(self, token, done, total):
        if token != self._gps_token:
            return
        self._status.setText(f"正在读取照片定位…（{done}/{total}）")

    def _on_gps_done(self, token, result):
        if token != self._gps_token:
            return
        self._gps.update(result)
        n = sum(1 for v in result.values() if location.has_gps_value(v))
        self._status.setText(f"定位读取完成：{n}/{len(result)} 张含 GPS。")
        if self._cat_filter.currentData() == CAT_GPS:
            self._rebuild_grid()

    def _gps_of(self, path):
        v = self._gps.get(path)
        return v if location.has_gps_value(v) else None

    # ---------------- 人脸数（Vision，按需后台补齐）----------------
    def _on_filter_changed(self, _idx=0):
        """切到按人脸数/闭眼的筛选时，按需补齐人脸数据。"""
        if self._filter.currentData() in (FILTER_SOLO, FILTER_GROUP, FILTER_EYES_CLOSED):
            self._ensure_faces()

    def _ensure_faces(self):
        """按需补齐人脸数：先吃缓存，缺的交给后台 worker（约 0.08s/张）。"""
        if not self._paths:
            return
        self._faces.update(faces.cached_many(self._paths))
        missing = [p for p in self._paths if p not in self._faces]
        if not missing:
            return
        if not faces.available():
            self._status.setText("这台机器上暂时无法识别人脸（缺 Vision 支持）")
            return
        if self._running(self._faces_worker):
            self._faces_worker.stop()
        self._faces_token += 1
        worker = FaceLoader(missing, self._faces_token, self)
        worker.progress.connect(self._on_faces_progress)
        worker.done.connect(self._on_faces_done)
        worker.finished.connect(lambda w=worker: w.deleteLater())
        self._faces_worker = worker
        self._status.setText(f"正在识别人脸…（0/{len(missing)}）")
        worker.start()

    def _on_faces_progress(self, token, done, total):
        if token == self._faces_token:
            self._status.setText(f"正在识别人脸…（{done}/{total}）")

    def _on_faces_done(self, token, result):
        if token != self._faces_token:
            return
        self._faces.update(result)
        n = sum(1 for v in result.values() if v > 0)
        self._status.setText(f"人脸识别完成：{n}/{len(result)} 张有人脸。")
        if self._filter.currentData() in (FILTER_SOLO, FILTER_GROUP, FILTER_EYES_CLOSED):
            self._rebuild_grid()

    # ---------------- 人物（同一人聚类）----------------
    def _open_people(self, paths):
        """打开「人物」列表：先吃特征缓存，缺的后台补齐，再按「同一个人」分组。

        分组只用于浏览/筛选——**绝不**用于批量删除（阈值可能把少数不同人并组）。
        """
        self._people = []
        if not faces.available():
            self._status.setText("这台机器上暂时无法识别人脸（缺 Vision 支持）")
            return
        missing = [p for p in paths if faces.cached_faceprints(p) is None]
        if not missing:
            self._render_people(paths)
            return
        if self._running(self._people_worker):
            self._people_worker.stop()
        self._people_token += 1
        worker = FacePrintLoader(missing, self._people_token, self)
        worker.progress.connect(self._on_people_progress)
        worker.done.connect(lambda token, _r: self._on_people_done(token, paths))
        worker.finished.connect(lambda w=worker: w.deleteLater())
        self._people_worker = worker
        self._status.setText(f"正在识别人脸特征…（0/{len(missing)}）")
        worker.start()

    def _on_people_progress(self, token, done, total):
        if token == self._people_token:
            self._status.setText(f"正在识别人脸特征…（{done}/{total}）")

    def _on_people_done(self, token, paths):
        if token != self._people_token:
            return
        self._render_people(paths)

    def _person_menu(self, idx, global_pos):
        """人物组的右键菜单：只做「起名 / 清除名字」——它不是册子，没有册级操作。

        名字按**质心**记住（`faces.set_person_name`），所以照片增减导致重新聚类后，
        同一个人还能被认回来。
        """
        if not (0 <= idx < len(self._people)):
            return
        cur = faces.match_person_name(self._people[idx].get("centroid") or [])
        menu = QMenu(self)
        act_name = menu.addAction("给这个人起名…" if not cur else f"改名（现在叫「{cur}」）…")
        act_clear = menu.addAction("清除名字") if cur else None
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen is act_name:
            self._name_person(idx, cur)
        elif act_clear is not None and chosen is act_clear:
            self._clear_person_name(idx, cur)

    def _name_person(self, idx, cur=""):
        """给第 idx 个人起名：对话框 → 落盘（按质心记）→ 重画。

        与菜单的构建/exec 分开，方便测试直接调用。
        """
        name, ok = QInputDialog.getText(self, "给这个人起名", "名字：", text=cur)
        if not ok:
            return
        name = (name or "").strip()
        if not name:
            return
        faces.set_person_name(self._people[idx].get("centroid") or [], name)
        self._render_people(self._people_paths)

    def _clear_person_name(self, idx, cur):
        faces.clear_person_name(cur)
        self._render_people(self._people_paths)

    def _render_people(self, paths):
        """把特征聚成「同一个人」，渲染进相册簿那个列表控件（复用，不另造视图）。"""
        self._people_paths = list(paths)
        items = [(p, faces.cached_faceprints(p) or []) for p in paths]
        self._people = faces.cluster_people(items)
        self._book_mode = "people"
        self._book.clear()
        self._back_book_btn.setVisible(False)
        if not self._people:
            self._book.addItem(QListWidgetItem("没有识别到人脸"))
            self._stack.setCurrentWidget(self._book_wrap)
            self._status.setText("人物：没有识别到人脸")
            return
        covers = []
        for i, g in enumerate(self._people):
            named = faces.match_person_name(g.get("centroid") or [])
            label = named or f"人物 {i + 1}"
            it = QListWidgetItem(f"{label}\n{g['count']} 张")
            it.setData(Qt.UserRole, ("person", i))
            it.setData(Qt.UserRole + 1, g["cover"])   # 封面路径 → 用来裁人脸
            it.setToolTip(f"{label} 的照片 {g['count']} 张"
                          f"（按人脸特征聚类；可能把少数不同人并组，仅用于浏览）\n"
                          f"右键可给这个人起名")
            self._book.addItem(it)
            covers.append(g["cover"])
        self._stack.setCurrentWidget(self._book_wrap)
        total = sum(g["count"] for g in self._people)
        self._status.setText(f"人物：{len(self._people)} 组 · 共 {total} 张"
                             f"（双击看某个人的照片）")
        self._start_book_covers(covers)

    def _visible_paths(self):
        mode = self._filter.currentData()
        if mode == FILTER_FAV:
            paths = [p for p in self._paths if _is_fav(p)]
        elif mode == FILTER_SCORED:
            paths = [p for p in self._paths if self._score_for(p) is not None]
        elif mode == FILTER_STARS3:
            paths = [p for p in self._paths if _stars_of(p) >= 3]
        elif mode == FILTER_PICK:
            paths = [p for p in self._paths if photo_marks.peek(p).get("flag") == "pick"]
        elif mode == FILTER_REJECT:
            paths = [p for p in self._paths if photo_marks.peek(p).get("flag") == "reject"]
        elif mode == FILTER_EXPORTED:
            paths = [p for p in self._paths if _is_exported(p)]
        elif mode == FILTER_SOLO:
            paths = [p for p in self._paths if self._faces.get(p) == 1]
        elif mode == FILTER_GROUP:
            paths = [p for p in self._paths if (self._faces.get(p) or 0) >= 2]
        elif mode == FILTER_EYES_CLOSED:
            # 只查人脸缓存（不触发检测）；测不出就是「不确定」，不进这个筛选
            paths = [p for p in self._paths
                     if faces.eyes_closed(faces.cached_eye(p))]
        else:
            paths = list(self._paths)
        # 智能相册：按 AI 类别 / GPS 定位过滤（与「筛选」叠加）
        cat = self._cat_filter.currentData() if hasattr(self, "_cat_filter") else ""
        if cat:
            if cat == CAT_GPS:
                self._ensure_gps()
                paths = [p for p in paths if location.has_gps_value(self._gps.get(p))]
            else:
                # 先把评分缓存读完（memo 后零开销），类别才齐
                for p in paths:
                    if p not in self._cat_map:
                        self._score_for(p)
                paths = [p for p in paths if self._cat_map.get(p) == cat]
        # 标签过滤（AI 打标沉淀，只读缓存零开销）
        tag = self._tag_filter.currentData() if hasattr(self, "_tag_filter") else ""
        if tag:
            paths = [p for p in paths if tag in self._tags_of(p)]
        sort_mode = self._sort.currentData()
        if sort_mode == SORT_NAME:
            paths = sorted(paths, key=lambda p: os.path.basename(p).lower())
        elif sort_mode == SORT_SHOT:
            # 按 **拍摄时间**（EXIF）倒序：有拍摄时间的排前面，取不到的按文件时间兜底。
            # self._shoot 由后台 worker 补齐，这里只读缓存，不做任何阻塞读盘。
            paths = sorted(
                paths,
                key=lambda p: shoot_time.sort_key(self._shoot.get(p, ""), self._mtime(p)),
                reverse=True,
            )
        elif sort_mode == SORT_TIME:
            paths = sorted(paths, key=self._mtime, reverse=True)
        elif sort_mode == SORT_SCORE:
            paths = sorted(
                paths,
                key=lambda p: (self._score_for(p) or (-1.0, "")),
                reverse=True,
            )
        elif sort_mode == SORT_FAV:
            paths = sorted(paths, key=lambda p: not _is_fav(p))
        elif sort_mode == SORT_STARS:
            paths = sorted(paths, key=lambda p: _stars_of(p), reverse=True)
        return paths

    def _date_key(self, path):
        """日期分组键：优先拍摄时间（EXIF），缺失回退文件时间。"""
        t = (self._shoot.get(path) or "").strip()
        if len(t) >= 10:
            return t[:10]
        try:
            return time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(path)))
        except OSError:
            return "0000-00-00"

    def _date_label(self, key):
        if key == "0000-00-00":
            return "未知时间"
        try:
            y, m, d = (int(v) for v in key.split("-"))
        except ValueError:
            return key
        today = time.strftime("%Y-%m-%d")
        if key == today:
            return "今天"
        import datetime as _dt
        if key == (_dt.date.today() - _dt.timedelta(days=1)).strftime("%Y-%m-%d"):
            return "昨天"
        return f"{y}年{m}月{d}日"

    def _update_header_widths(self):
        w = max(200, self._grid.viewport().width() - 18)
        for it in self._header_items:
            it.setSizeHint(QSize(w, 26))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_header_items"):
            self._update_header_widths()

    def _rebuild_grid(self):
        # 快照多选/当前项：后台重建（拍摄时间补齐等）不再吞掉用户的选择
        sel_paths = set()
        cur_path = None
        for idx in self._grid.selectedIndexes():
            it = self._grid.item(idx.row())
            p = it.data(Qt.UserRole) if it else None
            if p:
                sel_paths.add(p)
        cur_it = self._grid.currentItem()
        cur_path = cur_it.data(Qt.UserRole) if cur_it else None
        self._sel_snapshot = (sel_paths, cur_path)

        self._token += 1
        token = self._token
        visible = self._visible_paths()
        # 日期分组只对网格/卡片有意义；瀑布流是无分组头的沉浸照片流
        self._ensure_shoot_times(True)   # 后台补拍摄时间，完成后会重建一次
        if self._layout_mode == LAYOUT_WATERFALL:
            self._grid.clear()
            self._row_of = {}
            self._header_items = []
            self._wf.set_paths(visible)
        else:
            self._rebuild_list(visible)

        n_fav = sum(1 for p in visible if _is_fav(p))
        n_scored = sum(1 for p in visible if self._score_for(p) is not None)
        self._status.setText(f"{self._root or '未打开'} · {len(visible)} 张"
                             f"（收藏 {n_fav} · 已评分 {n_scored}）" + self._shoot_note())
        sel_paths, cur_path = self._sel_snapshot
        for path, row in self._row_of.items():
            it = self._grid.item(row)
            if it is None:
                continue
            if path in sel_paths:
                it.setSelected(True)
            if path == cur_path:
                self._grid.setCurrentItem(it)

        if visible:
            # 记住本批次的可见列表快照：线程返回时筛选可能已切换，
            # 若重新计算会把缩略图贴到错位的行上
            self._thumb_visible = list(visible)
            if self._running(self._thumb_loader):
                self._thumb_loader.stop()
                self._thumb_pending = (list(visible), token)
                return
            self._start_thumb_loader(visible, token)
        else:
            self._thumb_pending = None

    def _rebuild_list(self, visible):
        """网格/卡片布局：QListWidget + 日期分组头 + 方格照片项。"""
        self._grid.clear()
        self._row_of = {}
        self._header_items = []

        # 日期分界：排序后相邻同日照片为一组，组前插全宽日期头
        groups, prev_key, cur = [], None, []
        for p in visible:
            k = self._date_key(p)
            if prev_key is not None and k != prev_key:
                groups.append((prev_key, cur))
                cur = []
            cur.append(p)
            prev_key = k
        if cur or prev_key is not None:
            groups.append((prev_key, cur))

        vp_w = max(200, self._grid.viewport().width() - 18)

        def _add_header(label, count):
            # 小米相册式日期头：只写「今天 / 昨天 / x月x日」，不加粗、不数张数、更矮更淡
            it = QListWidgetItem("　" + label)
            it.setFlags(Qt.ItemIsEnabled)          # 仅展示：不可选、不可点
            it.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            it.setSizeHint(QSize(vp_w, 26))
            it.setForeground(QColor(235, 235, 245, 105))
            self._grid.addItem(it)
            self._header_items.append(it)

        card = self._layout_mode == LAYOUT_CARD

        def _add_photo(path):
            item = QListWidgetItem()
            item.setData(Qt.UserRole, path)
            item.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
            base = self._thumbs.get(path)
            # 格子贴照片比例、零留白；缩略图未到位先方形兜底，图到达后 _on_thumb 再校正
            item.setSizeHint(self._cell_size(base))
            if not card:
                # 小米照片墙：不在缩略图下方写文件名（靠 tooltip/侧栏看）
                item.setText("")
            stars = _stars_of(path)
            tip = path + (f"\n{'★' * stars}{'☆' * (5 - stars)}" if stars else "")
            td = tagger.cached(path)
            if td:
                bits = []
                if td.get("tags"):
                    bits.append("标签：" + "、".join(td["tags"]))
                if td.get("caption"):
                    bits.append(td["caption"])
                if bits:
                    tip += "\n" + "\n".join(bits)
            item.setToolTip(tip)
            self._grid.addItem(item)
            self._row_of[path] = self._grid.count() - 1
            if base is not None:
                card_time = (self._shoot.get(path) or "")[11:16] if card else ""
                if card:
                    s = self._score_args(path)
                    tgs = self._tags_of(path)
                    bits = [os.path.basename(path)]
                    if s[0] is not None:
                        bits.append(f"{s[0]} 分 · {s[1]}")
                    if tgs:
                        bits.append(" ".join("#" + t for t in tgs[:3]))
                    item.setText("\n".join(bits))
                _fl, _cl = _mark_args(path)
                item.setIcon(QIcon(_decorate(base, _is_fav(path),
                                             *self._score_args(path),
                                             stars=stars, flag=_fl, color=_cl,
                                             canvas_size=QSize(self._canvas_w(), 0),
                                             card_time=card_time,
                                             exported=_is_exported(path))))

        for key, group in groups:
            _add_header(self._date_label(key), len(group))
            for path in group:
                _add_photo(path)

    def _start_thumb_loader(self, paths, token):
        worker = ThumbLoader(self._cache, paths, token, self)
        self._thumb_loader = worker
        worker.thumb_ready.connect(self._on_thumb)
        worker.finished.connect(lambda w=worker: self._on_thumb_finished(w))
        worker.start()

    def _on_thumb_finished(self, worker):
        if self._thumb_loader is worker:
            self._thumb_loader = None
            pending = self._thumb_pending
            self._thumb_pending = None
            worker.deleteLater()
            if pending:
                self._start_thumb_loader(*pending)
        else:
            worker.deleteLater()

    def _on_thumb(self, token, row, data):
        if token != self._token:
            return
        visible = getattr(self, "_thumb_visible", [])
        if row >= len(visible):
            return
        pm = QPixmap()
        pm.loadFromData(data)
        if pm.isNull():
            return
        path = visible[row]
        self._thumbs[path] = pm
        if self._layout_mode == LAYOUT_WATERFALL:
            # 瀑布流：按缩略图自身宽高比生成成品图喂给视图（比例变化自动重排）
            _fl, _cl = _mark_args(path)
            self._wf.set_thumb(path, _decorate_flow(pm, self._thumb_size,
                                                    _is_fav(path),
                                                    *self._score_args(path),
                                                    stars=_stars_of(path),
                                                    flag=_fl, color=_cl,
                                                    exported=_is_exported(path)))
            return
        g_row = self._row_of.get(path, -1)     # 日期分组头会占行，用路径映射行号
        item = self._grid.item(g_row) if g_row >= 0 else None
        if item is not None and item.data(Qt.UserRole) == path:
            card_time = (self._shoot.get(path) or "")[11:16] if self._layout_mode == LAYOUT_CARD else ""
            _fl, _cl = _mark_args(path)
            item.setIcon(QIcon(_decorate(pm, _is_fav(path),
                                        *self._score_args(path),
                                        stars=_stars_of(path),
                                        flag=_fl, color=_cl,
                                        canvas_size=QSize(self._canvas_w(), 0),
                                        card_time=card_time,
                                        exported=_is_exported(path))))
            item.setSizeHint(self._cell_size(pm))   # 图到位：格子贴真实比例，消除兜底留白

    def _refresh_badge(self, path):
        """收藏/星级变化后重画该图角标（当前布局是哪个视图就喂哪个）。"""
        base = self._thumbs.get(path)
        if base is None:
            return
        if self._layout_mode == LAYOUT_WATERFALL:
            _fl, _cl = _mark_args(path)
            self._wf.set_thumb(path, _decorate_flow(base, self._thumb_size,
                                                    _is_fav(path),
                                                    *self._score_args(path),
                                                    stars=_stars_of(path),
                                                    flag=_fl, color=_cl,
                                                    exported=_is_exported(path)))
            return
        for row in range(self._grid.count()):
            item = self._grid.item(row)
            if item is not None and item.data(Qt.UserRole) == path:
                card_time = (self._shoot.get(path) or "")[11:16] if self._layout_mode == LAYOUT_CARD else ""
                _fl, _cl = _mark_args(path)
                item.setIcon(QIcon(_decorate(base, _is_fav(path),
                                             *self._score_args(path),
                                             stars=_stars_of(path),
                                             flag=_fl, color=_cl,
                                             canvas_size=QSize(self._canvas_w(), 0),
                                             card_time=card_time,
                                             exported=_is_exported(path))))
                break

    def _active_path(self):
        """当前焦点照片路径（按布局取自活动视图）。"""
        if self._layout_mode == LAYOUT_WATERFALL:
            return self._wf.current_path()
        item = self._grid.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def _set_rating(self, path, stars):
        """设置/清除人工星级（0=清除），落 photo_marks，同步角标。"""
        stars = max(0, min(5, int(stars)))
        photo_marks.set_stars(path, stars)
        self._refresh_badge(path)
        n = _stars_of(path)
        self._status.setText(f"{'★' * n + '☆' * (5 - n) if n else '已清除星级'} · {os.path.basename(path)}")

    def _set_flag(self, path, flag):
        """设置/清除旗标 pick/reject（photo_marks 持久化），同步角标。

        查看器是模态、关闭时会整体 _rebuild_grid，旗标筛选下的增删由那次重建兜底。
        """
        photo_marks.set_flag(path, flag)
        self._refresh_badge(path)
        self._rebuild_grid_status()

    def _set_color(self, path, color):
        """设置/清除色标（photo_marks 持久化），同步角标。"""
        photo_marks.set_color(path, color)
        self._refresh_badge(path)
        self._rebuild_grid_status()

    def _context_menu(self, pos):
        item = self._grid.itemAt(pos)
        if item is None:
            return
        path = item.data(Qt.UserRole)
        if path:
            self._show_menu(path, self._grid.mapToGlobal(pos))

    def _show_menu(self, path, global_pos):
        """右键菜单（网格与瀑布流共用入口）。"""
        menu = QMenu(self)
        # 多选时作用整批（与 _delete_photos / _show_properties 同款逻辑）
        targets = self._selected_paths()
        if path not in targets:
            targets = [path] if path else []
        all_fav = bool(targets) and all(_is_fav(p) for p in targets)
        act_fav = menu.addAction("取消收藏 ★" if _is_fav(path) else "收藏 ★")
        act_fav_batch = (menu.addAction(f"取消收藏选中的 {len(targets)} 张" if all_fav
                                        else f"收藏选中的 {len(targets)} 张")
                         if len(targets) > 1 else None)
        act_add_album = menu.addAction("加入自建相册…（只记标记，不复制文件）")
        # 正在看某本自建册时，「封面/移除」作用在那本册上；否则作用在所属文件夹册上
        v_cur = getattr(self, "_virtual_current", "")
        album_dir = "" if v_cur else self._album_dir_of(path)
        if v_cur:
            act_cover = menu.addAction(f"设为「{v_cur}」封面")
            act_out_album = menu.addAction(f"从「{v_cur}」中移除")
        else:
            act_cover = (menu.addAction(f"设为「{self._album_name(album_dir)}」封面")
                         if album_dir else None)
            act_out_album = None
        act_rot_cw = menu.addAction("顺时针旋转 90°")
        act_rot_ccw = menu.addAction("逆时针旋转 90°")
        act_props = menu.addAction("查看属性")
        star_menu = menu.addMenu("设星级")
        star_actions = []
        cur = _stars_of(path)
        for n in (0, 1, 2, 3, 4, 5):
            label = "清除星级" if n == 0 else "★" * n + "☆" * (5 - n)
            a = star_menu.addAction(("✓ " if cur == n else "") + label)
            a.setData(n)
            star_actions.append(a)
        gps = self._gps_of(path)
        act_map = menu.addAction(f"在高德地图查看（{location.coord_text(*gps)}）") if gps else None
        act_discard = menu.addAction("移到「已淘汰」")
        menu.addSeparator()
        # 破坏性操作单独隔开，避免与「移到已淘汰」（只移动、可撤销）混在一起。
        if len(targets) > 1:
            act_delete = menu.addAction(f"删除选中的 {len(targets)} 张（移到废纸篓）")
        else:
            act_delete = menu.addAction("删除原文件（移到废纸篓）")
        act_open = menu.addAction("大图预览")
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen is act_map and gps:
            QDesktopServices.openUrl(QUrl(location.map_url(*gps)))
            return
        if chosen in star_actions:
            self._set_rating(path, chosen.data())
        elif chosen is act_fav:
            self._set_favorite(path, not _is_fav(path))
        elif act_fav_batch is not None and chosen is act_fav_batch:
            self._set_favorite_batch(targets, not all_fav)
        elif act_cover is not None and chosen is act_cover:
            if v_cur:
                virtual_albums.set_cover(v_cur, path)
                self._status.setText(f"已把这张设为「{v_cur}」的封面（回到相册簿可见）")
            else:
                self._settings.set_album_meta(album_dir, cover=path)
                self._status.setText(f"已把这张设为「{self._album_name(album_dir)}」的封面"
                                     f"（回到相册簿可见）")
        elif act_out_album is not None and chosen is act_out_album:
            self._remove_from_virtual_album(targets)
        elif chosen is act_add_album:
            self._add_to_virtual_album(targets)
        elif chosen is act_rot_cw:
            self._rotate_photo(path, True)
        elif chosen is act_rot_ccw:
            self._rotate_photo(path, False)
        elif chosen is act_props:
            self._show_properties(clicked_path=path)
        elif chosen is act_discard:
            self._discard(path)
        elif chosen is act_delete:
            self._delete_photos(targets)
        elif chosen is act_open:
            self._open_viewer(path=path)

    # ---------------- 照片属性 ----------------
    def _selected_paths(self):
        """当前选中的照片路径（按视图顺序）。没有选中项时退回当前项。"""
        if self._layout_mode == LAYOUT_WATERFALL:
            paths = self._wf.selected_paths()
            if not paths:
                cur = self._wf.current_path()
                if cur:
                    paths = [cur]
            return paths
        rows = sorted(ix.row() for ix in self._grid.selectedIndexes())
        paths = []
        for r in rows:
            it = self._grid.item(r)
            if it is not None:
                p = it.data(Qt.UserRole)
                if p:
                    paths.append(p)
        if not paths:
            cur = self._grid.currentItem()
            if cur is not None and cur.data(Qt.UserRole):
                paths.append(cur.data(Qt.UserRole))
        return paths

    def _show_properties(self, clicked_path=None):
        """查看属性：多选时看批量汇总（张数/合计大小/时间范围），单选时看详细参数。"""
        paths = self._selected_paths()
        if clicked_path and clicked_path not in paths:
            paths = [clicked_path]
        if not paths:
            QMessageBox.information(self, "查看属性", "请先选中一张照片。")
            return
        from src.app.widgets.photo_properties_dialog import PhotoPropertiesDialog
        dlg = PhotoPropertiesDialog(paths, self.window())
        dlg.exec()

    # ---------------- 轻操作 ----------------
    def _set_favorite(self, path, on):
        photo_marks.set_fav(path, on)
        if self._filter.currentData() == FILTER_FAV and not on:
            # 收藏筛选下取消收藏 → 该图应立即从列表消失
            self._rebuild_grid()
            return
        # 刷新当前视图中该图的角标
        self._refresh_badge(path)
        self._rebuild_grid_status()

    def _set_favorite_batch(self, paths, on):
        """批量收藏/取消收藏（photo_marks 落盘），按当前筛选刷新视图。"""
        for p in paths:
            photo_marks.set_fav(p, on)
        if self._filter.currentData() == FILTER_FAV and not on:
            self._rebuild_grid()      # 收藏筛选下取消收藏 → 这些图应立刻消失
            return
        for p in paths:
            self._refresh_badge(p)
        self._rebuild_grid_status()

    def _album_dir_of(self, path) -> str:
        """这张照片属于相册簿里的哪一册（不在任何一册则返回空串）。

        相册是递归扫描的，所以子目录里的照片也算那一册。
        """
        if not path:
            return ""
        ap = os.path.abspath(path)
        for d in self._album_dirs():
            if ap == d or ap.startswith(d.rstrip(os.sep) + os.sep):
                return d
        return ""

    def _rebuild_grid_status(self):
        visible = self._visible_paths()
        n_fav = sum(1 for p in visible if _is_fav(p))
        n_scored = sum(1 for p in visible if self._score_for(p) is not None)
        self._status.setText(f"{self._root or '未打开'} · {len(visible)} 张"
                             f"（收藏 {n_fav} · 已评分 {n_scored}）" + self._shoot_note())

    def _discard(self, path) -> bool:
        """移到「已淘汰」。返回是否成功（查看器据此决定是否摘除该张）。"""
        if not self._root:
            return False
        box = QMessageBox(self)
        box.setWindowTitle("移到已淘汰")
        box.setIcon(QMessageBox.Question)
        box.setText(f"把这张照片移动到「已淘汰」？\n{os.path.basename(path)}")
        box.setInformativeText("只移动、不删除，可在下方「撤销移出」恢复。")
        box.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        if box.exec() != QMessageBox.Ok:
            return False
        # ⚠️ 基准目录不能盲信 self._root：
        # 相册簿的「全部照片」（胶片视图）里 _root 是个**展示名**（如 "全部照片"，不是路径），
        # 直接用它会让 os.path.join 拼出相对路径 → 在 app 当前工作目录建出
        # 「全部照片/已淘汰/」并把照片搬过去（照片跑丢）。
        # 判据：root 必须是真实存在、且照片确实在它下面的目录；否则按**照片自己所在目录**淘汰。
        base = self._root
        try:
            in_base = (base and os.path.isdir(base)
                       and os.path.abspath(path).startswith(
                           os.path.abspath(base) + os.sep))
        except Exception:
            in_base = False
        if not in_base:
            base = os.path.dirname(path)
        target = os.path.join(base, DISCARD_DIR_NAME)
        rel = os.path.relpath(path, base)
        if rel.startswith(".."):
            rel = os.path.basename(path)
        dst = _unique_path(os.path.join(target, rel))
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                os.rename(path, dst)
            except OSError:
                shutil.move(path, dst)
        except Exception as exc:
            QMessageBox.warning(self, "移动失败", f"{os.path.basename(path)}：{exc}")
            return False
        self._moved.append((path, dst))
        self._undo_btn.setEnabled(True)
        self._undo_btn.setText(f"撤销移出（{len(self._moved)}）")
        if path in self._paths:
            self._paths.remove(path)
        self._thumbs.pop(path, None)
        self._rebuild_grid()
        return True

    def _undo_move(self):
        if not self._moved:
            return
        restored = 0
        remaining = []
        for src, dst in self._moved:
            if not os.path.exists(dst):
                continue
            back = _unique_path(src)
            try:
                os.makedirs(os.path.dirname(back), exist_ok=True)
                try:
                    os.rename(dst, back)
                except OSError:
                    shutil.move(dst, back)
                restored += 1
            except Exception as exc:
                logger.warning("撤销移出失败 %s: %s", dst, exc)
                remaining.append((src, dst))
        self._moved = remaining
        self._undo_btn.setEnabled(bool(self._moved))
        self._undo_btn.setText(f"撤销移出（{len(self._moved)}）" if self._moved else "撤销移出")
        self._status.setText(f"已恢复 {restored} 张到原位置")
        self._open_folder()

    # ---------------- 大图 ----------------
    def _open_viewer(self, path=None):
        if path is None:
            path = self._active_path()
            if path is None and self._layout_mode != LAYOUT_WATERFALL:
                rows = self._grid.selectedIndexes()
                if rows:
                    it = self._grid.item(min(r.row() for r in rows))
                    path = it.data(Qt.UserRole) if it is not None else None
        if not path:
            return
        visible = self._visible_paths()
        flags, colors = {}, {}
        for p in visible:
            f, c = _mark_args(p)
            if f:
                flags[p] = f
            if c:
                colors[p] = c
        dlg = _GalleryViewer(visible, path,
                             {p: True for p in visible if _is_fav(p)},
                             ratings={p: _stars_of(p) for p in visible if _stars_of(p)},
                             flags=flags, colors=colors,
                             parent=self.window())
        dlg.favorite_toggled.connect(self._set_favorite)
        dlg.rating_set.connect(self._set_rating)
        dlg.flag_set.connect(self._set_flag)
        dlg.color_set.connect(self._set_color)
        dlg.discarded.connect(self._discard_from_viewer)
        dlg.delete_requested.connect(self._delete_from_viewer)
        dlg.rotate_requested.connect(self._rotate_from_viewer)
        dlg.setWindowModality(Qt.ApplicationModal)
        dlg.showMaximized()
        dlg.exec()
        self._rebuild_grid()

    def _discard_from_viewer(self, path):
        """大图模式里移出：成功才让查看器摘除该张，失败保留在列表。"""
        if self._discard(path):
            dlg = self.sender()
            if isinstance(dlg, _GalleryViewer):
                dlg.remove_path(path)

    def _delete_from_viewer(self, path):
        """大图模式里删除原文件（移入废纸篓）：成功才让查看器摘除该张。"""
        if self._delete_file(path, parent=self.sender()):
            dlg = self.sender()
            if isinstance(dlg, _GalleryViewer):
                dlg.remove_path(path)

    def _delete_file(self, path, parent=None) -> bool:
        """删除单张原文件（大图查看器 / 右键单张调用）。语义见 `_delete_photos`。"""
        if not path:
            return False
        return self._delete_photos([path], parent) == 1

    def _delete_photos(self, paths, parent=None) -> int:
        """删除原文件 — 支持**多选批量**，全部**移入系统废纸篓**（可「放回原处」）。

        返回实际删除成功的张数。安全约定：
        - 先二次确认，且**默认按钮为「取消」**（防手滑批量删）；
        - 批量确认框会写明**张数**并举例文件名，不让用户误以为是单张；
        - 逐张执行，成功的才从列表摘除；**失败的单独汇总提示**，绝不虚报成功；
        - **只进废纸篓，绝不永久删除**。
        """
        paths = [p for p in (paths or []) if p]
        if not paths:
            return 0
        host = parent if parent is not None else self
        n = len(paths)

        box = QMessageBox(host)
        box.setWindowTitle("删除原文件" + (f"（{n} 张）" if n > 1 else ""))
        box.setIcon(QMessageBox.Warning)
        if n == 1:
            box.setText(f"把这张照片的原文件移入「废纸篓」？\n{os.path.basename(paths[0])}")
        else:
            shown = "、".join(os.path.basename(p) for p in paths[:3])
            tail = "" if n <= 3 else f" 等 {n} 张"
            box.setText(f"把选中的 {n} 张照片的原文件移入「废纸篓」？\n{shown}{tail}")
        box.setInformativeText(
            "文件会从当前文件夹移入废纸篓，之后可从废纸篓「放回原处」恢复；\n"
            "清空废纸篓后才会永久消失。逐张执行，部分失败会单独提示。")
        yes_btn = box.addButton("移入废纸篓", QMessageBox.YesRole)
        cancel_btn = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(cancel_btn)
        box.exec()
        if box.clickedButton() is not yes_btn:
            return 0

        done, failed = [], []
        for p in paths:
            err = trash_file(p)
            if err:
                failed.append((os.path.basename(p), err))
                continue
            done.append(p)
            self._thumbs.pop(p, None)
            if p in self._paths:
                self._paths.remove(p)
        self._rebuild_grid()
        if n == 1:
            if done:
                self._status.setText(
                    f"已删除到废纸篓：{os.path.basename(done[0])}（可从废纸篓放回）")
        else:
            self._status.setText(
                f"已删除 {len(done)}/{n} 张到废纸篓（可从废纸篓放回）")
        if failed:
            detail = "\n".join(f"{name}：{err}" for name, err in failed[:5])
            if len(failed) > 5:
                detail += f"\n……另有 {len(failed) - 5} 项失败"
            QMessageBox.warning(host, f"有 {len(failed)} 张删除失败", detail)
        return len(done)

    def _delete_selection(self):
        """⌘⌫ / Shift+Delete：删除**当前选中**的照片（多选即批量，仍走废纸篓+确认）。"""
        paths = self._selected_paths()
        if paths:
            self._delete_photos(paths)

    def _rotate_from_viewer(self, path, clockwise):
        """大图模式里旋转：成功后让查看器重新解码当前张（缩略图条同步刷新）。"""
        if self._rotate_photo(path, clockwise):
            dlg = self.sender()
            if isinstance(dlg, _GalleryViewer):
                dlg._init_strip()      # 底部小图重新按 mtime 取，换成旋转后的方向
                dlg._show_current()

    def _rotate_photo(self, path, clockwise) -> bool:
        """旋转写回文件；缩略图按 mtime 键控自动失效，重建网格即出新图。"""
        err = _rotate_file(path, clockwise)   # 不用 WaitCursor：见 _export_favorites 注释
        if err:
            QMessageBox.warning(self, "旋转失败", f"{os.path.basename(path)}：{err}")
            return False
        self._thumbs.pop(path, None)
        self._rebuild_grid()
        self._status.setText(
            f"已{'顺' if clockwise else '逆'}时针旋转 90°：{os.path.basename(path)}"
            + f"（共 {len(self._visible_paths())} 张）")
        return True

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self._open_viewer()
            return
        if event.key() == Qt.Key_F:
            path = self._active_path()
            if path:
                self._set_favorite(path, not _is_fav(path))
            return
        if event.key() in (Qt.Key_1, Qt.Key_2, Qt.Key_3, Qt.Key_4, Qt.Key_5, Qt.Key_0):
            path = self._active_path()
            if path:
                stars = int(event.key()) - int(Qt.Key_0)
                self._set_rating(path, stars)
            return
        super().keyPressEvent(event)

    # ---------------- 生命周期 ----------------
    def _active_workers(self):
        """当前仍在运行的后台线程（扫描/拍摄时间/缩略图/标签/GPS/找图）。

        旧实现只看了 `_thumb_loader`，导致扫描或拍摄时间线程还在跑时就关窗，
        closeEvent 误判图库空闲、不等待，线程被中途销毁 →
        「QThread: Destroyed while thread still running」崩溃警告。
        """
        out = []
        for w in (self._scan_worker, self._shoot_worker,
                  self._thumb_loader, self._tag_worker, self._gps_worker,
                  self._faces_worker, self._people_worker):
            if w is None:
                continue
            try:
                if w.isRunning():
                    out.append(w)
            except RuntimeError:
                # 线程已 finished 并被 deleteLater 销毁，但 Python 引用还没清空：
                # 视为已停，避免对已被 C++ 回收的对象调用 isRunning 抛异常崩窗。
                continue
        return out

    def is_running(self) -> bool:
        return bool(self._active_workers())

    def wait_workers(self, timeout_ms: int = 10000) -> bool:
        self._thumb_pending = None
        # 能 stop 的（DirScan/Thumb/Shoot/Tag/Gps）先发停止信号；
        # 无 stop() 的线程靠 wait() 自然结束，不强制杀
        for w in self._active_workers():
            stop = getattr(w, "stop", None)
            if callable(stop):
                stop()
        deadline = time.monotonic() + timeout_ms / 1000
        ok_all = True
        for w in self._active_workers():
            remaining = max(0, int((deadline - time.monotonic()) * 1000))
            if remaining <= 0:
                ok_all = False
                break
            try:
                ok = w.wait(remaining)
            except RuntimeError:
                ok = True      # 等待期间线程自然结束并被回收，视为已退出
            ok_all = ok and ok_all
        # 线程停了 ≠ 收干净。**所有登记过的** worker 都要断信号，包括早已
        # finished 的：它的 queued done 可能还没投递，界面销毁后才投递就 segfault。
        # 只断 _active_workers() 会漏掉这一批（它们已不在 running 列表里）。
        from src.app.workers.worker_cleanup import disconnect_signals
        for w in (self._scan_worker, self._shoot_worker, self._thumb_loader,
                  self._tag_worker, self._gps_worker, self._faces_worker,
                  self._people_worker):
            if w is not None:
                disconnect_signals(w)
        return ok_all and not self.is_running()


class _SideBySideDialog(QDialog):
    """对比视图：2-4 张照片并排（每列独立滚动，窗口可自由缩放）。"""

    PANEL_W = 460

    def __init__(self, paths, scores, stars_map, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._scores = scores
        self._stars_map = stars_map
        self._workers = []
        self._imgs = {}     # id(label) -> (label, PIL)  窗口缩放时重缩放
        self.setWindowTitle(f"对比视图 · {len(self._paths)} 张")
        self.setStyleSheet(
            "QDialog{background:#1C1C1E;color:#FFFFFF;}"
            "QLabel{color:#FFFFFF;background:transparent;}")
        from PySide6.QtWidgets import QApplication as _QApp
        screen = _QApp.primaryScreen().availableGeometry()
        self.resize(min(screen.width() - 80, 240 + 470 * len(self._paths)), 760)
        self.setMinimumSize(560, 460)
        root = QHBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(14)
        for p in self._paths:
            col = QVBoxLayout()
            col.setSpacing(6)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setMinimumWidth(120)
            scroll.setAlignment(Qt.AlignCenter)
            scroll.setStyleSheet(
                "QScrollArea{background:#000000;border:1px solid #38383A;border-radius:10px;}")
            img = QLabel("解码中…")
            img.setAlignment(Qt.AlignCenter)
            img.setMinimumSize(120, 160)
            scroll.setWidget(img)
            col.addWidget(scroll, 1)
            s = scores.get(p)
            stars = "★" * stars_map.get(p, 0)
            cap = QLabel(f"{os.path.basename(p)}"
                         + (f" · {s[0]} 分 {s[1]}" if s else "")
                         + (f" · {stars}" if stars else ""))
            cap.setAlignment(Qt.AlignCenter)
            cap.setWordWrap(True)
            from PySide6.QtWidgets import QSizePolicy
            cap.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            col.addWidget(cap)
            root.addLayout(col, 1)
            self._load(p, img)

        bottom = QHBoxLayout()
        tip = QLabel("Esc 也可关闭")
        tip.setStyleSheet("color:rgba(235,235,245,160);font-size:12px;")
        bottom.addWidget(tip)
        bottom.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.close)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

    def _load(self, path, label):
        class _W(QThread):
            ready = Signal(object, object)
            failed = Signal(object, str)

            def __init__(self, path, tgt):
                super().__init__()
                self._path = path
                self._tgt = tgt

            def run(self):
                im = None
                try:
                    from src.core.image_io import load_image
                    im = load_image(self._path).convert("RGB")
                except Exception as exc:
                    logger.warning("对比视图 load_image 失败 %s：%s: %s",
                                   os.path.basename(self._path), type(exc).__name__, exc)
                    im = None
                if im is None:
                    # Pillow/rawpy 解不了（典型：HEIC，系统解码器支持而 PIL 不支持）：
                    # 退回 QImageReader（macOS 原生可解 HEIC），再失败才报错。
                    try:
                        from PIL import Image
                        from PySide6.QtGui import QImage, QImageReader
                        rd = QImageReader(self._path)
                        rd.setAutoTransform(True)
                        qimg = rd.read()
                        if qimg is None or qimg.isNull():
                            raise ValueError(
                                rd.errorString() or f"Qt 无法读取（格式不支持）: {self._path}")
                        logger.info("对比视图走 QImageReader 兜底成功：%s",
                                    os.path.basename(self._path))
                        # 不能走 PIL.ImageQt：HEIC 解码出的 QImage 格式（如
                        # RGBA8888_Premultiplied）不被 ImageQt 支持，会抛空的
                        # AssertionError（用户侧表现＝对比里 HEIC 仍失败）。
                        # 统一转 RGB888 后用 frombytes 读原始像素，不做格式假设。
                        if qimg.format() != QImage.Format_RGB888:
                            qimg = qimg.convertToFormat(QImage.Format_RGB888)
                        w, h = qimg.width(), qimg.height()
                        raw = bytes(qimg.constBits())
                        im = Image.frombytes("RGB", (w, h), raw, "raw", "RGB",
                                             qimg.bytesPerLine())
                    except Exception as e:
                        logger.warning("对比视图解码失败 %s：%s: %s",
                                       os.path.basename(self._path), type(e).__name__, e)
                        self.failed.emit(self._tgt,
                                         f"{type(e).__name__}: {e or '未知错误'}")
                        return
                im.thumbnail((900, 900))
                self.ready.emit(self._tgt, im)

        w = _W(path, label)
        w.ready.connect(self._on_img)
        w.failed.connect(self._on_img_failed)
        self._workers.append(w)
        w.start()

    def _on_img(self, label, im):
        self._imgs[id(label)] = (label, im)
        self._rescale(label, im)

    def _on_img_failed(self, label, msg):
        label.setWordWrap(True)
        label.setText(f"解码失败：{msg}")

    def _rescale(self, label, im):
        w = max(140, label.width() - 10)
        h = max(180, label.height() - 10)
        data = im.tobytes()
        qimg = QImage(data, im.width, im.height, im.width * 3, QImage.Format_RGB888)
        pm = QPixmap.fromImage(qimg).scaled(
            w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        label.setPixmap(pm)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        for label, im in self._imgs.values():
            self._rescale(label, im)
