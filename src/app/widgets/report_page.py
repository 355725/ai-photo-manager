"""报告页：当前报告统计 + 最近分析历史（可快速重开报告/文件夹）。"""
import os

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from src.config.settings import SettingsManager
from src.core.growth_summary import summarize_growth


class ReportPage(QWidget):
    def __init__(self):
        super().__init__()
        self._summary = None
        self._settings = SettingsManager()
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(0)
        root.setAlignment(Qt.AlignTop | Qt.AlignHCenter)

        # 居中限宽列（同首页）：宽窗口下不再把统计/历史拉满整屏。
        content = QWidget(self)
        content.setMaximumWidth(800)
        # Expanding：宽窗口时撑满 800 居中（Preferred 会按内容缩成不等宽）
        content.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(16)
        root.addWidget(content)

        cv.addWidget(QLabel("报告", objectName="pageTitle"))

        # ---- 空状态卡片（尚无报告时显示；开始分析后换成统计）----
        self._empty_card = QFrame()
        self._empty_card.setObjectName("cardPanel")
        ec = QVBoxLayout(self._empty_card)
        ec.setContentsMargins(28, 24, 28, 24)
        ec.setSpacing(8)
        et = QLabel("还没有分析报告")
        et.setAlignment(Qt.AlignCenter)
        et.setStyleSheet("font-size:15px;font-weight:600;color:#FFFFFF;")
        ed = QLabel("到「AI 精评」选择照片并开始分析，完成后这里会显示评分统计、"
                    "摄影成长复盘与历史报告。")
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
        cv.addWidget(self._empty_card)

        # ---- 统计卡片（有报告时显示）----
        self._stats_host = QWidget()
        self._stats_host.setStyleSheet(
            "QWidget#statsHost{background-color:#2C2C2E;border:1px solid #38383A;"
            "border-radius:14px;}")
        self._stats_host.setObjectName("statsHost")
        self._stats = QGridLayout(self._stats_host)
        self._stats.setContentsMargins(22, 18, 22, 18)
        self._stats.setHorizontalSpacing(36)
        self._stats.setVerticalSpacing(8)
        self._stats_host.setVisible(False)
        cv.addWidget(self._stats_host)

        # ---- 成长复盘卡片 ----
        growth_card = QFrame()
        growth_card.setObjectName("cardPanel")
        gv = QVBoxLayout(growth_card)
        gv.setContentsMargins(20, 16, 20, 16)
        gv.setSpacing(6)
        gt = QLabel("摄影成长复盘")
        gt.setStyleSheet("font-size:14px;font-weight:600;color:#FFFFFF;")
        self._growth = QLabel(objectName="pageSub")
        self._growth.setWordWrap(True)
        gv.addWidget(gt)
        gv.addWidget(self._growth)
        cv.addWidget(growth_card)

        hbtns = QHBoxLayout()
        self._hist_label = QLabel("最近分析：双击或选择后打开", objectName="pageSub")
        hbtns.addWidget(self._hist_label)
        hbtns.addStretch(1)
        self._btn_clear = QPushButton("清除历史")
        self._btn_clear.clicked.connect(self._clear_history)
        hbtns.addWidget(self._btn_clear)
        cv.addLayout(hbtns)

        self._history = QListWidget()
        self._history.setMaximumHeight(220)
        self._history.itemDoubleClicked.connect(lambda it: self._open_report(it))
        cv.addWidget(self._history)

        self._btn_report = QPushButton("在浏览器打开报告")
        self._btn_report.setObjectName("primaryBtn")
        self._btn_report.setEnabled(False)
        self._btn_report.clicked.connect(lambda: self._open_report(self._history.currentItem()))
        self._btn_folder = QPushButton("打开精选文件夹")
        self._btn_folder.setEnabled(False)
        self._btn_folder.clicked.connect(self._open_current_folder)
        act = QHBoxLayout()
        act.addStretch(1)
        act.addWidget(self._btn_folder)
        act.addWidget(self._btn_report)
        cv.addLayout(act)

    def _goto_home(self):
        """空状态按钮：切到「AI 精评」页（home 是 _PAGE_KEYS 第 4 项）。"""
        mw = self.window()
        if hasattr(mw, "_goto_page"):
            mw._goto_page(3)

    def refresh(self):
        entries = [entry for entry in self._settings.get_recent_reports()
                   if os.path.exists(entry.get("report", ""))]
        self._reload_history(entries)
        self._refresh_growth(entries)
        # 没有历史就收起列表与清除按钮，别留一块空面板占位
        self._history.setVisible(bool(entries))
        self._btn_clear.setVisible(bool(entries))
        self._hist_label.setText(
            "最近分析：双击或选择后打开" if entries else "暂无分析历史")
        while self._stats.count():
            item = self._stats.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        if not self._summary:
            self._empty_card.setVisible(True)
            self._stats_host.setVisible(False)
            self._btn_report.setEnabled(False)
            self._btn_folder.setEnabled(False)
            return
        self._empty_card.setVisible(False)
        self._stats_host.setVisible(True)
        tier1 = self._summary.get("tier1", [])
        tier2 = self._summary.get("tier2", [])
        tier3 = self._summary.get("tier3", [])
        rejected = self._summary.get("rejected", [])
        total_analyzed = len(tier1) + len(tier2) + len(tier3) + len(rejected)
        all_scored = tier1 + tier2 + tier3
        avg = round(sum(r.total_score for r in all_scored) / len(all_scored), 1) if all_scored else 0
        items = [
            ("分析照片", total_analyzed),
            ("精选", len(tier1)),
            ("良好", len(tier2)),
            ("普通", len(tier3)),
            ("废片", len(rejected)),
            ("平均分", avg),
        ]
        if self._summary.get("dedup_count"):
            items.insert(1, ("自动去重", self._summary["dedup_count"]))
        for i, (k, v) in enumerate(items):
            self._stats.addWidget(
                QLabel(f"<b style='font-size:24px;color:#FFFFFF'>{v}</b><br>"
                       f"<span style='color:rgba(235,235,245,160);font-size:13px'>{k}</span>"),
                0, i)
        self._btn_report.setEnabled(True)
        self._btn_folder.setEnabled(True)

    def set_summary(self, summary):
        self._summary = summary
        self.refresh()

    def _reload_history(self, entries=None):
        self._history.clear()
        if entries is None:
            entries = [entry for entry in self._settings.get_recent_reports()
                       if os.path.exists(entry.get("report", ""))]
        for entry in entries:
            dedup = f" / 去重 {entry['dedup']}" if entry.get("dedup") else ""
            avg = f" / 均分 {entry['average_score']}" if entry.get("average_score") else ""
            text = (f"{entry['time']} · {entry.get('folder', '')} · "
                    f"{entry.get('total', 0)} 张，精选 {entry.get('picked', 0)}{dedup}{avg}")
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, entry)
            item.setToolTip(entry.get("report", ""))
            self._history.addItem(item)

    def _refresh_growth(self, entries):
        growth = summarize_growth(entries)
        if not growth["reports"]:
            self._growth.setText("完成一次新的批量分析后，会在这里汇总你的优势与优先练习方向。")
            return
        strengths = "、".join(f"{x['label']} {x['score']}" for x in growth["strengths"])
        focus = "；".join(f"{x['label']} {x['score']}：{x['tip']}" for x in growth["focus"])
        self._growth.setText(
            f"基于最近 {growth['reports']} 次批量分析、{growth['scored']} 张已评分照片 · "
            f"综合 {growth['overall']} 分\n"
            f"优势：{strengths}\n"
            f"优先练习：{focus}"
        )

    def _clear_history(self):
        if not self._history.count():
            return
        if QMessageBox.question(self, "清除历史", "确定清空最近分析记录？") == QMessageBox.Yes:
            self._settings.clear_recent_reports()
            self._reload_history()

    # ---- 打开 ----
    def _entry_report(self, item):
        if item is None:
            return None
        entry = item.data(Qt.UserRole)
        return entry.get("report") if entry else None

    def _open_report(self, item):
        path = self._entry_report(item)
        if path and os.path.exists(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _open_current_folder(self):
        if self._summary:
            d = os.path.join(self._summary["output_dir"], "AI精选")
            if os.path.isdir(d):
                QDesktopServices.openUrl(QUrl.fromLocalFile(d))
                return
        item = self._history.currentItem()
        path = self._entry_report(item)
        if path:
            d = os.path.join(os.path.dirname(path), "AI精选")
            if not os.path.isdir(d):
                d = os.path.dirname(path)
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))
