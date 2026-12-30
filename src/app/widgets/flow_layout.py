"""流式布局（FlowLayout）：控件按可用宽度自动换行。

为什么需要：图库第三行工具栏塞了十几个控件（筛选/分类/标签/对比/
打标签/排序/布局/缩略图＋提示），用 QHBoxLayout 时宽度不够**不会换行**，
只会把每个控件压扁、最右边的直接被窗口裁掉（实测 960px 下下拉框文字全丢、
按钮只剩图标）。

FlowLayout 在放不下时把后续控件换到下一行，因此任意窗口宽度都不裁切。
实现取自 Qt 官方 FlowLayout 示例，改用 `Qt.Orientations` 显式构造，
并把 `heightForWidth` 暴露给父布局（否则放进 QVBoxLayout 高度会算成 0）。

用法：把控件 `addWidget` 到一个 `FlowLayout`，再把该布局装进一个
**宿主 QWidget**（`QWidget().setLayout(flow)`），把这个宿主加进竖直布局。
宿主 QWidget 会继承布局的 `hasHeightForWidth()`，QVBoxLayout 便能按宽度
正确算出所需高度。
"""
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QSizePolicy


class FlowLayout(QLayout):
    """自动换行的水平流式布局。"""

    def __init__(self, parent=None, margin: int = 0, h_spacing: int = 8,
                 v_spacing: int = 8):
        super().__init__(parent)
        if parent is not None:
            self.setContentsMargins(margin, margin, margin, margin)
        else:
            self.setContentsMargins(margin, margin, margin, margin)
        self._h = h_spacing
        self._v = v_spacing
        self._items: list = []

    # ---- QLayout 接口 ----
    def addItem(self, item):            # noqa: N802 (Qt 命名)
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):            # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):            # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):      # noqa: N802
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self):        # noqa: N802
        return True

    def heightForWidth(self, width):    # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect):        # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self):                 # noqa: N802
        return self.minimumSize()

    def minimumSize(self):              # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    # ---- 核心排布 ----
    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        """两遍算法：先分行（记录每行行高），再按行布置。

        行内**垂直居中**：同一行里控件高矮不一（QLabel 矮、QComboBox/QPushButton 高），
        若都按行顶摆放会"上边缘对齐"，矮标签吊在上面、视觉上下不居中；
        这里把每个控件 y = 行顶 + (行高-控件高)/2，让所有控件中线对齐。
        """
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        avail = max(0, eff.width())

        # 第一遍：分行
        lines: list = []      # 每行 [item, ...]
        heights: list = []    # 每行行高
        cur: list = []
        cur_w = cur_h = 0
        for item in self._items:
            hint = item.sizeHint()
            w, h = hint.width(), hint.height()
            if cur and cur_w + self._h + w > avail:      # 当前行放不下 → 换行
                lines.append(cur)
                heights.append(cur_h)
                cur, cur_w, cur_h = [], 0, 0
            if cur:
                cur_w += self._h
            cur.append(item)
            cur_w += w
            cur_h = max(cur_h, h)
        if cur:
            lines.append(cur)
            heights.append(cur_h)

        # 第二遍：逐行布置，行内垂直居中
        y = eff.y()
        for row, row_h in zip(lines, heights):
            x = eff.x()
            for item in row:
                hint = item.sizeHint()
                dy = (row_h - hint.height()) // 2
                if not test_only:
                    item.setGeometry(QRect(QPoint(x, y + dy), hint))
                x += hint.width() + self._h
            y += row_h + self._v

        if not lines:
            return m.top() + m.bottom()
        return (y - self._v) - rect.y() + m.bottom()


def make_flow_host(flow: FlowLayout, parent=None):
    """把 FlowLayout 装进一个宿主 QWidget 并返回，便于放进竖直布局。

    宿主的最小高度交由 `hasHeightForWidth` 动态给出（QVBoxLayout 支持），
    因此竖直方向不会把工具栏压扁、也不会虚占高度。
    """
    from PySide6.QtWidgets import QWidget

    host = QWidget(parent)
    host.setLayout(flow)
    pol = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
    pol.setHeightForWidth(True)      # 关键：让父布局按宽度动态算高度
    host.setSizePolicy(pol)
    return host


def flow_pair(label: str, *widgets, spacing: int = 8):
    """标签 + 控件绑成一个不可拆分的整体（专给 FlowLayout 用）。

    FlowLayout 按单个控件换行：窄窗口下会出现「布局」标签留在上一行末尾、
    它的下拉框被甩到下一行的情况。打包成一个 QWidget 后整体换行。
    """
    from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget
    box = QWidget()
    box.setObjectName("flowPair")
    box.setStyleSheet("QWidget#flowPair{background:transparent;}")
    h = QHBoxLayout(box)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(spacing)
    h.addWidget(QLabel(label))
    for w in widgets:
        h.addWidget(w)
    return box
