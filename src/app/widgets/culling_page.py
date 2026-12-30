"""选片工作台：选文件夹 → 网格浏览 → 相似组对比 → 预选 → 移出到「已淘汰」。

交互约定（键盘优先，摄影师看片时手不离键盘）：
    P = 保留    X / Delete = 淘汰    U = 取消标记
    方向键移动，双击或空格进入沉浸预览。

所有自动判定都只是「预选」，界面上一键可改；淘汰只移动文件，绝不删除。
"""
import os
import time

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QPushButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from src.app.widgets.file_dialogs import pick_directory
from src.app.widgets.flow_layout import FlowLayout, make_flow_host
from src.app.widgets.home_page import DragDirLineEdit
from src.app.workers.cull_workers import (CullScanWorker, DirScanWorker, JudgeWorker,
                                          NlCullWorker, PreviewLoader, ThumbLoader)
from src.config.settings import SettingsManager
from src.core.culling.session import KEEP, PENDING, REJECT, CullSession
from src.core.culling.thumb_cache import ThumbCache
from src.core.image_io import photo_properties
from src.core.preprocessing.deduplication import DEFAULT_DEDUP_LEVEL
from src.utils.logger import get_logger

logger = get_logger()

ICON = QSize(240, 240)
GRID = QSize(268, 300)
COMPARE_ICON = QSize(92, 92)
COMPARE_GRID = QSize(106, 128)

# 缩略图三档（icon, cell）：cell 在 icon 基础上 +28 宽（留白）/ +60 高（文件名行）。
GRID_PRESETS = {
    "小": (QSize(160, 160), QSize(188, 220)),
    "中": (QSize(240, 240), QSize(268, 300)),
    "大": (QSize(320, 320), QSize(348, 380)),
}

_C_KEEP = QColor("#30D158")
_C_REJECT = QColor("#FF453A")

FILTER_ALL, FILTER_ISSUE = "all", "issue"

CULLING_LEVEL_OPTIONS = [
    ("只查完全重复", "关闭"),
    ("只合并几乎一样", "仅完全重复"),
    ("连拍去重（推荐）", "连拍精简"),
    ("同场景大去重", "同场景去重"),
    ("大扫除", "大扫除"),
]
CULLING_LEVEL_ALIASES = {
    # 旧档位名 → 新语义档位
    "关闭": "关闭",
    "极严": "仅完全重复",
    "严格": "连拍精简",
    "标准": "同场景去重",
    "宽松": "大扫除",
    "极宽": "大扫除",
    # 新档位自身（直通）
    "仅完全重复": "仅完全重复",
    "连拍精简": "连拍精简",
    "同场景去重": "同场景去重",
    "大扫除": "大扫除",
}


def _badge(painter: QPainter, glyph: str, color: QColor, canvas_size: QSize = ICON):
    """右上角画决策角标。"""
    w = h = 30 if canvas_size.height() >= 160 else 24
    x = canvas_size.width() - w - 6
    y = 6
    painter.setPen(Qt.NoPen)
    painter.setBrush(color)
    painter.drawRoundedRect(x, y, w, h, 8, 8)
    lum = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
    painter.setPen(QColor("#1C1C1E") if lum > 140 else QColor("#FFFFFF"))
    f = QFont()
    f.setPixelSize(19 if canvas_size.height() >= 160 else 15)
    f.setBold(True)
    painter.setFont(f)
    painter.drawText(x, y, w, h, Qt.AlignCenter, glyph)


def _decorate(thumb: QPixmap, decision: str, reasons, canvas_size: QSize = ICON) -> QPixmap:
    """在缩略图格子上叠加决策角标。

    改进：原来按比例缩到 (格-12) 再居中，横图/竖图上下留大片黑底，在网格里
    显得小而零散。现在改为**满格裁切铺满**（KeepAspectRatioByExpanding 居中裁边，
    与 Lightroom 网格一致），并加圆角，整墙缩略图观感统一、每张都尽量大。
    """
    canvas = QPixmap(canvas_size)
    canvas.fill(QColor("#1C1C1E"))
    p = QPainter(canvas)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    # 圆角裁剪：先裁再画，边角处也铺满
    path = QPainterPath()
    radius = 14 if canvas_size.height() >= 240 else 10
    path.addRoundedRect(0, 0, canvas.width(), canvas.height(), radius, radius)
    p.setClipPath(path, Qt.IntersectClip)
    scaled = thumb.scaled(canvas.width(), canvas.height(),
                          Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    p.drawPixmap((canvas.width() - scaled.width()) // 2,
                 (canvas.height() - scaled.height()) // 2, scaled)
    p.setClipping(False)

    if decision == KEEP:
        _badge(p, "★", _C_KEEP, canvas_size)
    elif decision == REJECT:
        _badge(p, "×", _C_REJECT, canvas_size)
        p.setPen(QColor(_C_REJECT))
        p.setBrush(Qt.NoBrush)
        p.drawRect(0, 0, canvas_size.width() - 1, canvas_size.height() - 1)
    p.end()
    return canvas


class _ThumbGrid(QListWidget):
    """缩略图网格：1/P 保留 / 2/X 淘汰 / 3/U 取消，双击或空格全屏。"""

    decide = Signal(str)
    zoom = Signal(int)
    preview = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListWidget.IconMode)
        self.setIconSize(ICON)
        self.setGridSize(GRID)
        self.setResizeMode(QListWidget.Adjust)
        self.setMovement(QListWidget.Static)
        self.setWrapping(True)
        self.setSpacing(10)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setTextElideMode(Qt.ElideRight)
        self.setBatchSize(1000)   # 批量设决策/筛选重建时一次布局到位，减少重排卡顿
        # 滚轮步长：Qt 默认一格滚近一整行大缩略图，太快看不清。
        # 单步 ~60px（一格的 1/4），翻页步长保留整屏。
        bar = self.verticalScrollBar()
        bar.setSingleStep(60)
        bar.setPageStep(420)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key_X, Qt.Key_2, Qt.Key_Delete, Qt.Key_Backspace):
            self.decide.emit(REJECT)
        elif key in (Qt.Key_P, Qt.Key_1):
            self.decide.emit(KEEP)
        elif key in (Qt.Key_U, Qt.Key_3):
            self.decide.emit(PENDING)
        elif key in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self.preview.emit()
        else:
            super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if item is not None:
            self.setCurrentItem(item)
            self.zoom.emit(item.data(Qt.UserRole))
            self.preview.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _CompareStrip(QListWidget):
    """当前相似组的横向对比条。"""

    pick = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListWidget.IconMode)
        self.setFlow(QListWidget.LeftToRight)
        self.setWrapping(False)
        self.setMovement(QListWidget.Static)
        self.setResizeMode(QListWidget.Adjust)
        self.setIconSize(COMPARE_ICON)
        self.setGridSize(COMPARE_GRID)
        self.setSpacing(6)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.itemSelectionChanged.connect(self._emit_pick)

    def _emit_pick(self):
        item = self.currentItem()
        if item is not None:
            self.pick.emit(item.data(Qt.UserRole))


class _GroupCompareDialog(QDialog):
    """把当前相似组铺成并排大卡，逐张对比、直接打标记。

    复用选片页的缩略图缓存；缓存没有的照片再按需用 PreviewLoader 解码。
    """

    def __init__(self, page, group_id, parent=None):
        super().__init__(parent)
        self._page = page
        self._session = page._session
        self._group_id = group_id
        self._idxs = page._session.group_items(group_id)
        self._cards = {}
        self._loader = None
        self._load_queue = []
        self._loading_idx = None
        self._token = 0
        self.setWindowTitle(
            f"对比本组 · 第 {group_id + 1} 组 · {len(self._idxs)} 张")
        self.setStyleSheet(
            "QDialog{background:#1C1C1E;color:#FFFFFF;}"
            "QLabel{color:#FFFFFF;background:transparent;}"
            "QPushButton{min-height:26px;}")
        self._build_ui()
        self._refresh_cards()
        self._queue_loads()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)
        head = QLabel("逐张对比，点按钮直接改决定（只移动、不删除）")
        head.setObjectName("pageSub")
        root.addWidget(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea{background:#1C1C1E;border:none;}")
        self._cards_widget = QWidget()
        self._cards_layout = QHBoxLayout(self._cards_widget)
        self._cards_layout.setSpacing(14)
        self._cards_layout.setAlignment(Qt.AlignLeft)
        scroll.setWidget(self._cards_widget)
        root.addWidget(scroll, 1)

        footer = QHBoxLayout()
        footer.addWidget(QLabel("快速设本组留"))
        self._keep_spin = QSpinBox()
        self._keep_spin.setRange(1, max(1, len(self._idxs)))
        self._keep_spin.setValue(self._page._keep_spin.value())
        self._keep_spin.setFixedWidth(54)
        footer.addWidget(self._keep_spin)
        footer.addWidget(QLabel("张"))
        self._judge_btn = QPushButton("AI 裁决")
        self._judge_btn.setToolTip("视觉逐张描述 + 文本对比，推荐本组最佳（N+1 次调用）")
        self._judge_btn.clicked.connect(self._run_judge)
        footer.addWidget(self._judge_btn)
        b_apply = QPushButton("应用")
        b_apply.setObjectName("primaryBtn")
        b_apply.clicked.connect(self._apply_keep)
        footer.addWidget(b_apply)
        footer.addStretch(1)
        b_done = QPushButton("完成")
        b_done.clicked.connect(self.accept)
        footer.addWidget(b_done)
        root.addLayout(footer)

        self.resize(min(1500, 300 * len(self._idxs) + 48), 700)

    def _make_card(self, idx):
        it = self._session.items[idx]
        card = QWidget()
        card.setFixedWidth(280)
        v = QVBoxLayout(card)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        img = QLabel("解码中…")
        img.setAlignment(Qt.AlignCenter)
        img.setStyleSheet("background:#000000;border:1px solid #38383A;border-radius:10px;")
        img.setFixedSize(272, 272)
        v.addWidget(img)
        name = QLabel(it.name)
        name.setWordWrap(True)
        v.addWidget(name)
        status = QLabel()
        v.addWidget(status)
        btns = QHBoxLayout()
        bk = QPushButton("保留")
        bk.clicked.connect(lambda _=None, i=idx: self._decide(i, KEEP))
        br = QPushButton("淘汰")
        br.clicked.connect(lambda _=None, i=idx: self._decide(i, REJECT))
        bu = QPushButton("待定")
        bu.clicked.connect(lambda _=None, i=idx: self._decide(i, PENDING))
        for b in (bk, br, bu):
            btns.addWidget(b)
        v.addLayout(btns)
        self._cards_widget.layout().addWidget(card)
        self._cards[idx] = {"img": img, "status": status}

    def _refresh_cards(self):
        for idx in self._idxs:
            if idx not in self._cards:
                self._make_card(idx)
            it = self._session.items[idx]
            status = self._cards[idx]["status"]
            if it.decision == KEEP:
                status.setText("★ 保留")
                status.setStyleSheet("color:#30D158;font-weight:600;")
            elif it.decision == REJECT:
                status.setText("× 淘汰")
                status.setStyleSheet("color:#FF453A;font-weight:600;")
            else:
                status.setText("待定")
                status.setStyleSheet("color:rgba(235,235,245,160);")
            cached = self._page._thumbs.get(idx)
            if cached is not None and not cached.isNull():
                self._set_card_image(idx, cached)

    def _set_card_image(self, idx, pm):
        if idx not in self._cards:
            return
        img = self._cards[idx]["img"]
        it = self._session.items[idx]
        decorated = _decorate(pm, it.decision, it.reasons, QSize(272, 272))
        img.setPixmap(decorated.scaled(272, 272, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _queue_loads(self):
        if self._loader is not None and self._loader.isRunning():
            return
        for idx in self._idxs:
            if idx in self._page._thumbs:
                continue
            self._load_queue.append(idx)
        self._start_next_load()

    def _start_next_load(self):
        if self._loader is not None and self._loader.isRunning():
            return
        if not self._load_queue:
            return
        idx = self._load_queue.pop(0)
        it = self._session.items[idx]
        cached = self._page._thumbs.get(idx)
        if cached is not None and not cached.isNull():
            self._set_card_image(idx, cached)
            self._start_next_load()
            return
        self._token += 1
        token = self._token
        self._loading_idx = idx
        worker = PreviewLoader(it.rec.path, token, longest=1400, parent=self)
        self._loader = worker
        worker.ready.connect(self._on_ready)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(lambda w=worker: self._on_finished(w))
        worker.start()

    def _on_ready(self, token, data):
        if token != self._token or self._loading_idx is None:
            return
        pm = QPixmap()
        pm.loadFromData(data)
        if pm.isNull():
            return
        self._page._thumbs[self._loading_idx] = pm
        self._set_card_image(self._loading_idx, pm)

    def _on_failed(self, _token, _message):
        pass

    def _on_finished(self, worker):
        if self._loader is worker:
            self._loader = None
            worker.deleteLater()
            self._start_next_load()
        else:
            worker.deleteLater()

    def _decide(self, idx, decision):
        self._page._set_index_decision(idx, decision)
        self._refresh_cards()

    def _run_judge(self):
        if not self._idxs:
            return
        s = self._page._settings
        if not s.get_text_api_key() and not s.get_api_key():
            QMessageBox.warning(self, "AI 裁决", "请先在「设置」里配置 API Key。")
            return
        self._judge_btn.setEnabled(False)
        self._judge_btn.setText("裁决中…")
        items = [(idx, self._session.items[idx].rec.path, self._session.items[idx].name)
                 for idx in self._idxs]
        va = (s.get_model_id(), s.get_api_key(), s.get_base_url(), s.get_model_override())
        ta = (s.get_text_model_id(), s.get_text_api_key(), s.get_text_base_url(),
              s.get_text_model_override())
        w = JudgeWorker(va, ta, items, self)
        w.done.connect(self._on_judge_done)
        w.failed.connect(self._on_judge_failed)
        w.finished.connect(lambda ww=w: ww.deleteLater())
        self._judge_worker = w
        w.start()

    def _on_judge_failed(self, msg):
        self._judge_btn.setEnabled(True)
        self._judge_btn.setText("AI 裁决")
        QMessageBox.warning(self, "AI 裁决", f"裁决失败：{msg}")

    def _on_judge_done(self, _token, winner, reason, descs):
        self._judge_btn.setEnabled(True)
        self._judge_btn.setText("AI 裁决")
        name = self._session.items[winner].name
        box = QMessageBox(self)
        box.setWindowTitle("AI 裁决 · 推荐")
        box.setIcon(QMessageBox.Information)
        others = [self._session.items[i].name for i in self._idxs if i != winner]
        box.setText(f"AI 推荐保留：{name}\n\n理由：{reason}\n\n"
                    f"其余 {len(others)} 张将标记为淘汰（网格里按 3/U 可恢复）。")
        apply_btn = box.addButton("采纳：本组只留它", QMessageBox.AcceptRole)
        box.addButton("算了", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not apply_btn:
            return
        from src.core.culling.session import KEEP, REJECT
        self._page._session.set_decision(winner, KEEP)
        self._page._session.items[winner].auto = False
        for i in self._idxs:
            if i != winner:
                self._page._session.set_decision(i, REJECT)
                self._page._session.items[i].auto = False
        self._refresh_cards()
        self._page._refresh_groups()
        self._page._rebuild_grid()
        self._page._update_status()

    def _apply_keep(self):
        self._page._session.set_group_keep_count(self._group_id, self._keep_spin.value())
        self._page._refresh_groups()
        self._page._rebuild_grid()
        self._page._rebuild_compare()
        self._page._update_status()
        self._refresh_cards()

    def closeEvent(self, event):
        from src.app.workers.worker_cleanup import disconnect_signals
        self._load_queue = []
        # _judge_worker（AI 裁决，网络请求几十秒）原来完全没管：它是本 dialog 的
        # 子对象，关窗时被销毁，运行中的 QThread 会直接崩；信号也会打到已删除窗口。
        workers = (self._loader, getattr(self, "_judge_worker", None))
        for w in workers:
            disconnect_signals(w)
        for w in workers:
            if w is None:
                continue
            try:
                running = w.isRunning()
            except RuntimeError:
                continue
            if running and not w.wait(10000):
                event.ignore()
                return
        event.accept()


class _PreviewDialog(QDialog):
    """沉浸式大图浏览：空格进入，左右切换，P/X/U 决策。"""

    def __init__(self, page, indexes, current_idx, parent=None):
        super().__init__(parent)
        self._page = page
        self._indexes = list(indexes)
        self._pos = max(0, self._indexes.index(current_idx)) if current_idx in self._indexes else 0
        self._loader = None
        self._pending = None
        self._token = 0
        self._pixmap = None
        self.setWindowTitle("预览")
        self.setStyleSheet("QDialog{background:#1C1C1E;color:#FFFFFF;} QLabel{color:#FFFFFF;background:transparent;}")
        self._build_ui()
        self._show_current()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(10)
        self._title = QLabel()
        self._title.setStyleSheet("font-size:18px;font-weight:600;")
        root.addWidget(self._title)
        self._image = QLabel("解码中…")
        self._image.setAlignment(Qt.AlignCenter)
        self._image.setStyleSheet("background:#000000;border:1px solid #38383A;border-radius:12px;")
        root.addWidget(self._image, 1)
        self._meta = QLabel()
        self._meta.setWordWrap(True)
        self._meta.setStyleSheet("color:rgba(235,235,245,160);")
        root.addWidget(self._meta)
        self._hint = QLabel("←/→ 切换 · 1/P 保留 · 2/X 淘汰 · 3/U 取消 · Esc 退出")
        self._hint.setStyleSheet("color:rgba(235,235,245,160);")
        root.addWidget(self._hint)
        self.resize(1400, 900)

    def _current_index(self):
        return self._indexes[self._pos] if self._indexes else None

    def _show_current(self):
        idx = self._current_index()
        if idx is None:
            return
        item = self._page._session.items[idx]
        self._title.setText(f"{item.name} · {self._pos + 1}/{len(self._indexes)}")
        self._meta.setText(self._page._info_text(item).replace("<br>", "\n").replace("<b>", "").replace("</b>", "").replace("<font color='#FF453A'>", "").replace("</font>", ""))
        self._token += 1
        token = self._token
        self._pixmap = None
        self._image.setPixmap(QPixmap())
        self._image.setText("解码中…")
        path = item.rec.path
        if self._loader is not None and self._loader.isRunning():
            self._pending = (path, token)
            return
        self._pending = None
        self._start_loader(path, token)

    def _start_loader(self, path, token):
        worker = PreviewLoader(path, token, longest=2200, parent=self)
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
        self._pixmap = pm
        self._fit()

    def _on_failed(self, token, message):
        if token == self._token:
            self._image.setText(f"无法显示：{message}")

    def _fit(self):
        if self._pixmap is None:
            return
        target = self._image.size() - QSize(12, 12)
        self._image.setPixmap(self._pixmap.scaled(target, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_Escape:
            self.close()
            return
        if key == Qt.Key_Right and self._pos < len(self._indexes) - 1:
            self._pos += 1
            self._page._focus_index(self._current_index())
            self._show_current()
            return
        if key == Qt.Key_Left and self._pos > 0:
            self._pos -= 1
            self._page._focus_index(self._current_index())
            self._show_current()
            return
        if key in (Qt.Key_P, Qt.Key_1):
            self._page._set_index_decision(self._current_index(), KEEP)
            self._show_current()
            return
        if key in (Qt.Key_X, Qt.Key_2, Qt.Key_Delete, Qt.Key_Backspace):
            self._page._set_index_decision(self._current_index(), REJECT)
            self._show_current()
            return
        if key in (Qt.Key_U, Qt.Key_3):
            self._page._set_index_decision(self._current_index(), PENDING)
            self._show_current()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        from src.app.workers.worker_cleanup import disconnect_signals
        self._pending = None
        w = self._loader
        disconnect_signals(w)      # 先断，关窗后残留 queued 信号才不会打到已删除窗口
        if w is not None:
            try:
                if w.isRunning():
                    self._image.setText("正在结束预览…")
                    if not w.wait(10000):
                        event.ignore()
                        return
            except RuntimeError:
                pass
        event.accept()


class CullingPage(QWidget):
    def __init__(self):
        super().__init__()
        self._settings = SettingsManager()
        self._session = CullSession()
        self._cache = ThumbCache(size=400)
        self._token = 0
        self._scan_worker = None
        self._dir_worker = None        # 目录枚举线程（DirScanWorker）
        self._dir_token = 0
        self._thumb_loader = None
        self._thumb_pending = None
        self._preview_loader = None
        self._preview_pending = None
        self._preview_token = 0
        self._preview_pixmap = None
        self._compare_group = None
        self._visible = []
        self._group_filter = None
        self._thumbs = {}
        self._nl_worker = None
        self._build_ui()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(QLabel("选片", objectName="pageTitle"))
        head.addSpacing(10)
        head.addWidget(QLabel("画面优先：先看图，再做决定", objectName="pageSub"))
        head.addStretch(1)
        self._ai_box = QComboBox()
        self._ai_box.addItem("AI 精评：关", False)
        self._ai_box.addItem("AI 精评：开", True)
        self._ai_box.setCurrentIndex(1 if self._settings.get_ai_enabled() else 0)
        self._ai_box.setToolTip("默认关闭。开启后可用视觉模型给「保留」的照片打分，需 API Key 并联网。")
        self._ai_box.currentIndexChanged.connect(self._on_ai_toggled)
        head.addWidget(self._ai_box)
        root.addLayout(head)

        row_path = QHBoxLayout()
        row_path.setSpacing(8)
        self._dir_edit = DragDirLineEdit()
        self._dir_edit.setPlaceholderText("把照片文件夹拖到这里，或点「选择」")
        self._dir_edit.setText(self._settings.get_input_dir())
        row_path.addWidget(self._dir_edit, 1)
        btn_dir = QPushButton("选择")
        btn_dir.clicked.connect(self._choose_dir)
        row_path.addWidget(btn_dir)
        self._scan_btn = QPushButton("扫描")
        self._scan_btn.setObjectName("primaryBtn")
        self._scan_btn.clicked.connect(self._start_scan)
        row_path.addWidget(self._scan_btn)
        self._stop_btn = QPushButton("停止")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self._stop_scan)
        row_path.addWidget(self._stop_btn)
        root.addLayout(row_path)

        row_tools = FlowLayout(h_spacing=8, v_spacing=6)
        row_tools.addWidget(QLabel("相似分组"))
        self._level = QComboBox()
        for label, value in CULLING_LEVEL_OPTIONS:
            self._level.addItem(label, value)
        current_level = CULLING_LEVEL_ALIASES.get(
            self._settings.get_dedup_level(), DEFAULT_DEDUP_LEVEL)
        cur = self._level.findData(current_level)
        self._level.setCurrentIndex(cur if cur >= 0 else self._level.findData(DEFAULT_DEDUP_LEVEL))
        self._level.setToolTip("控制同一场景照片自动归组的力度；越往后，同组照片会越多。")
        self._level.currentIndexChanged.connect(
            lambda i: self._settings.set_dedup_level(self._level.itemData(i)))
        row_tools.addWidget(self._level)

        row_tools.addWidget(QLabel("每组保留"))
        self._keep_spin = QSpinBox()
        self._keep_spin.setRange(1, 9)
        self._keep_spin.setValue(self._settings.get_keep_per_group())
        self._keep_spin.setFixedWidth(56)
        self._keep_spin.valueChanged.connect(self._settings.set_keep_per_group)
        row_tools.addWidget(self._keep_spin)

        row_tools.addWidget(QLabel("筛选"))
        self._filter = QComboBox()
        self._filter.addItem("全部", FILTER_ALL)
        self._filter.addItem("待定", PENDING)
        self._filter.addItem("保留", KEEP)
        self._filter.addItem("淘汰", REJECT)
        self._filter.addItem("有问题", FILTER_ISSUE)
        self._filter.currentIndexChanged.connect(self._rebuild_grid)
        row_tools.addWidget(self._filter)
        row_tools.addWidget(QLabel("空格全屏 · ←/→切换 · 1/2/3 决策", objectName="pageSub"))
        root.addWidget(make_flow_host(row_tools))

        # AI 指挥官：自然语言选片（文本模型读本地结构化数据，不烧视觉额度）
        row_ai = QHBoxLayout()
        row_ai.setSpacing(8)
        row_ai.addWidget(QLabel("AI 指挥官", objectName="groupTitle"))
        self._nl_edit = QLineEdit()
        self._nl_edit.setPlaceholderText(
            "对 AI 下指令，例：「把有雾的全留下，闭眼的淘汰」「每组只留最清晰的一张」")
        self._nl_edit.returnPressed.connect(self._run_nl)
        row_ai.addWidget(self._nl_edit, 1)
        self._nl_btn = QPushButton("AI 执行")
        self._nl_btn.setObjectName("primaryBtn")
        self._nl_btn.clicked.connect(self._run_nl)
        row_ai.addWidget(self._nl_btn)
        root.addLayout(row_ai)

        self._progress = QProgressBar()
        self._progress.setVisible(False)
        self._progress.setTextVisible(True)
        root.addWidget(self._progress)

        split = QSplitter(Qt.Horizontal)

        # 左栏与中/右栏用同一种卡片面板（标题在卡片内、列表透明）：
        # 之前左栏是裸露的深色列表 + 外置标题，三栏层级不统一。
        left = QWidget()
        left.setObjectName("cardPanel")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(10, 10, 10, 10)
        ll.setSpacing(8)
        ll.addWidget(QLabel("相似组", objectName="groupTitle"))
        self._groups = QListWidget()
        self._groups.setObjectName("groupList")
        self._groups.currentItemChanged.connect(self._on_group_picked)
        ll.addWidget(self._groups)
        left.setFixedWidth(190)
        split.addWidget(left)

        # 横向三栏布局：相似组列表(左, 190px) | 照片列表(中, 大头) | 预览+相似组对比(右)。
        # 之前预览区叠在照片列表上方占 5/8 高度，翻选照片很憋屈；横向排版后
        # 照片网格有完整高度可浏览，选中后右侧看大图做决定。
        right = QSplitter(Qt.Horizontal)

        preview_panel = QWidget()
        preview_panel.setObjectName("cardPanel")
        pl = QVBoxLayout(preview_panel)
        pl.setContentsMargins(14, 14, 14, 12)
        pl.setSpacing(8)
        self._preview = QLabel("选中照片后这里显示大图")
        self._preview.setObjectName("previewSurface")
        self._preview.setAlignment(Qt.AlignCenter)
        # 最小尺寸要克制：这里写太大（曾 640×420）会把整个窗口的最小高度
        # 顶到 800+，屏幕扣掉 Dock/菜单栏后装不下 → 窗口缩不矮、底部被 Dock 挡住。
        self._preview.setMinimumSize(320, 220)
        pl.addWidget(self._preview, 1)
        self._compare_title = QLabel("当前相似组")
        pl.addWidget(self._compare_title)
        self._compare_strip = _CompareStrip()
        self._compare_strip.setObjectName("compareStrip")
        self._compare_strip.setFixedHeight(100)
        self._compare_strip.pick.connect(self._focus_index)
        pl.addWidget(self._compare_strip)
        group_btns = FlowLayout(h_spacing=8, v_spacing=6)
        self._keep1_btn = QPushButton("本组留 1 张")
        self._keep1_btn.clicked.connect(lambda: self._apply_group_keep(1))
        self._keep2_btn = QPushButton("本组留 2 张")
        self._keep2_btn.clicked.connect(lambda: self._apply_group_keep(2))
        self._clear_group_btn = QPushButton("清空本组决定")
        self._clear_group_btn.clicked.connect(self._clear_current_group)
        self._compare_btn = QPushButton("对比本组")
        self._compare_btn.clicked.connect(self._open_group_compare)
        for b in (self._keep1_btn, self._keep2_btn, self._clear_group_btn, self._compare_btn):
            group_btns.addWidget(b)
        pl.addWidget(make_flow_host(group_btns))
        self._info = QLabel("")
        self._info.setWordWrap(True)
        self._info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._info.setObjectName("pageSub")
        pl.addWidget(self._info)
        action_row = FlowLayout(h_spacing=8, v_spacing=6)
        b_keep = QPushButton("保留 P")
        b_keep.clicked.connect(lambda: self._decide_selected(KEEP))
        b_rej = QPushButton("淘汰 X")
        b_rej.clicked.connect(lambda: self._decide_selected(REJECT))
        b_undo = QPushButton("取消 U")
        b_undo.clicked.connect(lambda: self._decide_selected(PENDING))
        self._restore_btn = QPushButton("撤销上次移出")
        self._restore_btn.clicked.connect(self._restore_last_move)
        self._ai_btn = QPushButton("AI 精评保留照片")
        self._ai_btn.clicked.connect(self._run_ai)
        # 操作直觉：高频决策（保留/淘汰/取消）在左成组，低频/工具类靠右分离
        for b in (b_keep, b_rej, b_undo, self._restore_btn, self._ai_btn):
            action_row.addWidget(b)
        pl.addWidget(make_flow_host(action_row))

        grid_panel = QWidget()
        grid_panel.setObjectName("cardPanel")
        gl = QVBoxLayout(grid_panel)
        gl.setContentsMargins(12, 12, 12, 12)
        gl.setSpacing(6)
        grid_head = QHBoxLayout()
        grid_head.addWidget(QLabel("照片列表"))
        grid_head.addSpacing(10)
        grid_head.addWidget(QLabel("缩略图", objectName="pageSub"))
        self._size_pick = QComboBox()
        for k in GRID_PRESETS:
            self._size_pick.addItem(k)
        self._size_pick.setCurrentText("中")
        self._size_pick.setToolTip("缩略图大小：小=一屏多张快速扫，大=少张看细节。即时生效。")
        self._size_pick.currentTextChanged.connect(self._set_thumb_size)
        grid_head.addWidget(self._size_pick)
        grid_head.addStretch(1)
        tip = QLabel("双击 / 空格看大图", objectName="pageSub")
        tip.setToolTip("双击照片或按空格进入沉浸预览；←/→ 切换，P 保留，X 淘汰，U 取消")
        grid_head.addWidget(tip)
        gl.addLayout(grid_head)
        self._grid = _ThumbGrid()
        self._grid.decide.connect(self._on_decide)
        self._grid.zoom.connect(self._open_big)
        self._grid.preview.connect(self._open_fullscreen)
        self._grid.itemSelectionChanged.connect(self._on_selection_changed)
        gl.addWidget(self._grid, 1)
        # 布局顺序：照片列表在上（浏览主体，占大头），预览/相似组对比在下。
        # 之前预览区在上占 5/8、照片列表被压在底部只剩 3/8，翻选照片很憋屈。
        right.addWidget(grid_panel)
        right.addWidget(preview_panel)
        right.setStretchFactor(0, 5)
        right.setStretchFactor(1, 3)
        # QSplitter 的 stretchFactor 只在缩放时生效，初始宽度按 sizeHint 分；
        # 预览面板按钮行较宽会把 hint 撑大 → 显式给定 5:3 初始宽度。
        right.setSizes([640, 420])
        # 拖动分割条只改面板尺寸、不改页面尺寸 → 页面的 resizeEvent 不触发，
        # 需要手动重算预览图缩放，否则拖宽预览后图还是老的尺寸。
        right.splitterMoved.connect(lambda *_: self._fit_preview())
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        root.addWidget(split, 1)

        bottom = QHBoxLayout()
        self._status = QLabel("尚未扫描")
        self._status.setObjectName("pageSub")
        bottom.addWidget(self._status, 1)
        self._apply_btn = QPushButton("移出到「已淘汰」")
        self._apply_btn.setObjectName("primaryBtn")
        self._apply_btn.setEnabled(False)
        self._apply_btn.clicked.connect(self._apply)
        bottom.addWidget(self._apply_btn)
        root.addLayout(bottom)

        self._sync_ai_enabled()
        self._sync_group_actions()
        self._sync_restore_enabled()
        self._rebuild_compare()   # 初始未选相似组：隐藏空对比条，把高度让给预览

    # ---------------- 缩略图尺寸 ----------------
    def _set_thumb_size(self, key):
        """切换缩略图三档：改网格格距 + 重画已加载的缩略图（原始图缓存在 _thumbs）。"""
        icon, grid = GRID_PRESETS.get(key, (ICON, GRID))
        self._grid.setIconSize(icon)
        self._grid.setGridSize(grid)
        for row in range(self._grid.count()):
            it = self._grid.item(row)
            if it is not None:
                it.setSizeHint(grid)
        self._repaint_thumbs()

    def _repaint_thumbs(self):
        for row, idx in enumerate(self._visible):
            if idx in self._thumbs:
                self._paint_row(row, idx)

    # ---------------- AI 指挥官 ----------------
    def _run_nl(self):
        command = self._nl_edit.text().strip()
        if not command:
            return
        if not self._session or not self._session.items:
            QMessageBox.information(self, "AI 指挥官", "请先扫描一个照片文件夹。")
            return
        if self._nl_worker is not None and self._nl_worker.isRunning():
            return
        s = self._settings
        self._nl_btn.setEnabled(False)
        self._status.setText("AI 指挥官推演中…")
        w = NlCullWorker(s.get_text_model_id(), s.get_text_api_key(),
                         s.get_text_base_url(), s.get_text_model_override(),
                         command, self._session.items, self)
        w.done.connect(self._on_nl_done)
        w.failed.connect(self._on_nl_failed)
        w.finished.connect(lambda ww=w: ww.deleteLater())
        self._nl_worker = w
        w.start()

    def _on_nl_failed(self, msg):
        self._nl_btn.setEnabled(True)
        self._status.setText(f"AI 指挥官未生效：{msg}")

    def _on_nl_done(self, plan):
        self._nl_btn.setEnabled(True)
        nk, nr = len(plan.get("keep", [])), len(plan.get("reject", []))
        if nk == 0 and nr == 0:
            self._status.setText("AI 指挥官：没有需要调整的照片。")
            return

        def _names(idxs, limit=6):
            return "、".join(self._session.items[i].name for i in idxs[:limit]) + \
                ("…" if len(idxs) > limit else "")

        box = QMessageBox(self)
        box.setWindowTitle("AI 指挥官 · 执行计划")
        box.setIcon(QMessageBox.Question)
        text = (f"{plan.get('comment', '')}\n\n"
                f"保留 {nk} 张：{_names(plan.get('keep', [])) or '—'}\n"
                f"淘汰 {nr} 张：{_names(plan.get('reject', [])) or '—'}\n\n"
                "应用后可用 3/U 键或「取消」按钮逐张撤销。")
        box.setText(text)
        yes = box.addButton("全部应用", QMessageBox.AcceptRole)
        box.addButton("算了", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not yes:
            self._status.setText("AI 指挥官计划已放弃。")
            return
        from src.core.ai.nl_cull import apply_plan
        nk, nr = apply_plan(self._session, plan)
        self._rebuild_grid()
        self._refresh_groups()
        self._compare_group = None
        self._rebuild_compare()
        self._update_status()
        self._sync_group_actions()
        self._status.setText(f"AI 指挥官完成：标记保留 {nk} 张、淘汰 {nr} 张（尚未移出）。")

    # ---------------- 扫描 ----------------
    def _choose_dir(self):
        d = pick_directory(self, "选择照片文件夹", self._dir_edit.text().strip())
        if d:
            self._dir_edit.setText(d)
            self._settings.set_input_dir(d)

    def _start_scan(self):
        folder = self._dir_edit.text().strip()
        if not folder or not os.path.isdir(folder):
            QMessageBox.warning(self, "选择文件夹", "请选择有效的照片文件夹。")
            return
        if self._w_running(self._dir_worker):
            return                       # 目录扫描已在跑，忽略重复点击
        self._settings.set_input_dir(folder)
        # 枚举图片必须放后台：`list_images()` 在主线程扫大目录会假死（实测 3 万张 17.8 秒），
        # 这里复用图库页的 DirScanWorker（iter_images + 进度 + 可取消），枚举完再启动分析线程
        self._dir_token += 1
        token = self._dir_token
        worker = DirScanWorker(folder, exclude_dirs=[os.path.join(folder, "已淘汰")],
                               token=token, parent=self)
        worker.progress.connect(self._on_dir_progress)
        worker.done.connect(lambda t, p, f=folder: self._on_dir_done(t, p, f))
        worker.cancelled.connect(self._on_dir_cancelled)
        worker.finished.connect(lambda w=worker: self._on_dir_thread_finished(w))
        self._dir_worker = worker
        self._progress.setVisible(True)
        self._progress.setRange(0, 0)          # 总数未知：先当忙碌指示
        self._status.setText("正在扫描文件夹…")
        self._scan_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)
        self._restore_btn.setEnabled(False)
        worker.start()

    def _on_dir_progress(self, token, found, _dirs, _current):
        if token != self._dir_token:
            return
        self._status.setText(f"正在扫描文件夹…已找到 {found} 张")

    def _on_dir_done(self, token, paths, folder):
        if token != self._dir_token:
            return
        if not paths:
            self._finish_dir_scan()
            QMessageBox.information(self, "没有照片",
                                    "该文件夹下没有受支持的图片（JPG/PNG/HEIC 之外的普通位图，或 NEF/CR2/ARW/RAF 等 RAW）。")
            return
        self._begin_analysis(folder, paths)

    def _on_dir_cancelled(self, token):
        if token != self._dir_token:
            return
        self._finish_dir_scan()
        self._status.setText("已停止扫描")

    def _finish_dir_scan(self):
        self._progress.setVisible(False)
        self._stop_btn.setEnabled(False)
        self._sync_restore_enabled()

    def _on_dir_thread_finished(self, worker):
        """只在线程实际停止后释放 QThread；分析线程还在跑时不要提前放开「开始」按钮。"""
        if self._dir_worker is worker:
            self._dir_worker = None
            if not self._w_running(self._scan_worker):
                self._scan_btn.setEnabled(True)
        worker.deleteLater()

    def _begin_analysis(self, folder, paths):

        self._session = CullSession(root=folder)
        self._group_filter = None
        self._compare_group = None
        self._thumbs.clear()
        self._preview_token += 1
        self._preview_pending = None
        self._preview_pixmap = None
        self._preview.setPixmap(QPixmap())
        self._preview.setText("选中照片后这里显示大图")
        self._info.setText("")
        self._rebuild_compare()
        self._sync_restore_enabled()
        self._token += 1

        self._scan_worker = CullScanWorker(
            self._session, paths, self._level.currentData(),
            self._keep_spin.value(), parent=self)
        self._scan_worker.progress.connect(self._on_scan_progress)
        self._scan_worker.scan_done.connect(self._on_scan_done)
        self._scan_worker.cancelled.connect(self._on_scan_cancelled)
        self._scan_worker.error.connect(self._on_scan_error)
        self._scan_worker.finished.connect(
            lambda worker=self._scan_worker: self._on_scan_thread_finished(worker))
        self._progress.setVisible(True)
        self._progress.setRange(0, len(paths))
        self._progress.setValue(0)
        self._scan_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)
        self._restore_btn.setEnabled(False)
        self._scan_worker.start()

    def _stop_scan(self):
        for w in (self._scan_worker, self._dir_worker):
            if self._w_running(w):
                w.stop()
        self._stop_btn.setEnabled(False)

    def _on_scan_progress(self, _stage, cur, total, msg):
        self._progress.setMaximum(max(1, total))
        self._progress.setValue(cur)
        self._status.setText(f"扫描中 {cur}/{total}：{msg}")

    def _on_scan_done(self):
        self._finish_scan()
        self._compare_group = self._group_filter
        self._refresh_groups()
        self._rebuild_grid()
        self._rebuild_compare()
        c = self._session.counts()
        self._status.setText(
            f"共 {len(self._session.items)} 张 · 保留 {c[KEEP]} · 淘汰 {c[REJECT]} · "
            f"待定 {c[PENDING]} · 相似组 {len(self._session.groups)}")

    def _on_scan_cancelled(self):
        self._finish_scan()
        self._status.setText("已停止扫描")

    def _on_scan_error(self, msg):
        self._finish_scan()
        QMessageBox.critical(self, "扫描失败", msg)

    def _finish_scan(self):
        self._progress.setVisible(False)
        self._stop_btn.setEnabled(False)
        self._sync_restore_enabled()

    def _on_scan_thread_finished(self, worker):
        """只在线程实际停止后释放 QThread，避免关闭窗口时析构运行中的线程。"""
        if self._scan_worker is worker:
            self._scan_worker = None
            self._scan_btn.setEnabled(True)
        worker.deleteLater()

    # ---------------- 网格 ----------------
    def _visible_indices(self):
        mode = self._filter.currentData()
        out = []
        for i, it in enumerate(self._session.items):
            if self._group_filter is not None and it.group != self._group_filter:
                continue
            if mode == FILTER_ALL:
                ok = True
            elif mode == FILTER_ISSUE:
                ok = bool(it.reasons)
            else:
                ok = it.decision == mode
            if ok:
                out.append(i)
        return out

    def _rebuild_grid(self):
        self._token += 1
        token = self._token
        self._grid.clear()
        self._visible = self._visible_indices()
        paths = []
        for row, idx in enumerate(self._visible):
            it = self._session.items[idx]
            item = QListWidgetItem(it.name)
            item.setData(Qt.UserRole, idx)
            item.setTextAlignment(Qt.AlignHCenter | Qt.AlignBottom)
            item.setSizeHint(self._grid.gridSize())
            item.setToolTip(self._tooltip(it))
            self._grid.addItem(item)
            paths.append(it.rec.path)
            if idx in self._thumbs:
                self._paint_row(row, idx)

        if paths:
            self._queue_thumbs(paths, token)
        else:
            self._thumb_pending = None
            if self._thumb_loader is not None and self._thumb_loader.isRunning():
                self._thumb_loader.stop()
        self._update_status()

    def _queue_thumbs(self, paths, token):
        """始终只跑一条缩略图线程，快速切筛选也不并发解码 RAW。"""
        if self._thumb_loader is not None and self._thumb_loader.isRunning():
            self._thumb_loader.stop()
            self._thumb_pending = (list(paths), token)
            return
        self._start_thumb_loader(paths, token)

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

    @staticmethod
    def _tooltip(it):
        bits = [it.rec.path]
        if it.reasons:
            bits.append("问题：" + "、".join(it.reasons))
        bits.append(f"清晰度 {it.rec.blur:.0f}")
        verdict = (it.rec.exposure or {}).get("verdict", "")
        if verdict:
            bits.append(f"曝光 {verdict}")
        return "\n".join(bits)

    def _on_thumb(self, token, row, data):
        if token != self._token or row >= len(self._visible):
            return
        pm = QPixmap()
        pm.loadFromData(data)
        if pm.isNull():
            return
        idx = self._visible[row]
        self._thumbs[idx] = pm
        self._paint_row(row, idx)
        if self._compare_group is not None and idx in self._session.group_items(self._compare_group):
            self._rebuild_compare()

    def _paint_row(self, row, idx):
        item = self._grid.item(row)
        if item is None:
            return
        it = self._session.items[idx]
        base = self._thumbs.get(idx)
        if base is None:
            return
        item.setIcon(QIcon(_decorate(base, it.decision, it.reasons)))

    # ---------------- 分组 ----------------
    def _refresh_groups(self):
        cur = self._group_filter
        self._groups.blockSignals(True)
        self._groups.clear()
        all_item = QListWidgetItem(f"全部照片 · {len(self._session.items)}")
        all_item.setData(Qt.UserRole, -1)
        self._groups.addItem(all_item)
        for gi, idxs in enumerate(self._session.groups):
            n_keep = sum(1 for i in idxs if self._session.items[i].decision == KEEP)
            n_rej = sum(1 for i in idxs if self._session.items[i].decision == REJECT)
            tag = " · ⚡连拍" if self._session.group_is_burst(gi) else ""
            text = f"第 {gi + 1} 组 · {len(idxs)} 张{tag}"
            if n_keep:
                text += f" · 留 {n_keep}"
            if n_rej:
                text += f" · 淘 {n_rej}"
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, gi)
            self._groups.addItem(item)
        row = 0 if cur is None else cur + 1
        if 0 <= row < self._groups.count():
            self._groups.setCurrentRow(row)
        self._groups.blockSignals(False)

    def _on_group_picked(self, item, _prev):
        if item is None:
            return
        gi = item.data(Qt.UserRole)
        self._group_filter = None if gi == -1 else gi
        self._compare_group = self._group_filter
        self._rebuild_grid()
        self._rebuild_compare()

    def _rebuild_compare(self):
        self._compare_strip.blockSignals(True)
        self._compare_strip.clear()
        group_id = self._compare_group
        if group_id is None:
            self._compare_title.setText("当前相似组")
            # 没选相似组时把空条藏起来，把高度让给大图预览（空条白占 ~135px）
            self._compare_title.setVisible(False)
            self._compare_strip.setVisible(False)
            self._compare_strip.blockSignals(False)
            self._sync_group_actions()
            return
        self._compare_title.setVisible(True)
        self._compare_strip.setVisible(True)

        idxs = self._session.group_items(group_id)
        self._compare_title.setText(f"当前相似组 · 第 {group_id + 1} 组 · {len(idxs)} 张")
        for idx in idxs:
            it = self._session.items[idx]
            item = QListWidgetItem(it.name)
            item.setData(Qt.UserRole, idx)
            item.setSizeHint(COMPARE_GRID)
            item.setTextAlignment(Qt.AlignHCenter | Qt.AlignBottom)
            base = self._thumbs.get(idx)
            if base is not None:
                item.setIcon(QIcon(_decorate(base, it.decision, it.reasons, COMPARE_ICON)))
            self._compare_strip.addItem(item)
        current = self._current_index()
        if current in idxs:
            for row, idx in enumerate(idxs):
                if idx == current:
                    self._compare_strip.setCurrentRow(row)
                    break
        self._compare_strip.blockSignals(False)
        self._sync_group_actions()

    def _sync_group_actions(self):
        enabled = self._compare_group is not None
        for btn in (self._keep1_btn, self._keep2_btn, self._clear_group_btn, self._compare_btn):
            btn.setEnabled(enabled)

    def _apply_group_keep(self, keep_count: int):
        if self._compare_group is None:
            return
        self._session.set_group_keep_count(self._compare_group, keep_count)
        self._refresh_groups()
        self._rebuild_grid()
        self._rebuild_compare()
        self._update_status()

    def _clear_current_group(self):
        if self._compare_group is None:
            return
        self._session.clear_group_decisions(self._compare_group)
        self._refresh_groups()
        self._rebuild_grid()
        self._rebuild_compare()
        self._update_status()

    def _open_group_compare(self):
        """把当前相似组铺成并排大卡逐张对比。"""
        if self._compare_group is None:
            return
        dlg = _GroupCompareDialog(self, self._compare_group, self.window())
        dlg.setWindowModality(Qt.ApplicationModal)
        dlg.exec()
        self._refresh_groups()
        self._rebuild_grid()
        self._rebuild_compare()

    # ---------------- 决策 ----------------
    def _selected_rows(self):
        return sorted({i.row() for i in self._grid.selectedIndexes()})

    def _current_index(self):
        rows = self._selected_rows()
        if len(rows) != 1:
            return None
        row = rows[0]
        if row >= len(self._visible):
            return None
        return self._visible[row]

    def _focus_index(self, idx: int):
        if idx not in self._visible:
            self._group_filter = self._session.items[idx].group if idx < len(self._session.items) else None
            self._refresh_groups()
            if self._filter.currentData() != FILTER_ALL:
                self._filter.setCurrentIndex(self._filter.findData(FILTER_ALL))
            else:
                self._rebuild_grid()
        try:
            row = self._visible.index(idx)
        except ValueError:
            return
        item = self._grid.item(row)
        if item is not None:
            self._grid.setCurrentItem(item)
            self._grid.scrollToItem(item, QAbstractItemView.PositionAtCenter)

    def _set_index_decision(self, idx: int, decision: str):
        self._session.set_decision(idx, decision)
        mode = self._filter.currentData()
        if mode in (PENDING, KEEP, REJECT):
            self._rebuild_grid()
        elif idx in self._visible:
            self._paint_row(self._visible.index(idx), idx)
        self._update_status()
        self._refresh_groups()
        self._rebuild_compare()

    def _navigation_scope(self):
        idx = self._current_index()
        if idx is None:
            return []
        group = self._session.items[idx].group
        if group >= 0:
            return self._session.group_items(group)
        return list(self._visible)

    def _decide_selected(self, decision):
        self._on_decide(decision)

    def _on_decide(self, decision):
        rows = self._selected_rows()
        if not rows:
            return
        mode = self._filter.currentData()
        for row in rows:
            if row >= len(self._visible):
                continue
            idx = self._visible[row]
            self._session.set_decision(idx, decision)
            self._paint_row(row, idx)
        self._update_status()
        self._refresh_groups()
        # 视图按决策筛选时，改完标记就该从当前视图消失
        if mode in (PENDING, KEEP, REJECT):
            self._rebuild_grid()
        self._rebuild_compare()

    def _update_status(self):
        c = self._session.counts()
        self._status.setText(
            f"共 {len(self._session.items)} 张 · 保留 {c[KEEP]} · 淘汰 {c[REJECT]} · "
            f"待定 {c[PENDING]} · 相似组 {len(self._session.groups)}")
        self._apply_btn.setEnabled(c[REJECT] > 0)
        self._apply_btn.setText(f"移出 {c[REJECT]} 张到「已淘汰」")
        self._sync_restore_enabled()

    # ---------------- 预览 ----------------
    def _on_selection_changed(self):
        rows = self._selected_rows()
        if len(rows) != 1:
            self._preview_token += 1
            self._preview_pending = None
            self._preview_pixmap = None
            self._preview.setPixmap(QPixmap())
            self._preview.setText("选中照片后这里显示大图")
            self._info.setText("")
            self._compare_group = self._group_filter
            self._rebuild_compare()
            return
        idx = self._visible[rows[0]]
        it = self._session.items[idx]
        self._compare_group = it.group if it.group >= 0 else self._group_filter
        self._rebuild_compare()
        self._info.setText(self._info_text(it))
        # 完整参数放悬停提示：面板只留两行，高度还给大图
        self._info.setToolTip(self._full_info_text(it).replace("<br>", "\n")
                              .replace("<b>", "").replace("</b>", "")
                              .replace("<font color='#FF453A'>", "").replace("</font>", ""))
        self._load_preview(it.rec.path)

    def _info_text(self, it) -> str:
        """紧凑两行版：把预览面板的高度让给大图。全量参数走 _full_info_text（悬停可见）。"""
        rec = it.rec
        bits = []
        try:
            props = dict(photo_properties(rec.path, meta=rec.meta.exif))
            for k in ("尺寸", "文件大小", "拍摄时间", "相机", "镜头"):
                v = props.get(k)
                if v:
                    bits.append(str(v))
        except Exception:
            pass
        extra = [f"清晰度 {rec.blur:.0f}" + ("（模糊）" if rec.is_blurry else "")]
        verdict = (rec.exposure or {}).get("verdict", "")
        if verdict:
            extra.append(f"曝光 {verdict}")
        if it.reasons:
            extra.append(f"<font color='#FF453A'>问题：{'、'.join(it.reasons)}</font>")
        if it.group >= 0:
            extra.append(f"相似组 第 {it.group + 1} 组")
        return f"<b>{it.name}</b><br>" + " · ".join(bits) + "<br>" + " · ".join(extra)

    def _full_info_text(self, it) -> str:
        """完整参数（多行），用于悬停提示——与图库侧栏/属性对话框同一套渲染。"""
        rec = it.rec
        lines = [f"<b>{it.name}</b>"]
        try:
            props = photo_properties(rec.path, meta=rec.meta.exif)
        except Exception:
            props = []
        for k, v in props:
            if k in ("文件名", "路径"):
                continue
            lines.append(f"{k}：{v}")
        lines.append(f"清晰度 {rec.blur:.0f}"
                     + ("（模糊）" if rec.is_blurry else ""))
        verdict = (rec.exposure or {}).get("verdict", "")
        if verdict:
            lines.append(f"曝光：{verdict}")
        if it.reasons:
            lines.append(f"<font color='#FF453A'>问题：{'、'.join(it.reasons)}</font>")
        if it.group >= 0:
            lines.append(f"相似组：第 {it.group + 1} 组")
        return "<br>".join(lines)

    def _load_preview(self, path):
        self._preview_token += 1
        token = self._preview_token
        self._preview_pixmap = None
        self._preview.setPixmap(QPixmap())
        self._preview.setText("解码中…")
        # RAW 全幅解码可能是秒级任务；快速点选时只保留最新请求，
        # 不同时开多个 LibRaw 解码线程抢 CPU/内存。
        if self._preview_loader is not None and self._preview_loader.isRunning():
            self._preview_pending = (path, token)
            return
        self._preview_pending = None
        self._start_preview(path, token)

    def _start_preview(self, path, token):
        worker = PreviewLoader(path, token, longest=1600, parent=self)
        self._preview_loader = worker
        worker.ready.connect(self._on_preview_ready)
        worker.failed.connect(self._on_preview_failed)
        worker.finished.connect(lambda w=worker: self._on_preview_finished(w))
        worker.start()

    def _on_preview_finished(self, worker):
        if self._preview_loader is worker:
            self._preview_loader = None
            pending = self._preview_pending
            self._preview_pending = None
            worker.deleteLater()
            if pending:
                self._start_preview(*pending)
        else:
            worker.deleteLater()

    def _on_preview_ready(self, token, data):
        if token != self._preview_token:
            return
        pm = QPixmap()
        pm.loadFromData(data)
        if pm.isNull():
            self._preview.setText("无法显示该图片")
            return
        self._preview_pixmap = pm
        self._fit_preview()

    def _on_preview_failed(self, token, message):
        if token == self._preview_token:
            self._preview.setText(f"无法显示：{message}")

    def _fit_preview(self):
        if self._preview_pixmap is None:
            return
        target = self._preview.size() - QSize(8, 8)
        self._preview.setPixmap(self._preview_pixmap.scaled(
            target, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_preview()

    def _open_big(self, idx):
        """把当前照片对齐到网格与主预览。"""
        try:
            row = self._visible.index(idx)
        except ValueError:
            return
        item = self._grid.item(row)
        if item is not None:
            self._grid.setCurrentItem(item)
            self._grid.scrollToItem(item, QAbstractItemView.PositionAtCenter)

    def _open_fullscreen(self):
        idx = self._current_index()
        if idx is None:
            return
        scope = self._navigation_scope()
        if not scope:
            return
        dlg = _PreviewDialog(self, scope, idx, self.window())
        dlg.setWindowModality(Qt.ApplicationModal)
        dlg.showFullScreen()
        dlg.exec()

    def _sync_restore_enabled(self):
        count = self._session.last_move_count()
        self._restore_btn.setEnabled(count > 0)
        self._restore_btn.setText(f"撤销上次移出（{count}）" if count else "撤销上次移出")

    def _restore_last_move(self):
        count = self._session.last_move_count()
        if count <= 0:
            return
        restored, failed = self._session.restore_last_move()
        self._sync_restore_enabled()
        if failed:
            QMessageBox.warning(
                self, "部分恢复失败",
                f"已恢复 {restored} 张，{len(failed)} 张失败：\n"
                + "\n".join(f"{os.path.basename(p)}：{why}" for p, why in failed[:8]))
        else:
            self._status.setText(f"已恢复 {restored} 张到原位置")
        if self._session.root and os.path.isdir(self._session.root):
            self._start_scan()

    # ---------------- 生命周期 ----------------
    @staticmethod
    def _w_running(w) -> bool:
        """安全判断线程是否在跑：已 finished 并被 deleteLater 的线程，
        Python 引用还在但 C++ 对象已回收，直接 isRunning() 会抛 RuntimeError。"""
        if w is None:
            return False
        try:
            return w.isRunning()
        except RuntimeError:
            return False

    def is_running(self) -> bool:
        """是否仍有扫描、缩略图或大图解码线程在运行。"""
        # _nl_worker（AI 指挥官）也必须算进来：否则它在跑时关窗会跳过
        # wait_workers，QThread 被中途销毁而崩溃（wait_workers 已列它，is_running 漏了）。
        return any(self._w_running(w) for w in
                   (self._dir_worker, self._scan_worker, self._thumb_loader,
                    self._preview_loader, getattr(self, "_nl_worker", None)))

    def wait_workers(self, timeout_ms: int = 10000) -> bool:
        """请求停止可中断任务并等待所有线程退出，避免关闭时销毁运行中的 QThread。"""
        from src.app.workers.worker_cleanup import disconnect_signals
        self._thumb_pending = None
        self._preview_pending = None
        # _nl_worker（一句话检索）原来没列进来，收尾时会漏掉
        workers = (self._dir_worker, self._scan_worker, self._thumb_loader,
                   self._preview_loader, self._nl_worker)
        for w in workers:
            if self._w_running(w):
                stop = getattr(w, "stop", None)
                if callable(stop):
                    stop()

        deadline = time.monotonic() + timeout_ms / 1000
        ok_all = True
        for worker in workers:
            if not self._w_running(worker):
                continue
            remaining = max(0, int((deadline - time.monotonic()) * 1000))
            if remaining <= 0:
                ok_all = False
                break
            try:
                ok = worker.wait(remaining)
            except RuntimeError:
                ok = True
            ok_all = ok and ok_all
        # 所有登记过的都要断（含已 finished 的：它们队列里才压着没投递的 done）
        for w in workers:
            disconnect_signals(w)
        return ok_all and not self.is_running()

    # ---------------- AI（可选） ----------------
    def _on_ai_toggled(self, index: int):
        self._settings.set_ai_enabled(bool(self._ai_box.itemData(index)))
        self._sync_ai_enabled()

    def _sync_ai_enabled(self):
        on = self._settings.get_ai_enabled()
        self._ai_btn.setEnabled(on)
        self._ai_btn.setToolTip(
            "用视觉模型给筛选后保留的照片打分，需要 API Key 并联网。"
            if on else "右上角把「AI 评分」切到「开」后可用。")

    def _run_ai(self):
        keep = [it.rec.path for it in self._session.items if it.decision == KEEP]
        if not keep:
            QMessageBox.information(self, "没有保留的照片",
                                    "先把要打分照片标记为「保留」（快捷键 P）。")
            return
        api_key = self._settings.get_api_key()
        if not api_key:
            QMessageBox.warning(self, "需要 API Key",
                                "请先在「设置」中配置视觉模型的 API Key。")
            return
        mw = self.window()
        if not hasattr(mw, "start_analysis"):
            return
        out_dir = os.path.join(self._session.root, "AI显影_精评")
        mw.start_analysis(
            self._settings.get_model_id(), api_key, self._session.root, out_dir,
            len(keep), self._settings.get_model_override(),
            {"dedup_level": "关闭", "archive_all": False},
            self._settings.get_base_url(), image_paths=keep)

    # ---------------- 落地 ----------------
    def _apply(self):
        c = self._session.counts()
        if not c[REJECT]:
            return
        target = self._session.discard_dir()
        box = QMessageBox(self)
        box.setWindowTitle("确认移出")
        box.setIcon(QMessageBox.Question)
        box.setText(f"将把 {c[REJECT]} 张标记为「淘汰」的照片移动到：\n{target}")
        box.setInformativeText("原文件不会被删除，随时可以从「已淘汰」文件夹里拖回来。")
        box.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        if box.exec() != QMessageBox.Ok:
            return

        moved, failed = self._session.apply()
        self._session.drop_missing()
        self._group_filter = None
        self._refresh_groups()
        self._rebuild_grid()
        if failed:
            QMessageBox.warning(
                self, "部分未移动",
                f"成功 {moved} 张，{len(failed)} 张失败：\n"
                + "\n".join(f"{os.path.basename(p)}：{why}" for p, why in failed[:8]))
        else:
            self._status.setText(f"已移出 {moved} 张到「已淘汰」")