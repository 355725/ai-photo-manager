"""首页：软件介绍 / 分析参数（去重档位、精选数量、照片与输出目录） / 开始分析。

API Key 与视觉模型配置已收拢到「设置」弹窗；主页右下角仅显示
当前模型名与连通状态（后台线程 ping）。
"""
import os
import time

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.app.widgets.file_dialogs import pick_directory, pick_files
from src.app.workers.ping_worker import PingWorker
from src.config.models_config import get_preset
from src.config.settings import SettingsManager
from src.core.preprocessing.deduplication import DEDUP_LEVELS, DEFAULT_DEDUP_LEVEL
from src.utils.file_utils import ALL_IMAGE_EXTS
from src.utils.logger import get_logger

logger = get_logger()


class _DnaWorker(QThread):
    """影像人格档案后台线程：聚合本地评分 + 一次文本模型调用。"""
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, model_id, api_key, base_url, override, parent=None):
        super().__init__(parent)
        self._m = (model_id, api_key, base_url, override)

    def run(self):
        try:
            from src.core.ai.dna_profile import generate_dna
            from src.core.ai.factory import build_text_model
            from src.core.ai.score_cache import load_all
            model_id, api_key, base_url, override = self._m
            model = build_text_model(model_id, api_key, base_url_override=base_url,
                                     model_override=override)
            self.done.emit(generate_dna(load_all(), model))
        except Exception as e:
            logger.warning("影像人格档案生成失败：%s", e)
            self.failed.emit(str(e))
from src.utils.logger import get_logger

logger = get_logger()


class DragDirLineEdit(QLineEdit):
    """支持把文件夹直接拖进来填路径；非文件夹或非本地路径拒绝。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QDragEnterEvent):
        md = event.mimeData()
        if md.hasUrls() and any(u.isLocalFile() for u in md.urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent):
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            p = url.toLocalFile()
            if os.path.isdir(p):
                self.setText(p)
                event.acceptProposedAction()
                return
        event.ignore()


class HomePage(QWidget):
    goto_settings = Signal()   # 首页设置按钮 → 主窗口切到设置页
    def __init__(self):
        super().__init__()
        self._settings = SettingsManager()
        self._ping_worker = None
        self._dna_worker = None
        # 已持久化的输出目录 = 用户曾经手动选择过；启动时若非空则视为用户已锁定
        self._out_modified = bool(self._settings.get_output_dir())
        # 程序化设置 _out_edit 文本时设 True，抑制「用户输入」标记
        self._setting_out = False
        self._build_ui()
        # 默认入口是本地「选片」；模型连通性仅在用户打开 AI 精评页时探测，
        # 避免纯本地整理照片时产生无意义的联网请求。

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(0)
        root.setAlignment(Qt.AlignTop | Qt.AlignHCenter)

        # 把整页内容收进一个「居中、限宽」的容器，避免宽窗口下表单被拉得
        # 又宽又空。内容最大宽度 840，超出部分留白居中。
        content = QWidget(self)
        content.setMaximumWidth(840)
        pol = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        content.setSizePolicy(pol)
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(18)
        root.addWidget(content)

        header = QHBoxLayout()
        header.addWidget(QLabel("AI显影", objectName="pageTitle"))
        header.addStretch(1)
        btn_dna = QPushButton("影像人格档案")
        btn_dna.setToolTip("聚合你全部历史 AI 评分，生成一份科幻风「摄影人格档案」（1 次文本调用）")
        btn_dna.clicked.connect(self._gen_dna)
        header.addWidget(btn_dna)
        btn_settings = QPushButton("设置")
        btn_settings.setObjectName("settingsBtn")
        btn_settings.clicked.connect(self._open_settings)
        header.addWidget(btn_settings)
        cv.addLayout(header)

        cv.addWidget(QLabel("从海量照片中，挑出值得发布的少数精品，并告诉你如何修。", objectName="pageSub"))

        row_dedup = QHBoxLayout()
        row_dedup.addWidget(QLabel("去重强度"))
        self._dedup = QComboBox()
        for level in DEDUP_LEVELS:
            self._dedup.addItem(level, level)
        idx = self._dedup.findData(self._settings.get_dedup_level())
        self._dedup.setCurrentIndex(idx if idx >= 0 else 0)
        self._dedup.currentIndexChanged.connect(
            lambda i: self._settings.set_dedup_level(self._dedup.itemData(i))
        )
        row_dedup.addWidget(self._dedup)
        row_dedup.addWidget(QLabel("越严只去极相似，越宽会去除更多连拍/同场景", objectName="pageSub"))
        row_dedup.addStretch(1)
        cv.addLayout(row_dedup)

        row_top = QHBoxLayout()
        row_top.addWidget(QLabel("精选数量"))
        self._top_spin = QSpinBox()
        self._top_spin.setObjectName("topSpin")
        self._top_spin.setRange(3, 50)
        self._top_spin.setValue(10)
        self._top_spin.setSingleStep(1)
        # 直接键盘输入更顺手（拖箭头 / 滚轮只是补充）
        self._top_spin.setKeyboardTracking(False)
        self._top_spin.setAccelerated(True)
        self._top_spin.setFixedWidth(120)
        row_top.addWidget(self._top_spin)
        row_top.addWidget(QLabel("可直接输入数字（3-50），或用上下箭头调整",
                                objectName="pageSub"))
        row_top.addStretch(1)
        cv.addLayout(row_top)

        row_in = QHBoxLayout()
        row_in.addWidget(QLabel("照片文件夹"))
        self._in_edit = DragDirLineEdit()
        self._in_edit.setPlaceholderText("可拖拽文件夹到此处，或点击「选择」")
        self._in_edit.setText(self._settings.get_input_dir())
        self._in_edit.textChanged.connect(self._on_in_changed)
        btn_in = QPushButton("选择")
        btn_in.clicked.connect(self._choose_input)
        row_in.addWidget(self._in_edit)
        row_in.addWidget(btn_in)
        cv.addLayout(row_in)

        row_out = QHBoxLayout()
        row_out.addWidget(QLabel("输出目录"))
        self._out_edit = QLineEdit()
        self._out_edit.setPlaceholderText("留空自动生成：照片文件夹/AI显影_YYYYMMDD_HHMMSS/")
        self._out_edit.setText(self._settings.get_output_dir())
        self._out_edit.textChanged.connect(self._on_out_changed)
        btn_out = QPushButton("另选")
        btn_out.clicked.connect(self._choose_output)
        row_out.addWidget(self._out_edit)
        row_out.addWidget(btn_out)
        cv.addLayout(row_out)

        # ---- 归档 / 重命名开关 ----
        row_opts = QHBoxLayout()
        self._cb_archive = QCheckBox("归档全部照片（精选/普通/废片/去重）")
        self._cb_archive.setChecked(self._settings.get_archive_all())
        self._cb_archive.toggled.connect(self._settings.set_archive_all)
        self._cb_structure = QCheckBox("保留原文件夹结构")
        self._cb_structure.setChecked(self._settings.get_keep_structure())
        self._cb_structure.toggled.connect(self._settings.set_keep_structure)
        self._cb_rename = QCheckBox("自动重命名（特质-拍摄时间）")
        self._cb_rename.setChecked(self._settings.get_auto_rename())
        self._cb_rename.toggled.connect(self._settings.set_auto_rename)
        row_opts.addWidget(self._cb_archive)
        row_opts.addWidget(self._cb_structure)
        row_opts.addWidget(self._cb_rename)
        row_opts.addStretch(1)
        cv.addLayout(row_opts)

        cv.addStretch(1)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self._model_status = QLabel("模型 · 检测中…", objectName="modelStatus")
        self._model_status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        bottom.addWidget(self._model_status)
        self._quick_btn = QPushButton("快速选片（最多6张）")
        self._quick_btn.setToolTip("选 1–6 张照片，快速比较评分并选出最佳一张；不归档、不生成报告")
        self._quick_btn.clicked.connect(self._on_quick_review)
        bottom.addWidget(self._quick_btn)
        self._start_btn = QPushButton("开始分析")
        self._start_btn.setObjectName("primaryBtn")
        self._start_btn.clicked.connect(self._on_start)
        bottom.addWidget(self._start_btn)
        cv.addLayout(bottom)

    def set_analyzing(self, busy: bool):
        """分析进行中禁用所有启动入口，避免并发写入同一份结果。"""
        self._start_btn.setEnabled(not busy)
        self._quick_btn.setEnabled(not busy)

    # ---- 设置 / 模型状态 ----
    def _gen_dna(self):
        """影像人格档案：聚合历史评分 → 文本模型一次调用 → 打开 HTML。"""
        if getattr(self, "_dna_worker", None) is not None and self._dna_worker.isRunning():
            return
        s = self._settings
        if not s.get_text_api_key():
            QMessageBox.warning(self, "影像人格档案",
                                "请先在「设置」里配置 API Key（视觉或文案任一）。")
            return
        self._dna_btn.setEnabled(False)
        w = _DnaWorker(s.get_text_model_id(), s.get_text_api_key(),
                       s.get_text_base_url(), s.get_text_model_override(), self)
        w.done.connect(self._on_dna_done)
        w.failed.connect(self._on_dna_failed)
        w.finished.connect(lambda ww=w: ww.deleteLater())
        self._dna_worker = w
        w.start()

    def _on_dna_done(self, html):
        self._dna_btn.setEnabled(True)
        out = os.path.join(
            os.path.expanduser("~/Desktop"),
            f"AI显影_影像人格档案_{time.strftime('%Y%m%d_%H%M%S')}.html")
        try:
            with open(out, "w", encoding="utf-8") as f:
                f.write(html)
        except OSError as exc:
            QMessageBox.critical(self, "影像人格档案", f"保存失败：{exc}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(out))
        QMessageBox.information(self, "影像人格档案",
                                f"档案已生成：\n{out}\n\n已尝试在浏览器中打开。")

    def _on_dna_failed(self, msg):
        self._dna_btn.setEnabled(True)
        QMessageBox.warning(self, "影像人格档案", f"生成失败：{msg}")

    def _open_settings(self):
        # 设置已升级为侧栏页面（统一入口）；这里发信号让主窗口切过去
        self.goto_settings.emit()

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_ping()

    def _model_display_name(self) -> str:
        mid = self._settings.get_model_id()
        preset = get_preset(mid)
        override = self._settings.get_model_override()
        model = override or preset.get("default_model", "")
        name = preset.get("name", mid)
        return f"{name} · {model}" if model else name

    def _refresh_ping(self):
        if self._ping_worker is not None:
            return
        self._model_status.setText("模型 · 检测中…")
        self._ping_worker = PingWorker(
            self._settings.get_model_id(),
            self._settings.get_api_key(),
            self._settings.get_base_url(),
            self._settings.get_model_override(),
        )
        self._ping_worker.done.connect(self._on_ping_done)
        self._ping_worker.start()

    def _on_ping_done(self, ok, ms, detail):
        model = self._model_display_name()
        if ok:
            self._model_status.setText(f"{model} ｜ ● 已连接 {ms}ms")
        else:
            self._model_status.setText(f"{model} ｜ ○ 未连接")
            self._model_status.setToolTip(detail)
        self._ping_worker.deleteLater()
        self._ping_worker = None

    def is_busy(self) -> bool:
        """关窗前判断：连通性探测或「影像人格档案」生成是否还在跑。

        `_dna_worker`（文本模型一次调用，可能几十秒）原来不在收尾名单里：它在跑时
        关窗会被直接放行，线程被销毁 →「QThread: Destroyed while thread is still running」。
        """
        for w in (self._ping_worker, self._dna_worker):
            if w is None:
                continue
            try:
                if w.isRunning():
                    return True
            except RuntimeError:
                continue
        return False

    def wait_workers(self, timeout_ms: int = 10000) -> bool:
        """关闭应用前等待探测/档案线程收尾，并断开信号（防迟到信号碰已删控件）。"""
        from src.app.workers.worker_cleanup import disconnect_signals
        ok_all = True
        for w in (self._ping_worker, self._dna_worker):
            if w is None:
                continue
            try:
                if w.isRunning():
                    ok_all = w.wait(timeout_ms) and ok_all
            except RuntimeError:
                pass
            disconnect_signals(w)
        self._ping_worker = None
        self._dna_worker = None
        return ok_all and not self.is_busy()

    # ---- 目录选择 + 自动默认输出 ----
    def _choose_input(self):
        d = pick_directory(self, "选择照片文件夹", self._in_edit.text().strip())
        if d:
            self._in_edit.setText(d)
            self._settings.set_input_dir(d)

    def _choose_output(self):
        d = pick_directory(self, "选择输出目录", self._out_edit.text().strip())
        if d:
            self._out_modified = True
            self._setting_out = True
            self._out_edit.setText(d)
            self._setting_out = False
            self._settings.set_output_dir(d)

    def _on_in_changed(self, _text: str):
        # 照片目录改变时，若输出目录未被用户手动锁定，刷新预览
        self._refresh_out_preview()

    def _on_out_changed(self, _text: str):
        # 用户在输出框里打字 → 视为手动锁定
        if not self._setting_out:
            self._out_modified = True

    def _refresh_out_preview(self):
        if self._out_modified:
            return
        default = self._default_out_dir()
        if not default:
            return
        self._setting_out = True
        self._out_edit.setText(default)
        self._setting_out = False

    def _default_out_dir(self) -> str:
        in_dir = self._in_edit.text().strip()
        if not in_dir:
            return ""
        ts = time.strftime("%Y%m%d_%H%M%S")
        return os.path.join(in_dir, f"AI显影_{ts}")

    def _resolve_out_dir(self) -> str:
        """返回本次分析实际使用的输出目录：用户填的优先；否则自动按照片文件夹 + 时间戳生成。"""
        out = self._out_edit.text().strip()
        if out:
            return out
        return self._default_out_dir()

    # ---- 单张体检 / 批量分析 ----
    def _on_quick_review(self):
        """快速比较 1–6 张照片，只展示结果，不创建归档副本或 HTML 报告。"""
        api_key = self._settings.get_api_key()
        if not api_key:
            QMessageBox.warning(self, "需要 API Key", "请先在「设置」中配置视觉模型的 API Key。")
            self._open_settings()
            return

        paths = pick_files(self, "选择 1–6 张照片快速选片", "",
                           extensions=sorted(ALL_IMAGE_EXTS))
        if not paths:
            return
        if len(paths) > 6:
            QMessageBox.warning(self, "照片过多", "快速选片一次最多比较 6 张，请重新选择。")
            return

        mw = self.window()
        if hasattr(mw, "start_quick_review"):
            mw.start_quick_review(
                self._settings.get_model_id(), api_key, paths,
                self._settings.get_model_override(), self._settings.get_base_url(),
            )

    def _on_start(self):
        logger.info("[DIAG] _on_start 被点击")
        api_key = self._settings.get_api_key()
        if not api_key:
            QMessageBox.warning(self, "需要 API Key", "请先在「设置」中配置视觉模型的 API Key。")
            self._open_settings()
            return
        in_dir = self._in_edit.text().strip()
        out_dir = self._resolve_out_dir()
        if not in_dir or not os.path.isdir(in_dir):
            QMessageBox.warning(self, "选择文件夹", "请选择有效的照片文件夹。")
            return
        if not out_dir:
            QMessageBox.warning(self, "选择文件夹", "请选择输出目录。")
            return
        # 把实际使用的输出目录显示并持久化（方便历史记录与再次使用）
        self._setting_out = True
        if self._out_edit.text().strip() != out_dir:
            self._out_edit.setText(out_dir)
        self._setting_out = False
        self._settings.set_output_dir(out_dir)

        model_id = self._settings.get_model_id()
        model_override = self._settings.get_model_override()
        base_url_override = self._settings.get_base_url()
        top_n = self._top_spin.value()
        options = {
            "dedup_level": self._dedup.currentData() or DEFAULT_DEDUP_LEVEL,
            "archive_all": self._cb_archive.isChecked(),
            "keep_structure": self._cb_structure.isChecked(),
            "auto_rename": self._cb_rename.isChecked(),
        }
        mw = self.window()
        logger.info("[DIAG] _on_start 通过校验, 准备调用 start_analysis in=%r out=%r model=%r", in_dir, out_dir, model_id)
        if hasattr(mw, "start_analysis"):
            mw.start_analysis(model_id, api_key, in_dir, out_dir, top_n,
                              model_override, options, base_url_override)
        else:
            logger.error("[DIAG] self.window() 未返回带 start_analysis 的主窗口, mw=%r", mw)