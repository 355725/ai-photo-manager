"""社媒导出对话框：AI 评分精选 → 9:16 & 1:1 双比例裁切预览 → 手动微调 / AI 精修 → 一键批量导出。

流程（对应联动评审确定的设计）：
- 左列：本次分析中评分 ≥ 80 的照片（精选 + 良好），按分数排序；
- 右侧：所选照片的 9:16 / 1:1 裁切预览（本地主体感知建议框，纯 numpy，不联网）；
- 「主体焦点」滑杆可手动微调取景中心；「重新建议」恢复自动建议；
- 「AI 精修裁切」按需调用视觉模型给出更准的框（可选，失败则保留本地建议）；
- 「生成文案」用 GLM/DeepSeek 文本模型，依据该图的 AI 点评生成 标题+正文+话题；
- 底部可设「最多导出张数」，一键批量导出到 <精评目录>/社媒导出/{9:16,1:1}/。
"""
import os
from io import BytesIO

from PySide6.QtCore import Qt, QThread, Signal, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QSlider, QTextEdit,
    QVBoxLayout, QWidget,
)

import numpy as np

from src.config.settings import SettingsManager
from src.core.ai.factory import build_model, build_text_model
from src.core.ai.text_gen import generate_copy
from src.core.export.social_crop import (
    RATIO_KEYS, crop_box_for_focus, ratio_aspect, refine_with_vision, suggest_focus,
)
from src.core.export.social_export import EXPORT_SUBDIR, export_batch, format_copy
from src.core.image_io import load_image
from src.utils.logger import get_logger

logger = get_logger("social_export")

PREVIEW_MAX = 900          # 预览/焦点计算的降采样上限（长边）
_FOCUS_SCALE = 100         # 焦点滑杆刻度（0~100 → 0~1）


# --------------------------------------------------------------------------- #
# 后台工作线程（网络 / 磁盘，避免阻塞界面）
# --------------------------------------------------------------------------- #
class _RefineWorker(QThread):
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, model_id, api_key, base_url, model_override, path, ratios, category,
                 parent=None):
        super().__init__(parent)
        self._m = (model_id, api_key, base_url, model_override)
        self._path = path
        self._ratios = list(ratios)
        self._category = category

    def run(self):
        try:
            model_id, api_key, base_url, model_override = self._m
            model = build_model(model_id, api_key, base_url_override=base_url,
                                model_override=model_override)
            out = {}
            for r in self._ratios:
                box = refine_with_vision(self._path, r, model, self._category)
                if box:
                    out[r] = box
            if out:
                self.done.emit(out)
            else:
                self.failed.emit("AI 未返回有效裁切框，已保留本地建议")
        except Exception as e:  # 网络/鉴权/模型不支持等
            logger.warning("AI 精修裁切失败：%s", e)
            self.failed.emit(str(e))


class _CopyWorker(QThread):
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, model_id, api_key, base_url, model_override, category, review, parent=None):
        super().__init__(parent)
        self._m = (model_id, api_key, base_url, model_override)
        self._category = category
        self._review = review

    def run(self):
        try:
            model_id, api_key, base_url, model_override = self._m
            model = build_text_model(model_id, api_key, base_url_override=base_url,
                                     model_override=model_override)
            self.done.emit(generate_copy(self._category, self._review, model))
        except Exception as e:
            logger.warning("文案生成失败：%s", e)
            self.failed.emit(str(e))


class _ExportWorker(QThread):
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, items, output_dir, copies=None, parent=None):
        super().__init__(parent)
        self._items = items
        self._output_dir = output_dir
        self._copies = dict(copies or {})   # {item_index: copy_dict}

    def run(self):
        try:
            self.done.emit(export_batch(self._items, self._output_dir, copies=self._copies))
        except Exception as e:
            logger.exception("社媒导出失败")
            self.failed.emit(str(e))


# --------------------------------------------------------------------------- #
# 坐标工具：内部统一用「归一化框」(x,y,w,h)∈[0,1]
# --------------------------------------------------------------------------- #
def _to_px(box, w, h):
    x, y, bw, bh = box
    x = max(0, min(int(round(x * w)), w - 1))
    y = max(0, min(int(round(y * h)), h - 1))
    bw = max(1, min(int(round(bw * w)), w - x))
    bh = max(1, min(int(round(bh * h)), h - y))
    return x, y, bw, bh


def _to_norm(box, w, h):
    x, y, bw, bh = box
    return (x / float(w), y / float(h), bw / float(w), bh / float(h))


def _pil_to_pixmap(pil):
    buf = BytesIO()
    pil.convert("RGB").save(buf, format="PNG")
    pm = QPixmap()
    pm.loadFromData(buf.getvalue())
    return pm


class SocialExportDialog(QDialog):
    def __init__(self, picks, output_dir, settings: SettingsManager = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("导出到社媒")
        self.resize(1100, 780)
        self._picks = list(picks or [])
        self._output_dir = output_dir or ""
        self._settings = settings or SettingsManager()
        self._preview = {}       # idx -> 降采样 PIL
        self._dims = {}          # idx -> (full_w, full_h)
        self._boxes = {}         # idx -> {ratio: 归一化框}
        self._focus = {}         # idx -> (fx, fy)  当前
        self._auto_focus = {}    # idx -> (fx, fy)  自动建议
        self._copies = {}        # idx -> {title, body, hashtags}
        self._current = -1
        self._loading = False
        self._refine_worker = None
        self._copy_worker = None
        self._export_worker = None
        self._refine_target = -1
        self._copy_target = -1
        self._loaded = set()
        self._last_skipped = 0
        # 逐张勾选：默认全选（保持「默认全导」的直觉）
        self._checked = set(range(len(self._picks)))
        self._suppress_item_signal = False
        self._build_ui()
        self._populate_list()
        if self._picks:
            self._list.setCurrentRow(0)
        else:
            self._set_status("本次没有评分 ≥ 80 的照片，无可导出内容。")

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        root.addWidget(QLabel("导出到社媒", objectName="pageTitle"))
        hint = QLabel(
            "按 9:16（竖版）与 1:1（方图）批量裁切导出，JPG 质量 90、长边 1440，无水印。"
            "默认取本地「主体感知」建议框，可手动微调或用 AI 精修。"
            "已生成的文案会随导出一起存到 社媒导出/文案/（另有一份合并的 文案汇总.txt）。"
        )
        hint.setObjectName("pageSub")
        hint.setWordWrap(True)
        root.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(16)

        # 左：照片列表（勾选决定导出哪些；默认全选）
        self._list = QListWidget()
        self._list.setFixedWidth(300)
        self._list.setToolTip("勾选要导出的照片（默认全选）")
        self._list.currentRowChanged.connect(self._on_select)
        self._list.itemChanged.connect(self._on_item_changed)
        body.addWidget(self._list)

        # 右：预览 + 控制
        right = QVBoxLayout()
        right.setSpacing(10)

        prev_row = QHBoxLayout()
        prev_row.setSpacing(18)
        self._prev_916 = self._make_preview("9:16 竖版", 216, 384)
        self._prev_11 = self._make_preview("1:1 方图", 288, 288)
        prev_row.addWidget(self._prev_916[0])
        prev_row.addWidget(self._prev_11[0])
        prev_row.addStretch(1)
        right.addLayout(prev_row)

        # 主体焦点微调
        focus_row = QHBoxLayout()
        focus_row.addWidget(QLabel("主体焦点"))
        self._fx = QSlider(Qt.Horizontal)
        self._fx.setRange(0, _FOCUS_SCALE)
        self._fx.setValue(_FOCUS_SCALE // 2)
        self._fx.setFixedWidth(160)
        self._fx.valueChanged.connect(self._on_focus_changed)
        self._fy = QSlider(Qt.Horizontal)
        self._fy.setRange(0, _FOCUS_SCALE)
        self._fy.setValue(_FOCUS_SCALE // 2)
        self._fy.setFixedWidth(160)
        self._fy.valueChanged.connect(self._on_focus_changed)
        focus_row.addWidget(QLabel("左右"))
        focus_row.addWidget(self._fx)
        focus_row.addWidget(QLabel("上下"))
        focus_row.addWidget(self._fy)
        self._btn_reset = QPushButton("重新建议")
        self._btn_reset.clicked.connect(self._reset_focus)
        focus_row.addWidget(self._btn_reset)
        focus_row.addStretch(1)
        right.addLayout(focus_row)

        # AI 操作
        ai_row = QHBoxLayout()
        self._btn_refine = QPushButton("AI 精修裁切")
        self._btn_refine.clicked.connect(self._ai_refine)
        self._btn_copy = QPushButton("生成文案")
        self._btn_copy.clicked.connect(self._gen_copy)
        self._btn_copy_again = QPushButton("重新生成")
        self._btn_copy_again.clicked.connect(self._gen_copy)
        self._btn_copy_again.setEnabled(False)
        self._btn_copy_clip = QPushButton("复制文案")
        self._btn_copy_clip.clicked.connect(self._copy_to_clipboard)
        self._btn_copy_clip.setEnabled(False)
        self._btn_copy_clip.setToolTip("把当前照片的文案复制到剪贴板")
        ai_row.addWidget(self._btn_refine)
        ai_row.addWidget(self._btn_copy)
        ai_row.addWidget(self._btn_copy_again)
        ai_row.addWidget(self._btn_copy_clip)
        ai_row.addStretch(1)
        right.addLayout(ai_row)

        right.addWidget(QLabel("社媒文案（标题 / 正文 / 话题）"))
        self._copy_box = QTextEdit()
        self._copy_box.setReadOnly(True)
        self._copy_box.setFixedHeight(120)
        self._copy_box.setPlaceholderText("点「生成文案」，用评分点评生成文案（需要的 API Key 与视觉模型相同）")
        right.addWidget(self._copy_box)

        right.addStretch(1)
        body.addLayout(right, 1)
        root.addLayout(body, 1)

        # 底部：选择工具 + 导出。
        # 设计决策：用「逐张勾选」取代原来的「最多导出 N 张」——两者语义重叠
        # （勾选是排除、上限是截断），叠在一起用户猜不透最终会导几张。
        # 勾选严格更强：想只导前 N 张就「全选」后取消，或用「仅选 A 级及以上」。
        sel_row = QHBoxLayout()
        sel_row.addWidget(QLabel("导出范围"))
        self._btn_all = QPushButton("全选")
        self._btn_all.clicked.connect(self._check_all)
        self._btn_none = QPushButton("清空")
        self._btn_none.clicked.connect(self._check_none)
        self._btn_grade = QPushButton("仅选 A 级及以上")
        self._btn_grade.setToolTip("只勾选 AI 评为 S / A（≥80 分）的照片")
        self._btn_grade.clicked.connect(self._check_a_grade)
        for b in (self._btn_all, self._btn_none, self._btn_grade):
            sel_row.addWidget(b)
        self._sel_label = QLabel("")
        self._sel_label.setObjectName("pageSub")
        sel_row.addWidget(self._sel_label)
        sel_row.addStretch(1)
        root.addLayout(sel_row)

        foot = QHBoxLayout()
        self._status = QLabel("")
        self._status.setObjectName("pageSub")
        self._status.setWordWrap(True)
        foot.addWidget(self._status, 1)
        self._btn_open = QPushButton("打开导出目录")
        self._btn_open.setEnabled(False)
        self._btn_open.clicked.connect(self._open_dir)
        foot.addWidget(self._btn_open)
        self._btn_export = QPushButton("导出选中")
        self._btn_export.setObjectName("primaryBtn")
        self._btn_export.clicked.connect(self._export)
        foot.addWidget(self._btn_export)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.reject)
        foot.addWidget(close_btn)
        root.addLayout(foot)

    def _make_preview(self, title, box_w, box_h):
        col = QWidget()
        lay = QVBoxLayout(col)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lbl_title = QLabel(title)
        lbl_title.setObjectName("pageSub")
        lbl = QLabel("—")
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setFixedSize(box_w, box_h)
        lbl.setStyleSheet("background:#2C2C2E; color:rgba(235,235,245,160); border:1px solid #38383A;")
        lay.addWidget(lbl_title)
        lay.addWidget(lbl)
        return col, lbl

    # ------------------------------------------------------------ 数据准备
    def _populate_list(self):
        """只写列表文字（不解码图片），保证对话框秒开。每条带复选框，默认勾选。"""
        self._suppress_item_signal = True
        try:
            for i, p in enumerate(self._picks):
                path = p.get("path") or ""
                name = p.get("name") or os.path.basename(path)
                grade = p.get("grade") or ""
                score = p.get("score")
                score_txt = f"{score:.0f} 分" if isinstance(score, (int, float)) else ""
                item = QListWidgetItem(f"{name}\n{score_txt} {grade}".strip())
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked)
                self._list.addItem(item)
        finally:
            self._suppress_item_signal = False
        self._update_sel_label()

    # ---- 导出范围（勾选）----
    def _on_item_changed(self, item):
        if self._suppress_item_signal:
            return
        try:
            row = self._list.row(item)
        except Exception:
            return
        if row < 0:
            return
        if item.checkState() == Qt.Checked:
            self._checked.add(row)
        else:
            self._checked.discard(row)
        self._update_sel_label()

    def _set_checked(self, rows):
        """统一设置勾选状态，避免逐个触发 itemChanged 造成重复刷新。"""
        self._suppress_item_signal = True
        try:
            rows = set(r for r in rows if 0 <= r < self._list.count())
            self._checked = rows
            for r in range(self._list.count()):
                item = self._list.item(r)
                item.setCheckState(Qt.Checked if r in rows else Qt.Unchecked)
        finally:
            self._suppress_item_signal = False
        self._update_sel_label()

    def _check_all(self):
        self._set_checked(range(len(self._picks)))

    def _check_none(self):
        self._set_checked([])

    def _check_a_grade(self):
        """只勾选 S / A（≥80 分）的照片。"""
        self._set_checked(i for i, p in enumerate(self._picks)
                          if (p.get("grade") or "") in ("S", "A"))

    def _update_sel_label(self):
        n, total = len(self._checked), len(self._picks)
        self._sel_label.setText(f"已选 {n} / {total} 张")
        self._btn_export.setText(f"导出选中（{n} 张）" if n else "导出选中")
        self._btn_export.setEnabled(n > 0)
        self._btn_export.setToolTip("" if n else "请先勾选至少一张要导出的照片")

    def _ensure_loaded(self, idx):
        """按需解码该照片的降采样预览，并计算主体焦点与两比例建议框（幂等）。"""
        if idx in self._loaded or idx < 0 or idx >= len(self._picks):
            return
        self._loaded.add(idx)
        p = self._picks[idx]
        path = p.get("path") or ""
        try:
            full = load_image(path)
            fw, fh = full.size
            self._dims[idx] = (fw, fh)
            small = full.copy()
            small.thumbnail((PREVIEW_MAX, PREVIEW_MAX))
            self._preview[idx] = small
            arr = np.asarray(small.convert("RGB"), dtype=np.uint8)
            fx, fy = suggest_focus(arr, p.get("category", ""))
        except Exception as e:
            logger.warning("社媒导出：无法读取 %s：%s", path, e)
            self._dims[idx] = (0, 0)
            self._preview[idx] = None
            fx, fy = 0.5, 0.5
        self._auto_focus[idx] = (fx, fy)
        self._focus[idx] = (fx, fy)
        self._boxes[idx] = self._boxes_for(idx, fx, fy)

    def _boxes_for(self, idx, fx, fy):
        w, h = self._dims.get(idx, (0, 0))
        if not w or not h:
            return {}
        return {r: _to_norm(crop_box_for_focus(w, h, ratio_aspect(r), fx, fy), w, h)
                for r in RATIO_KEYS}

    # ------------------------------------------------------------ 交互
    def _on_select(self, row):
        if row < 0 or row >= len(self._picks):
            return
        self._current = row
        self._ensure_loaded(row)
        self._loading = True
        fx, fy = self._focus.get(row, (0.5, 0.5))
        self._fx.setValue(int(round(fx * _FOCUS_SCALE)))
        self._fy.setValue(int(round(fy * _FOCUS_SCALE)))
        self._loading = False
        self._render_copy()
        self._render_previews()

    def _on_focus_changed(self, _v):
        if self._loading or self._current < 0:
            return
        idx = self._current
        fx = self._fx.value() / float(_FOCUS_SCALE)
        fy = self._fy.value() / float(_FOCUS_SCALE)
        self._focus[idx] = (fx, fy)
        self._boxes[idx] = self._boxes_for(idx, fx, fy)
        self._render_previews()

    def _reset_focus(self):
        idx = self._current
        if idx < 0:
            return
        fx, fy = self._auto_focus.get(idx, (0.5, 0.5))
        self._loading = True
        self._fx.setValue(int(round(fx * _FOCUS_SCALE)))
        self._fy.setValue(int(round(fy * _FOCUS_SCALE)))
        self._loading = False
        self._focus[idx] = (fx, fy)
        self._boxes[idx] = self._boxes_for(idx, fx, fy)
        self._render_previews()

    def _render_previews(self):
        idx = self._current
        if idx < 0:
            return
        pil = self._preview.get(idx)
        for (ratio, (_, lbl)) in (("9:16", self._prev_916), ("1:1", self._prev_11)):
            if pil is None:
                lbl.setText("无法预览")
                continue
            box = self._boxes.get(idx, {}).get(ratio)
            if not box:
                lbl.setText("—")
                continue
            w, h = pil.size
            x, y, bw, bh = _to_px(box, w, h)
            crop = pil.crop((x, y, x + bw, y + bh))
            crop.thumbnail((lbl.width(), lbl.height()))
            lbl.setPixmap(_pil_to_pixmap(crop))

    def _render_copy(self):
        idx = self._current
        data = self._copies.get(idx)
        if not data:
            self._copy_box.setPlainText("")
            self._btn_copy_again.setEnabled(False)
            self._btn_copy_clip.setEnabled(False)
            return
        text = format_copy(data)
        self._copy_box.setPlainText(text)
        self._btn_copy_again.setEnabled(True)
        self._btn_copy_clip.setEnabled(bool(text))

    def _copy_to_clipboard(self):
        text = self._copy_box.toPlainText().strip()
        if not text:
            return
        QApplication.clipboard().setText(text)
        self._set_status("文案已复制到剪贴板。")

    def _set_status(self, msg):
        self._status.setText(msg)

    # ------------------------------------------------------------ AI 动作
    def _vision_args(self):
        s = self._settings
        return (s.get_model_id(), s.get_api_key(), s.get_base_url(), s.get_model_override())

    def _text_args(self):
        # 文案 Key：优先「设置」里的文案专用 Key；没填则沿用视觉 Key（同厂商场景免配置）
        s = self._settings
        return (s.get_text_model_id(), s.get_text_api_key(), s.get_text_base_url(),
                s.get_text_model_override())

    def _ai_refine(self):
        idx = self._current
        if idx < 0:
            return
        p = self._picks[idx]
        model_id, api_key, base, override = self._vision_args()
        if not api_key:
            QMessageBox.warning(self, "未配置 API Key", "请先在「设置」里填写视觉模型 API Key。")
            return
        if self._refine_worker is not None and self._refine_worker.isRunning():
            return
        self._btn_refine.setEnabled(False)
        self._set_status("AI 精修裁切中…")
        self._refine_target = idx
        w = _RefineWorker(model_id, api_key, base, override, p.get("path", ""),
                          RATIO_KEYS, p.get("category", ""), self)
        w.done.connect(self._on_refine_done)
        w.failed.connect(self._on_refine_failed)
        w.finished.connect(lambda ww=w: ww.deleteLater())
        self._refine_worker = w
        w.start()

    def _on_refine_done(self, boxes_px):
        self._btn_refine.setEnabled(True)
        idx = self._refine_target
        w, h = self._dims.get(idx, (0, 0))
        if idx >= 0 and w and h:
            for r, box in boxes_px.items():
                self._boxes[idx][r] = _to_norm(box, w, h)
            # 焦点滑杆同步到新框中心（仅视觉反馈）
            b = self._boxes[idx].get("9:16") or next(iter(self._boxes[idx].values()))
            fx, fy = b[0] + b[2] / 2.0, b[1] + b[3] / 2.0
            self._loading = True
            self._fx.setValue(int(round(fx * _FOCUS_SCALE)))
            self._fy.setValue(int(round(fy * _FOCUS_SCALE)))
            self._loading = False
            if idx == self._current:
                self._render_previews()
        self._set_status("AI 精修完成，已更新裁切框。")

    def _on_refine_failed(self, msg):
        self._btn_refine.setEnabled(True)
        self._set_status(f"AI 精修未生效：{msg}")

    def _gen_copy(self):
        idx = self._current
        if idx < 0:
            return
        p = self._picks[idx]
        model_id, api_key, base, override = self._text_args()
        if not api_key:
            QMessageBox.warning(self, "未配置 API Key",
                                "请先在「设置」里填写视觉 API Key，或单独填写文案 API Key。")
            return
        if self._copy_worker is not None and self._copy_worker.isRunning():
            return
        self._btn_copy.setEnabled(False)
        self._set_status("生成文案中…")
        self._copy_target = idx
        w = _CopyWorker(model_id, api_key, base, override,
                        p.get("category", ""), p.get("ai_review") or p.get("review", ""), self)
        w.done.connect(self._on_copy_done)
        w.failed.connect(self._on_copy_failed)
        w.finished.connect(lambda ww=w: ww.deleteLater())
        self._copy_worker = w
        w.start()

    def _on_copy_done(self, data):
        self._btn_copy.setEnabled(True)
        idx = self._copy_target
        if idx >= 0:
            self._copies[idx] = data
        if idx == self._current:
            self._render_copy()
        self._set_status("文案已生成。")

    def _on_copy_failed(self, msg):
        self._btn_copy.setEnabled(True)
        self._set_status(f"文案生成失败：{msg}")

    # ------------------------------------------------------------ 导出
    def _export(self):
        if not self._picks:
            return
        if self._export_worker is not None and self._export_worker.isRunning():
            return
        targets = sorted(self._checked)          # 只导出勾选的；按列表顺序保持稳定
        if not targets:
            QMessageBox.information(self, "未选择照片", "请先勾选至少要导出的照片。")
            return
        # 未浏览过的照片此刻才按需解码（懒加载）。
        # 不用 setOverrideCursor：Qt 在这台机创建 WaitCursor 会走 CGImageCreate → PAC 异常闪退。
        self._set_status("正在解码选中的照片…")
        QApplication.processEvents()
        for i in targets:
            self._ensure_loaded(i)
        items = []
        copies = {}
        skipped = 0
        for i in targets:
            p = self._picks[i]
            boxes = self._boxes.get(i) or {}
            w, h = self._dims.get(i, (0, 0))
            if not boxes or not w or not h:
                skipped += 1
                continue
            # 注意：items 会跳过不可读的照片，所以文案必须按 **item 下标** 对齐，
            # 不能用 pick 下标（否则一旦中间有跳过的，文案就会张冠李戴）。
            item_idx = len(items)
            items.append({
                "path": p.get("path", ""),
                "name": p.get("name") or os.path.basename(p.get("path", "")),
                "boxes": {r: _to_px(boxes[r], w, h) for r in boxes},
            })
            c = self._copies.get(i)
            if c:
                copies[item_idx] = c
        if not items:
            QMessageBox.warning(self, "无可导出内容", "所选照片都无法读取，无法导出。")
            return
        if not self._output_dir:
            QMessageBox.warning(self, "缺少输出目录", "本次分析没有输出目录，无法确定导出位置。")
            return
        self._last_skipped = skipped
        self._btn_export.setEnabled(False)
        hint = f"，含文案 {len(copies)} 篇" if copies else ""
        self._set_status(f"导出中…（0/{len(items)}{hint}）")
        w = _ExportWorker(items, self._output_dir, copies=copies, parent=self)
        w.done.connect(self._on_export_done)
        w.failed.connect(self._on_export_failed)
        w.finished.connect(lambda ww=w: ww.deleteLater())
        self._export_worker = w
        w.start()

    def _on_export_done(self, res):
        self._update_sel_label()          # 按当前勾选数恢复按钮状态
        self._btn_open.setEnabled(True)
        msg = f"导出完成：成功 {res.get('exported',0)} 张"
        if res.get("failed"):
            msg += f"，失败 {res.get('failed')} 张"
        if self._last_skipped:
            msg += f"，跳过 {self._last_skipped} 张（无法读取）"
        if res.get("copy_count"):
            msg += f"，文案 {res['copy_count']} 篇"
        self._set_status(f"{msg} → {EXPORT_SUBDIR}/（9:16、1:1"
                         + ("、文案" if res.get("copy_count") else "") + "）")
        if res.get("errors"):
            logger.warning("社媒导出部分失败：%s", res["errors"][:5])

    def _on_export_failed(self, msg):
        self._update_sel_label()
        self._set_status(f"导出失败：{msg}")

    def _open_dir(self):
        d = os.path.join(self._output_dir, EXPORT_SUBDIR)
        if os.path.isdir(d):
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    # ------------------------------------------------------------ 收尾
    def closeEvent(self, event):
        from src.app.workers.worker_cleanup import disconnect_signals
        for w in (self._refine_worker, self._copy_worker, self._export_worker):
            if w is not None:
                if w.isRunning():
                    w.wait(5000)
                disconnect_signals(w)
        super().closeEvent(event)
