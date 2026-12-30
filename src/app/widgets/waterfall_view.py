"""瀑布流视图：不等高多列照片墙（QListWidget 的 IconMode 排不出不等高格子，自绘）。

数据由 GalleryPage 喂：set_paths() 给顺序，set_thumb() 给成品图（含角标）。
宽高比直接取自成品图尺寸——缩略图本身按比例生成，无需再读原图尺寸；
比例未知的项先按 3:4 占位，图到了自动重排（每项布局只是一次乘加，
几千张整体重排也在微秒级，不做增量优化）。

只画可见项：每列维护 y 累积表，paintEvent 按列定位可见区间。
交互：点选 / Ctrl(Cmd)+点选 / Shift 范围选、双击/回车开大图、右键转发菜单、
方向键顺序导航。业务动作（收藏/评分/移出…）通过信号交回 GalleryPage。
"""
from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QAbstractScrollArea

BG = QColor("#1C1C1E")        # 与大图预览底色一致，突出画面
PLACE = QColor("#232325")     # 未加载缩略图的占位块
BORDER = QColor("#38383A")
SEL = QColor(236, 237, 239, 230)   # 选中描边（亮白，与主题选中灰呼应但更醒目）

GAP = 12          # 格子间距
MARGIN = 12       # 视口四周留白
RADIUS = 8        # 圆角
DEFAULT_RATIO = 3 / 4   # 缩略图未就绪时的占位高/宽比


class WaterfallView(QAbstractScrollArea):
    """多列不等高照片流。只负责显示与选择，操作经信号交回。"""

    open_requested = Signal(str)              # 双击/回车：path
    context_requested = Signal(str, QPoint)   # 右键：path, 全局坐标
    selection_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._paths = []
        self._pm = {}          # path -> 成品 QPixmap（含角标）
        self._ratio = {}       # path -> h/w（决定格子高度）
        self._rects = {}       # path -> QRect（视口坐标系）
        self._cols = []        # 每列 [(y_top, path)]，y 单调递增，供二分
        self._total_h = 0
        self._col_w = 240
        self._sel = set()
        self._cur = None
        self._anchor = None
        # 缩略图成批到达时，比例变化会触发整墙重排（O(n·列)）。
        # 用单发定时器把多次重排合并成一次，避免 2000 张涌入时重排风暴。
        self._relayout_timer = QTimer(self)
        self._relayout_timer.setSingleShot(True)
        self._relayout_timer.setInterval(60)
        self._relayout_timer.timeout.connect(self._relayout)
        self.setFocusPolicy(Qt.StrongFocus)
        self.viewport().setStyleSheet(f"background:{BG.name()};")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    # ---------------- 数据 ----------------
    def set_paths(self, paths):
        self._relayout_timer.stop()   # 结构性换目录：丢弃待触发的合并重排
        self._paths = list(paths)
        keep = set(self._paths)
        # 只保留仍在列表里的成品图/比例（换目录后自动丢弃旧图，防内存累积）
        self._pm = {p: v for p, v in self._pm.items() if p in keep}
        self._ratio = {p: v for p, v in self._ratio.items() if p in keep}
        self._sel = {p for p in self._sel if p in self._paths}
        if self._cur not in self._paths:
            self._cur = None
        self._anchor = None
        self._relayout()
        self.selection_changed.emit()

    def set_thumb(self, path, pm: QPixmap):
        """喂入成品图（含角标）。比例变化才重排，否则只重绘。"""
        if pm.isNull():
            return
        self._pm[path] = pm
        old = self._ratio.get(path)
        new = pm.height() / max(1, pm.width())
        self._ratio[path] = new
        if old != new:
            # 比例变了：先用旧格子把新图刷出来，重排合并到下一帧（见 _relayout_timer）
            self._relayout_lazy()
            r = self._rects.get(path)
            if r is not None:
                self.viewport().update(r)
        else:
            self.viewport().update()

    def _relayout_lazy(self):
        """合并重排：连续喂图时只在静默 60ms 后重排一次，杜绝重排风暴。"""
        self._relayout_timer.start()

    def drop_path(self, path):
        self._pm.pop(path, None)
        self._ratio.pop(path, None)
        self._sel.discard(path)
        if self._cur == path:
            self._cur = None

    def set_column_width(self, w: int):
        self._relayout_timer.stop()
        self._col_w = max(120, int(w))
        self._relayout()

    # ---------------- 选择 ----------------
    def selected_paths(self):
        return [p for p in self._paths if p in self._sel]

    def current_path(self):
        return self._cur

    def set_current(self, path, scroll=True):
        if path not in self._paths:
            return
        self._cur = path
        self._sel = {path}
        self._anchor = path
        if scroll:
            r = self._rects.get(path)
            if r is not None:
                self._ensure_visible(r)
        self.viewport().update()
        self.selection_changed.emit()

    def clear_selection(self):
        if self._sel or self._cur:
            self._sel.clear()
            self._cur = None
            self.viewport().update()

    def _hit(self, pos: QPoint):
        """视口坐标 → 命中的照片路径（列二分）。"""
        vy = self.verticalScrollBar().value()
        y = pos.y() + vy
        x = pos.x()
        for tops in self._cols:
            if not tops:
                continue
            # 列范围：以第一个格子 x 判断（列等宽等距，横向无滚动）
            first = self._rects.get(tops[0][1])
            if first is None:
                continue
            if not (first.x() <= x < first.x() + first.width() + GAP):
                continue
            lo, hi = 0, len(tops) - 1
            while lo < hi:                      # 找最后一个 y_top <= y
                mid = (lo + hi + 1) // 2
                if tops[mid][0] <= y:
                    lo = mid
                else:
                    hi = mid - 1
            r = self._rects.get(tops[lo][1])
            # 文档坐标 → 视口坐标后再做命中判定
            if r is not None and r.y() - vy <= pos.y() < r.y() - vy + r.height() + GAP // 2:
                return tops[lo][1]
            return None
        return None

    # ---------------- 布局 ----------------
    def _relayout(self):
        vw = self.viewport().width()
        if vw <= 2 * MARGIN or not self._paths:
            self._cols = []
            self._total_h = 0
            self.verticalScrollBar().setRange(0, 0)
            return
        inner = vw - 2 * MARGIN
        n = max(2, (inner + GAP) // (self._col_w + GAP))
        cw = (inner - GAP * (n - 1)) / n
        heights = [MARGIN] * n
        self._rects = {}
        self._cols = [[] for _ in range(n)]
        for p in self._paths:
            c = min(range(n), key=lambda i: heights[i])
            ratio = self._ratio.get(p, DEFAULT_RATIO)
            h = max(60.0, cw * ratio)
            x = MARGIN + c * (cw + GAP)
            y = heights[c]
            self._rects[p] = QRect(int(x), int(y), int(cw), int(h))
            self._cols[c].append((int(y), p))
            heights[c] = y + h + GAP
        self._total_h = int(max(heights) - GAP + MARGIN) if self._paths else 0
        sb = self.verticalScrollBar()
        vh = self.viewport().height()
        sb.setRange(0, max(0, self._total_h - vh))
        sb.setPageStep(max(80, int(vh * 0.9)))
        sb.setSingleStep(60)
        self.viewport().update()

    def _ensure_visible(self, r: QRect):
        sb = self.verticalScrollBar()
        vy = sb.value()
        vh = self.viewport().height()
        if r.y() < vy:
            sb.setValue(r.y() - MARGIN)
        elif r.y() + r.height() > vy + vh:
            sb.setValue(r.y() + r.height() - vh + MARGIN)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    # ---------------- 绘制 ----------------
    def paintEvent(self, event):
        p = QPainter(self.viewport())
        p.fillRect(self.viewport().rect(), BG)
        vy = self.verticalScrollBar().value()
        vh = self.viewport().height()
        top, bottom = vy - GAP, vy + vh + GAP
        p.translate(0, -vy)        # 格子坐标是文档坐标，绘制时整体上移滚动量
        for tops in self._cols:
            if not tops:
                continue
            lo, hi = 0, len(tops) - 1          # 第一个 y_top+h > top 的位置
            while lo < hi:
                mid = (lo + hi) // 2
                y0, p0 = tops[mid]
                r0 = self._rects[p0]
                if y0 + r0.height() >= top:
                    hi = mid
                else:
                    lo = mid + 1
            for y0, path in tops[lo:]:
                r = self._rects.get(path)
                if r is None or y0 > bottom:
                    break
                self._paint_cell(p, path, r)
        p.end()

    def _paint_cell(self, p: QPainter, path, r: QRect):
        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(r, RADIUS, RADIUS)
        p.setClipPath(clip)
        pm = self._pm.get(path)
        if pm is not None:
            p.drawPixmap(r, pm)
        else:
            p.fillRect(r, PLACE)
            p.setPen(BORDER)
            p.drawRect(r.adjusted(0, 0, -1, -1))
        p.restore()
        if path in self._sel:
            p.setRenderHint(QPainter.Antialiasing)
            pen = p.pen()
            pen.setColor(SEL)
            pen.setWidth(2)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -2, -2), RADIUS - 1, RADIUS - 1)
            if path == self._cur:
                pen.setColor(QColor("#FFFFFF"))
                p.setPen(pen)
                p.drawRoundedRect(r.adjusted(0, 0, -1, -1), RADIUS, RADIUS)
        elif path == self._cur:
            p.setRenderHint(QPainter.Antialiasing)
            pen = p.pen()
            pen.setColor(QColor("#8E8E93"))
            pen.setWidth(2)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(0, 0, -1, -1), RADIUS, RADIUS)

    # ---------------- 鼠标 ----------------
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            path = self._hit(event.position().toPoint())
            if path is None:
                if self._sel:
                    self._sel.clear()
                    self._cur = None
                    self.viewport().update()
                    self.selection_changed.emit()
            elif event.modifiers() & Qt.ControlModifier:
                if path in self._sel:
                    self._sel.discard(path)
                else:
                    self._sel.add(path)
                self._cur = path
                self._anchor = path
                self.viewport().update()
                self.selection_changed.emit()
            elif event.modifiers() & Qt.ShiftModifier:
                a = self._paths.index(self._anchor) if self._anchor in self._paths \
                    else self._paths.index(path)
                b = self._paths.index(path)
                lo, hi = min(a, b), max(a, b)
                self._sel = set(self._paths[lo:hi + 1])
                self._cur = path
                self.viewport().update()
                self.selection_changed.emit()
            else:
                self._sel = {path}
                self._cur = path
                self._anchor = path
                self.viewport().update()
                self.selection_changed.emit()
            return
        if event.button() == Qt.RightButton:
            path = self._hit(event.position().toPoint())
            if path is not None:
                if path not in self._sel:
                    self._sel = {path}
                    self._cur = path
                    self.viewport().update()
                    self.selection_changed.emit()
                self.context_requested.emit(path, event.globalPosition().toPoint())
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        path = self._hit(event.position().toPoint())
        if path is not None and event.button() == Qt.LeftButton:
            self.open_requested.emit(path)
            return
        super().mouseDoubleClickEvent(event)

    # ---------------- 键盘 ----------------
    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            if self._cur:
                self.open_requested.emit(self._cur)
            return
        if key in (Qt.Key_Right, Qt.Key_Down, Qt.Key_Left, Qt.Key_Up):
            if self._paths:
                step = 1 if key in (Qt.Key_Right, Qt.Key_Down) else -1
                i = self._paths.index(self._cur) if self._cur in self._paths else -1
                i = max(0, min(len(self._paths) - 1, i + step))
                if event.modifiers() & Qt.ShiftModifier and self._anchor in self._paths:
                    a = self._paths.index(self._anchor)
                    lo, hi = min(a, i), max(a, i)
                    self._sel = set(self._paths[lo:hi + 1])
                else:
                    self._anchor = self._paths[i]
                    self._sel = {self._paths[i]}
                self._cur = self._paths[i]
                r = self._rects.get(self._cur)
                if r is not None:
                    self._ensure_visible(r)
                self.viewport().update()
                self.selection_changed.emit()
            return
        if key == Qt.Key_Home:
            self.set_current(self._paths[0]) if self._paths else None
            return
        if key == Qt.Key_End:
            self.set_current(self._paths[-1]) if self._paths else None
            return
        super().keyPressEvent(event)
        event.ignore()      # 未处理键（F/1-5/X…）冒泡回 GalleryPage 统一处理
