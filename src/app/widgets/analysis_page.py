"""分析页：运行分析、进度展示（含预计剩余时间）、候选/废片结果表。"""
import os
import subprocess
import sys
import time

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFrame, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QProgressBar,
    QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from src.app.workers.analysis_worker import AnalysisWorker
from src.config.settings import SettingsManager
from src.core.image_io import make_thumbnail
from src.core.scoring.scorer import grade
from src.utils.logger import get_logger

logger = get_logger()


def _fmt_eta(seconds: float) -> str:
    """把秒数格式化成「约 X 分 Y 秒 / 约 X 秒」。"""
    s = int(round(seconds))
    if s < 60:
        return f"约 {max(1, s)} 秒"
    m, sec = divmod(s, 60)
    if m < 60:
        return f"约 {m} 分 {sec} 秒"
    h, m = divmod(m, 60)
    return f"约 {h} 时 {m} 分"


def _fmt_duration(seconds: float) -> str:
    """把耗时秒数格式化成「X 分 Y 秒 / X 时 Y 分」。"""
    s = int(round(seconds))
    if s < 60:
        return f"{s} 秒"
    m, sec = divmod(s, 60)
    if m < 60:
        return f"{m} 分 {sec} 秒"
    h, m = divmod(m, 60)
    return f"{h} 时 {m} 分"


class _ThumbFillWorker(QThread):
    """精选表缩略图后台生成。

    原来在 `_fill_t1` 里主线程逐行 `make_thumbnail()`：精选上百张（尤其 RAW）时
    界面会卡住十几秒到几十秒。改为后台线程逐张生成，主线程收到信号就贴图。
    """

    ready = Signal(int, int, bytes)      # token, row, jpeg bytes

    def __init__(self, paths, token: int, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._token = token
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        for row, path in enumerate(self._paths):
            if self._stop:
                return
            try:
                data = make_thumbnail(path, size=120)
            except Exception:
                data = None
            if data and not self._stop:
                self.ready.emit(self._token, row, data)


class AnalysisPage(QWidget):
    def __init__(self):
        super().__init__()
        self._worker = None
        self._thumb_worker = None      # 精选表缩略图后台线程
        self._old_thumb_workers = []   # 已发停止、还没结束的旧缩略图线程（退出时要一起等）
        self._thumb_token = 0
        self._summary = None
        self._settings = SettingsManager()
        self._done_box = None
        self._shutdown_scheduled = False
        self._stage = None
        self._stage_start = None
        self._social_pick_count = 0
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(16)

        root.addWidget(QLabel("分析", objectName="pageTitle"))
        self._hint = QLabel("在首页选择照片文件夹与输出目录后，点击「开始分析」。")
        self._hint.setObjectName("pageSub")
        root.addWidget(self._hint)

        # ---- 空状态：居中卡片（引导去「AI 精评」发起任务）----
        self._empty_wrap = QWidget()
        ew = QVBoxLayout(self._empty_wrap)
        ew.setContentsMargins(0, 0, 0, 0)
        ew.setSpacing(0)
        empty_card = QFrame()
        empty_card.setObjectName("cardPanel")
        empty_card.setMaximumWidth(440)
        ec = QVBoxLayout(empty_card)
        ec.setContentsMargins(32, 26, 32, 26)
        ec.setSpacing(8)
        et = QLabel("还没有分析任务")
        et.setAlignment(Qt.AlignCenter)
        et.setStyleSheet("font-size:15px;font-weight:600;color:#FFFFFF;")
        ed = QLabel("到「AI 精评」选择照片文件夹与输出目录并开始分析，"
                    "进度、评分结果与报告会显示在这里。")
        ed.setObjectName("pageSub")
        ed.setWordWrap(True)
        ed.setAlignment(Qt.AlignCenter)
        eb = QPushButton("前往 AI 精评")
        eb.setObjectName("primaryBtn")
        eb.clicked.connect(self._goto_home)
        ec.addWidget(et)
        ec.addWidget(ed)
        ec.addSpacing(6)
        ec.addWidget(eb, 0, Qt.AlignHCenter)
        ew.addStretch(1)
        ew.addWidget(empty_card, 0, Qt.AlignHCenter)
        ew.addStretch(1)
        root.addWidget(self._empty_wrap, 1)

        # ---- 进度区：仅开始分析后显示（空状态不露 0% 空槽）----
        self._prog_wrap = QWidget()
        pw = QVBoxLayout(self._prog_wrap)
        pw.setContentsMargins(0, 0, 0, 0)
        pw.setSpacing(8)
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setMaximumWidth(520)
        self._status = QLabel("")
        self._btn_stop = QPushButton("停止")
        self._btn_stop.clicked.connect(self._stop)
        self._btn_stop.setEnabled(False)
        prog_row = QHBoxLayout()
        prog_row.setContentsMargins(0, 0, 0, 0)
        prog_row.addWidget(self._status, 1)
        prog_row.addWidget(self._btn_stop)
        pw.addWidget(self._progress)
        pw.addLayout(prog_row)
        self._prog_wrap.setVisible(False)
        root.addWidget(self._prog_wrap)

        self._tabs = QTabWidget()
        self._tabs.setVisible(False)
        self._t1_table = self._new_table(
            ["排名", "缩略图", "文件名", "评分", "等级", "分类", "摄影师点评"])
        self._t2_table = self._new_table(
            ["文件名", "评分", "等级", "分类", "摄影师点评"])
        self._t3_table = self._new_table(
            ["文件名", "评分", "等级", "分类", "摄影师点评"])
        self._rej_table = self._new_table(["文件名", "去除原因"])
        self._tabs.addTab(self._t1_table, "精选")
        self._tabs.addTab(self._t2_table, "良好")
        self._tabs.addTab(self._t3_table, "普通")
        self._tabs.addTab(self._rej_table, "废片")
        root.addWidget(self._tabs, 1)

        self._btn_report = QPushButton("在浏览器打开报告")
        self._btn_report.setObjectName("primaryBtn")
        self._btn_report.setEnabled(False)
        self._btn_report.clicked.connect(self._open_report)
        self._btn_social = QPushButton("导出到社媒")
        self._btn_social.setEnabled(False)
        self._btn_social.setToolTip("把评分 ≥ 80 的照片批量裁切成 9:16 / 1:1 并生成社媒文案")
        self._btn_social.clicked.connect(self._open_social_export)
        self._btn_folder = QPushButton("打开输出文件夹")
        self._btn_folder.setEnabled(False)
        self._btn_folder.clicked.connect(self._open_folder)
        act = QHBoxLayout()
        act.addStretch(1)
        act.addWidget(self._btn_social)
        act.addWidget(self._btn_folder)
        act.addWidget(self._btn_report)
        root.addLayout(act)

    def _new_table(self, headers):
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.verticalHeader().setVisible(False)
        return t

    # ---- 由 MainWindow 调用 ----
    def start(self, model_id, api_key, input_dir, output_dir, top_n, model_override="",
              options=None, base_url_override="", image_paths=None):
        # 并发防护：已有分析线程在跑时，直接忽略重复启动，避免两个 worker 往同一输出目录竞态写报告/导出
        if self._worker is not None and self._worker.isRunning():
            logger.warning("[DIAG] 已有分析在运行，忽略重复启动 in=%r", input_dir)
            return
        logger.info("[DIAG] AnalysisPage.start 进入 model=%r in=%r out=%r top_n=%s", model_id, input_dir, output_dir, top_n)
        try:
            self._summary = None
            self._stage = None
            self._stage_start = None
            self._tabs.setVisible(False)
            self._empty_wrap.setVisible(False)
            self._prog_wrap.setVisible(True)
            self._progress.setValue(0)
            self._status.setText("准备中…")
            self._btn_stop.setEnabled(True)
            self._btn_report.setEnabled(False)
            self._btn_folder.setEnabled(False)
            self._btn_social.setEnabled(False)
            self._worker = AnalysisWorker(model_id, api_key, input_dir, output_dir, top_n,
                                           options=options, model_override=model_override,
                                           base_url_override=base_url_override,
                                           image_paths=image_paths)
            self._worker.progress.connect(self._on_progress)
            self._worker.finished.connect(self._on_finished)
            self._worker.error.connect(self._on_error)
            self._worker.cancelled.connect(self._on_cancelled)
            self._worker.confirm.connect(self._on_confirm_needed)
            self._worker.start()
            logger.info("[DIAG] AnalysisPage.start 已启动 worker, 线程 isRunning=%s", self._worker.isRunning())
        except Exception:
            logger.exception("[DIAG] AnalysisPage.start 抛出异常（已捕获，避免崩溃）")
            self._status.setText("启动分析失败，请查看日志")
            self._btn_stop.setEnabled(False)

    def _goto_home(self):
        """空状态按钮：切到「AI 精评」页（home 是 _PAGE_KEYS 第 4 项）。"""
        mw = self.window()
        if hasattr(mw, "_goto_page"):
            mw._goto_page(3)

    def _stop(self):
        if self._worker:
            self._worker.stop()
            self._status.setText("正在停止…")

    def is_running(self) -> bool:
        """分析线程或精选表缩略图线程是否仍在运行（供关闭窗口时判断是否需要等待）。"""
        for w in [self._worker] + self._thumb_workers():
            if w is None:
                continue
            try:
                if w.isRunning():
                    return True
            except RuntimeError:
                continue
        return False

    def wait_worker(self, timeout_ms: int = 10000) -> bool:
        """等待分析线程与精选表缩略图线程收尾，返回是否已结束。

        关闭窗口时调用，避免 QThread 在运行中被销毁导致
        「QThread: Destroyed while thread is still running」崩溃；
        顺带断开信号，防止迟到信号在界面销毁之后才投递。
        """
        from src.app.workers.worker_cleanup import disconnect_signals
        if not self.is_running():
            return True
        ok_all = True
        for w in [self._worker] + self._thumb_workers():
            if w is None:
                continue
            try:
                if w.isRunning():
                    stop = getattr(w, "stop", None)
                    if callable(stop):
                        stop()
                    ok_all = w.wait(timeout_ms) and ok_all
            except RuntimeError:
                pass
            disconnect_signals(w)
        return ok_all and not self.is_running()

    def _on_cancelled(self, info):
        """用户主动停止：明确告知未完成，不生成报告、不写入历史、不提示关机。"""
        n = info.get("analysed", 0)
        total = info.get("total", 0)
        self._summary = None
        self._btn_stop.setEnabled(False)
        self._btn_report.setEnabled(False)
        self._btn_folder.setEnabled(False)
        self._btn_social.setEnabled(False)
        self._progress.setValue(0)
        self._status.setText(f"已停止 · 已分析 {n}/{total} 张，未导出结果")
        self._tabs.setVisible(False)
        self._notify_analyzing(False)

    def _on_progress(self, stage, cur, total, msg):
        pct = int(cur / total * 100) if total else 0
        self._progress.setValue(pct)
        now = time.time()
        if stage != self._stage:
            self._stage = stage
            self._stage_start = now
        elapsed = now - (self._stage_start or now)
        remain = total - cur
        # 预处理/AI 两阶段均显示预计剩余时间（预处理含 RAW 解码，可能较慢）
        if stage in ("preprocess", "ai") and cur > 0 and elapsed > 1.0 and remain > 0:
            eta = elapsed / cur * remain
            self._status.setText(f"{msg} · 预计剩余 {_fmt_eta(eta)}")
            return
        self._status.setText(msg)

    def _on_confirm_needed(self, items):
        """精选确认对话框：AI 推荐的 TopN 默认全勾，用户勾完才归档。

        跨线程说明：本槽由 worker.confirm 触发，AutoConnection → 已在主线程执行；
        勾选结果通过 worker.reply_confirm 放行阻塞中的工作线程。
        关闭/按 Esc = 不改动，按 AI 推荐归档。
        """
        try:
            dlg = QDialog(self)
            dlg.setWindowTitle("确认精选")
            dlg.setWindowModality(Qt.ApplicationModal)
            dlg.resize(460, 520)
            v = QVBoxLayout(dlg)
            tip = QLabel(f"AI 推荐 {len(items)} 张进「精选」。请勾选你真正想要的"
                         f"（可增可减），确认后才会归档：")
            tip.setWordWrap(True)
            v.addWidget(tip)

            lst = QListWidget(dlg)
            for it in items:
                row = QListWidgetItem(f"{it['name']}\n    {it['score']} 分 · {it['grade']}")
                row.setCheckState(Qt.Checked)
                row.setData(Qt.UserRole, it["path"])
                lst.addItem(row)
            v.addWidget(lst, 1)

            btns = QHBoxLayout()
            b_all = QPushButton("全选")
            b_none = QPushButton("全不选")
            b_ok = QPushButton("确认归档")
            b_ok.setDefault(True)
            btns.addWidget(b_all)
            btns.addWidget(b_none)
            btns.addStretch(1)
            btns.addWidget(b_ok)
            v.addLayout(btns)

            b_all.clicked.connect(lambda: [lst.item(i).setCheckState(Qt.Checked)
                                           for i in range(lst.count())])
            b_none.clicked.connect(lambda: [lst.item(i).setCheckState(Qt.Unchecked)
                                            for i in range(lst.count())])

            def _apply():
                picked = [lst.item(i).data(Qt.UserRole) for i in range(lst.count())
                          if lst.item(i).checkState() == Qt.Checked]
                dlg.accept()
                if self._worker:
                    self._worker.reply_confirm(picked)

            def _keep_ai():
                dlg.reject()
                if self._worker:
                    self._worker.reply_confirm(None)

            b_ok.clicked.connect(_apply)
            dlg.rejected.connect(_keep_ai)
            dlg.exec()
        except Exception:
            logger.exception("[DIAG] 精选确认对话框异常，按 AI 推荐继续")
            if self._worker:
                self._worker.reply_confirm(None)

    def _on_error(self, msg):
        self._status.setText("错误：" + msg)
        self._btn_stop.setEnabled(False)
        self._notify_analyzing(False)

    def _on_finished(self, summary):
        self._summary = summary
        quick_review = bool(summary.get("quick_review"))
        self._btn_stop.setEnabled(False)
        self._progress.setValue(100)
        # 完成状态附带统计：耗时 / Token / 节省人工时间
        parts = []
        if summary.get("duration_sec"):
            parts.append(f"耗时 {_fmt_duration(summary['duration_sec'])}")
        tokens = summary.get("tokens") or {}
        if tokens.get("total"):
            parts.append(f"Token {tokens['total']}")
        if summary.get("saved_time"):
            parts.append(f"节省人工 {summary['saved_time']}")
        if summary.get("export_error_count"):
            parts.append(f"⚠ {summary['export_error_count']} 个文件归档失败")
        title = "快速选片完成 ✅" if quick_review else "完成 ✅"
        self._status.setText(title + (" · " + " · ".join(parts) if parts else ""))
        self._populate(summary)
        self._tabs.setVisible(True)
        self._btn_report.setEnabled(not quick_review)
        self._btn_folder.setEnabled(not quick_review)
        picks = [] if quick_review else self._collect_social_picks(summary)
        self._social_pick_count = len(picks)
        self._btn_social.setEnabled(bool(picks))
        if picks:
            self._btn_social.setToolTip(f"把 {len(picks)} 张评分 ≥ 80 的照片裁切成 9:16 / 1:1 并生成社媒文案")
        if not quick_review:
            self._record_history(summary)
        self._notify_analyzing(False)
        mw = self.window()
        if not quick_review and hasattr(mw, "set_summary"):
            mw.set_summary(summary)
        if not quick_review:
            self._notify_complete(summary)

    def _notify_analyzing(self, busy: bool):
        mw = self.window()
        if hasattr(mw, "set_analyzing"):
            mw.set_analyzing(busy)

    # ---- 完成提醒（弹窗 + 声音）与自动关机 ----
    def _notify_complete(self, summary):
        notify = self._settings.get_notify_on_finish()
        shutdown = self._settings.get_auto_shutdown()
        if not notify and not shutdown:
            return
        # 跨平台提示音：Qt 的 beep() 在 Windows/macOS/Linux 均可用
        try:
            QApplication.beep()
        except Exception:
            pass
        self._shutdown_scheduled = False
        if shutdown:
            self._shutdown_scheduled = self._schedule_shutdown()
        if notify or self._shutdown_scheduled:
            self._show_done_box(self._shutdown_scheduled)

    def _schedule_shutdown(self) -> bool:
        """安排分析完成后自动关机，返回是否成功安排。

        - Windows：直接调用系统 shutdown 命令（60 秒后关机）。
        - macOS / Linux：无可靠且无侵入的等效命令（静默关机需 root 权限，
          且容易误关用户其它工作），此处安全降级为「不执行关机」，
          仅保留完成提醒。
        """
        if sys.platform.startswith("win32"):
            try:
                subprocess.Popen([
                    "shutdown", "/s", "/t", "60",
                    "/c", "AI显影：分析完成，系统将在 60 秒后关机。",
                ])
                return True
            except Exception:
                return False
        return False

    def _show_done_box(self, shutdown):
        n = (len(self._summary.get("tier1", [])) +
             len(self._summary.get("tier2", [])) +
             len(self._summary.get("tier3", [])) +
             len(self._summary.get("rejected", [])))
        picked = len(self._summary.get("tier1", []))
        box = QMessageBox(self)
        box.setWindowTitle("分析完成")
        box.setIcon(QMessageBox.Information)
        box.setText(f"分析完成！共分析 {n} 张，精选 {picked} 张。")
        box.setStandardButtons(QMessageBox.Ok)
        if shutdown:
            box.setInformativeText("系统将在 60 秒后自动关机，可点「取消关机」撤销。")
            cancel = box.addButton("取消关机", QMessageBox.ActionRole)
            cancel.clicked.connect(self._cancel_shutdown)
        self._done_box = box
        box.show()

    def _cancel_shutdown(self):
        if sys.platform.startswith("win32"):
            try:
                subprocess.run(["shutdown", "/a"], timeout=10)
            except Exception:
                pass

    def _record_history(self, summary):
        from src.config.models_config import get_preset
        from src.config.settings import SettingsManager
        report = os.path.join(summary.get("output_dir", ""), "摄影报告.html")
        if not os.path.exists(report):
            return
        folder = summary.get("input_dir") or os.path.dirname(summary.get("output_dir", ""))
        preset = get_preset(summary.get("model_id", "glm-vision"))
        model = preset.get("name", "模型")
        tier1 = summary.get("tier1", [])
        tier2 = summary.get("tier2", [])
        tier3 = summary.get("tier3", [])
        scored = tier1 + tier2 + tier3
        total = len(scored) + len(summary.get("rejected", []))
        from src.core.growth_summary import score_snapshot
        snapshot = score_snapshot(scored)
        SettingsManager().add_recent_report(
            folder, report,
            total=total,
            picked=len(tier1),
            dedup_count=summary.get("dedup_count", 0),
            model_name=model,
            **snapshot,
        )

    def _populate(self, summary):
        tier1 = summary.get("tier1", [])
        tier2 = summary.get("tier2", [])
        tier3 = summary.get("tier3", [])
        rejected = summary.get("rejected", [])

        self._fill_t1(self._t1_table, tier1)
        self._fill_thin(self._t2_table, tier2)
        self._fill_thin(self._t3_table, tier3)

        rt = self._rej_table
        rt.setRowCount(len(rejected))
        for i, rec in enumerate(rejected):
            rt.setItem(i, 0, QTableWidgetItem(rec.name))
            rt.setItem(i, 1, QTableWidgetItem(rec.reject_reason))
        rt.setColumnWidth(0, 200)
        rt.setColumnWidth(1, 520)

        first_label = "最佳" if summary.get("quick_review") else "精选"
        self._tabs.setTabText(0, f"{first_label}（{len(tier1)}）")
        self._tabs.setTabText(1, f"良好（{len(tier2)}）")
        self._tabs.setTabText(2, f"普通（{len(tier3)}）")
        self._tabs.setTabText(3, f"废片（{len(rejected)}）")

    def _fill_t1(self, t, recs):
        t.setRowCount(len(recs))
        self._thumb_token += 1
        token = self._thumb_token
        for i, rec in enumerate(recs):
            t.setItem(i, 0, QTableWidgetItem(str(i + 1)))
            t.setCellWidget(i, 1, QLabel())      # 缩略图占位：后台线程生成后回填
            t.setItem(i, 2, QTableWidgetItem(rec.name))
            t.setItem(i, 3, QTableWidgetItem(str(round(rec.total_score, 1))))
            t.setItem(i, 4, QTableWidgetItem(grade(rec.total_score)))
            t.setItem(i, 5, QTableWidgetItem(rec.ai.get("category", "")))
            t.setItem(i, 6, QTableWidgetItem((rec.ai.get("review", "") or "")[:80]))
            t.setRowHeight(i, 84)
        t.setColumnWidth(0, 50)
        t.setColumnWidth(1, 110)
        t.setColumnWidth(2, 180)
        t.setColumnWidth(3, 60)
        t.setColumnWidth(4, 50)
        t.setColumnWidth(5, 80)
        t.setColumnWidth(6, 420)
        self._start_thumb_fill(t, [r.path for r in recs], token)

    def _start_thumb_fill(self, table, paths, token):
        """精选表缩略图交给后台线程；旧线程先停（结果已过期，token 会丢弃它的信号）。"""
        old = self._thumb_worker
        if old is not None:
            try:
                if old.isRunning():
                    old.stop()
                    self._old_thumb_workers.append(old)   # 收尾时还要等它，不能丢引用
            except RuntimeError:
                pass
        worker = _ThumbFillWorker(paths, token, self)
        worker.ready.connect(
            lambda tk, row, data, tb=table: self._on_thumb_ready(tk, row, data, tb))
        worker.finished.connect(lambda w=worker: self._on_thumb_finished(w))
        self._thumb_worker = worker
        worker.start()

    def _on_thumb_ready(self, token, row, data, table):
        if token != self._thumb_token:
            return
        lbl = table.cellWidget(row, 1)
        if lbl is None:
            return
        pm = QPixmap()
        pm.loadFromData(data)
        if pm.isNull():
            return
        lbl.setPixmap(pm.scaled(100, 75, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _on_thumb_finished(self, worker):
        if self._thumb_worker is worker:
            self._thumb_worker = None
        if worker in self._old_thumb_workers:
            self._old_thumb_workers.remove(worker)
        worker.deleteLater()

    def _thumb_workers(self):
        """当前 + 已停未结束的缩略图线程（收尾/忙判断都要覆盖）。"""
        return [w for w in [self._thumb_worker] + list(self._old_thumb_workers)
                if w is not None]

    def _fill_thin(self, t, recs):
        t.setRowCount(len(recs))
        for i, rec in enumerate(recs):
            t.setItem(i, 0, QTableWidgetItem(rec.name))
            t.setItem(i, 1, QTableWidgetItem(str(round(rec.total_score, 1))))
            t.setItem(i, 2, QTableWidgetItem(grade(rec.total_score)))
            t.setItem(i, 3, QTableWidgetItem(rec.ai.get("category", "")))
            t.setItem(i, 4, QTableWidgetItem((rec.ai.get("review", "") or "")[:80]))
        t.setColumnWidth(0, 220)
        t.setColumnWidth(1, 60)
        t.setColumnWidth(2, 50)
        t.setColumnWidth(3, 80)
        t.setColumnWidth(4, 480)

    # ---- 社媒导出（评分 ≥ 80 的精选集）----
    MIN_SOCIAL_SCORE = 80.0

    def _collect_social_picks(self, summary):
        """把评分 ≥ 80 的照片（精选 + 良好）转成导出对话框需要的字典，按分数降序。"""
        if not summary:
            return []
        recs = list(summary.get("tier1", [])) + list(summary.get("tier2", []))
        picks = []
        for rec in recs:
            try:
                score = float(rec.total_score)
            except (TypeError, ValueError):
                score = 0.0
            if score < self.MIN_SOCIAL_SCORE:
                continue
            ai = getattr(rec, "ai", {}) or {}
            review = ai.get("review", "")
            picks.append({
                "path": rec.path,
                "name": rec.name,
                "score": score,
                "grade": grade(score),
                "category": ai.get("category", ""),
                "review": review,
                "ai_review": review,
            })
        picks.sort(key=lambda p: p["score"], reverse=True)
        return picks

    def _open_social_export(self):
        if not self._summary:
            return
        picks = self._collect_social_picks(self._summary)
        if not picks:
            QMessageBox.information(self, "无可导出内容", "本次没有评分 ≥ 80 的照片。")
            return
        output_dir = self._summary.get("output_dir") or ""
        from src.app.widgets.social_export_dialog import SocialExportDialog
        dlg = SocialExportDialog(picks, output_dir, self._settings, self.window())
        dlg.setWindowModality(Qt.ApplicationModal)
        dlg.exec()

    def _open_report(self):
        if not self._summary:
            return
        path = os.path.join(self._summary["output_dir"], "摄影报告.html")
        if os.path.exists(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _open_folder(self):
        if not self._summary:
            return
        d = self._summary["output_dir"]
        if os.path.isdir(d):
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))