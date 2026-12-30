"""照片属性对话框：查看单张 / 多张照片的拍摄时间、器材参数、尺寸、文件大小等。

- 单张：两列表格（项目 / 值）含文件名、格式、尺寸、文件大小、拍摄/修改时间、
  相机/镜头/ISO/光圈/快门/焦距、路径；
- 多张：汇总（张数、合计大小、时间范围、相机/镜头）+ 逐文件列表；
- **单张可编辑「作品信息」**：标题 / 描述 / 拍摄位置（地名 + 地图选点），改动即时落盘，
  让照片从「文件」变成「作品」，并反喂 AI 找图与作品信息展示；
- 支持一键复制全部（纯文本）。

数据来源统一走 `image_io.photo_properties`，与图库侧栏、选片信息面板共用同一套渲染。
"""
import os
import threading

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout,
)

from src.app.workers.cull_workers import PropsLoader
from src.core.image_io import format_bytes
from src.core import work_meta


class PhotoPropertiesDialog(QDialog):
    # 反向地理编码线程回传：lat, lon, place_name|None
    reverse_done = Signal(float, float, object)

    def __init__(self, paths, parent=None):
        super().__init__(parent)
        self._paths = [p for p in (paths or []) if p]
        self._n = len(self._paths)
        self.setWindowTitle("照片属性" if self._n <= 1 else f"{self._n} 张照片的属性")
        self.resize(600, 700)
        self.reverse_done.connect(self._apply_reverse)
        self._props_worker = None
        self._build_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        if self._n == 0:
            root.addWidget(QLabel("没有可显示的照片。"))
        elif self._n == 1:
            self._build_single(root)
        else:
            self._build_multi(root)
            hint = QLabel("批量编辑作品信息暂不支持，请单选一张照片后再编辑标题/描述/位置。")
            hint.setStyleSheet("color:rgba(235,235,245,160);")
            root.addWidget(hint)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self._btn_copy = QPushButton("复制全部")
        self._btn_copy.clicked.connect(self._copy_all)
        btns.addWidget(self._btn_copy)
        close_btn = QPushButton("关闭")
        close_btn.setObjectName("primaryBtn")
        close_btn.clicked.connect(self.accept)
        btns.addWidget(close_btn)
        root.addLayout(btns)

    def _make_table(self, headers, rows):
        t = QTableWidget(len(rows), len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.verticalHeader().setVisible(False)
        t.setWordWrap(False)
        for i, row in enumerate(rows):
            for j, val in enumerate(row):
                item = QTableWidgetItem("" if val is None else str(val))
                if j > 0:
                    item.setToolTip(str(val))
                t.setItem(i, j, item)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        for j in range(1, len(headers)):
            hh.setSectionResizeMode(j, QHeaderView.Stretch)
        return t

    def _build_single(self, root):
        path = self._paths[0]
        self._rows = []
        title = QLabel(f"<b>{os.path.basename(path)}</b>")
        title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(title)
        # 属性放后台读（RAW 单张 0.3–1.2 秒）：先出占位行，读完再填
        self._single_table = self._make_table(["项目", "值"], [("读取中…", "")])
        root.addWidget(self._single_table, 1)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("color:#38383A;")
        root.addWidget(sep)

        self._build_work_editor(root, path)
        self._start_props()

    def _build_work_editor(self, root, path):
        meta = work_meta.get(path)
        head = QLabel("<b>作品信息</b> · 让这张照片成为「作品」")
        head.setStyleSheet("font-size:14px;")
        root.addWidget(head)

        # 标题
        row_title = QHBoxLayout()
        row_title.setSpacing(8)
        row_title.addWidget(QLabel("标题", objectName="groupTitle"))
        self._title_edit = QLineEdit()
        self._title_edit.setText(meta["title"])
        self._title_edit.setPlaceholderText("给作品起个名字，如《晨雾中的山脊》")
        self._title_edit.textChanged.connect(
            lambda t: work_meta.set_title(path, t))
        row_title.addWidget(self._title_edit, 1)
        root.addLayout(row_title)

        # 描述
        row_desc = QVBoxLayout()
        row_desc.setSpacing(4)
        row_desc.addWidget(QLabel("描述"))
        self._desc_edit = QTextEdit()
        self._desc_edit.setPlainText(meta["description"])
        self._desc_edit.setPlaceholderText("拍摄思路、故事、参数心得……（选填）")
        self._desc_edit.setMaximumHeight(90)
        self._desc_edit.textChanged.connect(
            lambda: work_meta.set_description(path, self._desc_edit.toPlainText()))
        row_desc.addWidget(self._desc_edit)
        root.addLayout(row_desc)

        # 拍摄位置
        loc = meta["location"]
        root.addWidget(QLabel("拍摄位置"))
        row_loc = QHBoxLayout()
        row_loc.setSpacing(8)
        self._place_edit = QLineEdit()
        self._place_edit.setText(loc["place"] if loc else "")
        self._place_edit.setPlaceholderText("地点名（选填，地图选点后自动填，可改）")
        # 有坐标时改地名只更新 label；无坐标时回车尝试按地名定位
        self._place_edit.textChanged.connect(self._on_place_typed)
        self._place_edit.returnPressed.connect(self._geocode_place)
        row_loc.addWidget(self._place_edit, 1)
        pick_btn = QPushButton("地图选点")
        pick_btn.setToolTip("在地图上点击/拖拽放置标记")
        pick_btn.clicked.connect(self._open_map)
        row_loc.addWidget(pick_btn)
        clear_btn = QPushButton("清除")
        clear_btn.clicked.connect(lambda: self._clear_location(path))
        row_loc.addWidget(clear_btn)
        root.addLayout(row_loc)

        self._coord_label = QLabel()
        self._coord_label.setStyleSheet("color:rgba(235,235,245,160);font-size:12px;")
        self._set_coord_text(loc)
        row_coord = QHBoxLayout()
        row_coord.setSpacing(8)
        row_coord.addWidget(self._coord_label)
        self._open_map_link = QPushButton("在地图中打开 ↗")
        self._open_map_link.setObjectName("linkBtn")
        self._open_map_link.setEnabled(bool(loc))
        self._open_map_link.clicked.connect(self._open_in_map)
        row_coord.addWidget(self._open_map_link)
        row_coord.addStretch(1)
        root.addLayout(row_coord)

        self._status = QLabel("改动已自动保存")
        self._status.setStyleSheet("color:#30D158;font-size:12px;")
        root.addWidget(self._status)

    def _build_multi(self, root):
        head = QLabel(f"<b>共 {self._n} 张</b>")
        root.addWidget(head)
        # 汇总与逐文件表先出占位，属性由后台 PropsLoader 逐张回填
        # （RAW 单张 0.3–1.2 秒，多选几十张在主线程会卡死对话框）
        self._sum_table = self._make_table(["汇总", "值"],
                                           [("张数", f"{self._n} 张"), ("读取中…", "")])
        root.addWidget(self._sum_table)
        root.addWidget(QLabel("逐个文件："))
        sizes = [self._size_of(p) for p in self._paths]
        per_file = [(os.path.basename(p), "读取中…", format_bytes(sz), "读取中…")
                    for p, sz in zip(self._paths, sizes)]
        self._file_table = self._make_table(["名称", "尺寸", "大小", "拍摄时间"], per_file)
        root.addWidget(self._file_table, 1)
        self._rows = [("张数", f"{self._n} 张")]
        self._multi_state = {"total": sum(sizes), "cameras": set(),
                             "lenses": set(), "times": []}
        self._start_props()

    @staticmethod
    def _size_of(path) -> int:
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    # ------------------------------------------------------------------ 属性（后台）
    def _start_props(self):
        worker = PropsLoader(self._paths, 0, self)
        worker.ready.connect(self._on_props_ready)
        worker.failed.connect(self._on_props_failed)
        worker.finished.connect(lambda w=worker: w.deleteLater())
        self._props_worker = worker
        worker.start()

    def _on_props_ready(self, _token, idx, rows, _dims):
        if self._n == 1:
            self._rows = rows
            self._fill_single_table(rows)
            return
        m = dict(rows)
        self._file_table.setItem(idx, 1, QTableWidgetItem(m.get("尺寸", "—")))
        self._file_table.setItem(idx, 3, QTableWidgetItem(m.get("拍摄时间", "—")))
        st = self._multi_state
        if m.get("相机"):
            st["cameras"].add(m["相机"])
        if m.get("镜头"):
            st["lenses"].add(m["镜头"])
        if m.get("拍摄时间", "—") != "—":
            st["times"].append(m["拍摄时间"])
        self._refresh_multi_summary()

    def _on_props_failed(self, _token, idx, _msg):
        if self._n == 1:
            self._rows = [("文件名", os.path.basename(self._paths[0])),
                          ("路径", self._paths[0])]
            self._fill_single_table(self._rows)
            return
        self._file_table.setItem(idx, 1, QTableWidgetItem("—"))
        self._file_table.setItem(idx, 3, QTableWidgetItem("—"))

    def _fill_single_table(self, rows):
        t = self._single_table
        t.setRowCount(len(rows))
        for i, (k, v) in enumerate(rows):
            t.setItem(i, 0, QTableWidgetItem(str(k)))
            item = QTableWidgetItem("" if v is None else str(v))
            item.setToolTip(str(v))
            t.setItem(i, 1, item)

    def _refresh_multi_summary(self):
        st = self._multi_state
        summary = [("张数", f"{self._n} 张"), ("合计大小", format_bytes(st["total"]))]
        if st["times"]:
            ts = sorted(st["times"])
            summary.append(("拍摄时间范围",
                            ts[0] if ts[0] == ts[-1] else f"{ts[0]} ～ {ts[-1]}"))
        if st["cameras"]:
            summary.append(("相机", "、".join(sorted(st["cameras"]))))
        if st["lenses"]:
            summary.append(("镜头", "、".join(sorted(st["lenses"]))))
        self._rows = summary
        t = self._sum_table
        t.setRowCount(len(summary))
        for i, (k, v) in enumerate(summary):
            t.setItem(i, 0, QTableWidgetItem(str(k)))
            item = QTableWidgetItem(str(v))
            item.setToolTip(str(v))
            t.setItem(i, 1, item)

    def closeEvent(self, event):
        """属性线程还在跑时先断信号再等它结束，防止残留 queued 信号打已删控件。"""
        from src.app.workers.worker_cleanup import disconnect_signals
        w = self._props_worker
        if w is not None:
            disconnect_signals(w)
            try:
                if not w.isFinished():
                    w.stop()
                    if not w.wait(5000):
                        event.ignore()
                        return
            except RuntimeError:
                pass
        super().closeEvent(event)

    # ------------------------------------------------------------------ 位置
    def _set_coord_text(self, loc):
        if loc:
            self._coord_label.setText(
                f"经纬度：{abs(loc['lat']):.5f}°{'N' if loc['lat'] >= 0 else 'S'} "
                f"{abs(loc['lon']):.5f}°{'E' if loc['lon'] >= 0 else 'W'}")
        else:
            self._coord_label.setText("经纬度：未设置（点「地图选点」）")

    def _on_place_typed(self):
        """已有坐标时，改地名只更新 label；无坐标不持久化（回车再按地名定位）。"""
        path = self._paths[0]
        loc = work_meta.get_location(path)
        if loc is not None:
            work_meta.set_location(path, loc[0], loc[1], self._place_edit.text().strip())
            self._set_status("已自动保存")

    def _geocode_place(self):
        """在地名框回车：按输入的地名正向地理编码定位（best-effort）。"""
        path = self._paths[0]
        q = self._place_edit.text().strip()
        if not q:
            return
        from src.core import geocode
        results = geocode.forward(q, limit=1)
        if results:
            lat, lon, name = results[0]
            work_meta.set_location(path, lat, lon, name)
            self._open_map_link.setEnabled(True)
            self._set_coord_text({"lat": lat, "lon": lon, "place": name})
            self._set_status(f"已按「{q}」定位")
        else:
            self._set_status(f"未找到地点「{q}」，可改用地图选点")

    def _open_map(self):
        from src.app.widgets.map_picker import MapPickDialog
        path = self._paths[0]
        loc = work_meta.get_location(path)
        dlg = MapPickDialog(self,
                            lat=loc[0] if loc else None,
                            lon=loc[1] if loc else None)
        if dlg.exec() == QDialog.Accepted:
            chosen = dlg.chosen()
            if chosen is None:
                return
            lat, lon = chosen
            work_meta.set_location(path, lat, lon, self._place_edit.text().strip())
            self._open_map_link.setEnabled(True)
            self._set_coord_text({"lat": lat, "lon": lon, "place": self._place_edit.text().strip()})
            self._set_status("已选点，正在回填地名…")
            self._reverse_geocode(lat, lon)

    def _reverse_geocode(self, lat: float, lon: float):
        """反向地理编码回填地名（网络，best-effort，线程执行避免卡 UI）。"""
        def _run():
            from src.core import geocode
            try:
                name = geocode.reverse(lat, lon)
            except Exception:
                name = None
            self.reverse_done.emit(lat, lon, name)
        threading.Thread(target=_run, daemon=True).start()

    def _apply_reverse(self, lat, lon, name):
        path = self._paths[0]
        loc = work_meta.get_location(path)
        if loc is None or abs(loc[0] - lat) > 1e-4 or abs(loc[1] - lon) > 1e-4:
            return
        place = (name or "").split(",")[0] if name else self._place_edit.text().strip()
        work_meta.set_location(path, lat, lon, place)
        self._place_edit.setText(place)
        self._set_status("已自动保存")

    def _clear_location(self, path):
        work_meta.clear_location(path)
        self._place_edit.clear()
        self._open_map_link.setEnabled(False)
        self._set_coord_text(None)
        self._set_status("已清除位置")

    def _open_in_map(self):
        loc = work_meta.get_location(self._paths[0])
        if not loc:
            return
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        from src.core import geocode
        QDesktopServices.openUrl(QUrl(geocode.map_url(loc[0], loc[1])))

    def _set_status(self, text):
        self._status.setText(text)

    # ------------------------------------------------------------------ 复制
    def _copy_all(self):
        from PySide6.QtGui import QGuiApplication

        lines = []
        if self._n <= 1:
            lines += [f"{k}：{v}" for k, v in getattr(self, "_rows", [])]
            if self._n == 1:
                path = self._paths[0]
                m = work_meta.get(path)
                lines.append("— 作品信息 —")
                lines.append(f"标题：{m['title'] or '（未填）'}")
                lines.append(f"描述：{m['description'] or '（未填）'}")
                if m["location"]:
                    loc = m["location"]
                    lines.append(f"拍摄位置：{loc['place'] or '—'} "
                                 f"({loc['lat']:.5f},{loc['lon']:.5f})")
        else:
            lines.append("\n".join(f"{k}：{v}" for k, v in getattr(self, "_rows", [])))
            lines.append("")
            lines.append("逐个文件：")
            for r in range(self._file_table.rowCount()):
                cells = [self._file_table.item(r, c).text()
                         for c in range(self._file_table.columnCount())]
                lines.append("　".join(cells))
        QGuiApplication.clipboard().setText("\n".join(lines))


def show_properties(paths, parent=None) -> "PhotoPropertiesDialog":
    """便捷入口：以模态方式打开属性对话框并返回实例。"""
    dlg = PhotoPropertiesDialog(paths, parent)
    dlg.exec()
    return dlg