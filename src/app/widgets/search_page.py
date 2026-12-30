"""智能检索：多条件组合 + 一句话检索 + 智能相册。

与图库页的分工：
- 图库是「浏览 + 轻整理」，筛选是**单维度**下拉（筛选 / 分类 / 标签各选一个）；
- 这里是「从几万张里把它找回来」——**多条件叠加**（拍摄时间范围 / 评分 /
  星级 / 收藏 / 类别 / 标签 / 关键词），加上一句话语义检索（AI 解析，失败
  自动本地兜底），并把当前条件**存成「智能相册」**反复调用。

所有条件判定都是本地缓存上的纯计算（评分缓存 / 打标缓存 / 拍摄时间缓存），
不联网逐张比对，毫秒级、零追加成本。
"""
import os

from PySide6.QtCore import QDate, QSize, Qt, QThread, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.app.widgets.file_dialogs import pick_directory
from src.app.widgets.flow_layout import FlowLayout, flow_pair, make_flow_host
from src.app.widgets.gallery_page import _decorate
from src.app.widgets.home_page import DragDirLineEdit
from src.app.workers.cull_workers import DirScanWorker, ThumbLoader
from src.config.settings import SettingsManager
from src.core import search as searchlib
from src.core import shoot_time
from src.core import photo_marks
from src.core.ai import tagger
from src.core.ai.score_cache import load_score
from src.core.culling.thumb_cache import ThumbCache
from src.core.scoring.scorer import grade
from src.utils.logger import get_logger

logger = get_logger()

ICON = QSize(184, 184)
GRID = QSize(196, 232)
DEFAULT_DIR_KEY = "gallery_dir"     # 目录沿用图库上次打开的文件夹


class SearchPage(QWidget):
    """智能检索页。"""

    def __init__(self):
        super().__init__()
        self._settings = SettingsManager()
        self._cache = ThumbCache(size=320)
        self._paths = []          # 当前目录的全部照片
        self._facts = {}          # path -> 事实字典（条件判定 + 展示用）
        self._hits = []           # 当前命中结果
        self._thumbs = {}         # path -> QPixmap
        self._cond = {}           # 当前条件
        self._scan_worker = None
        self._scan_token = 0
        self._thumb_loader = None
        self._album_name = ""
        self._build_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(QLabel("智能检索", objectName="pageTitle"))
        head.addStretch(1)
        head.addWidget(QLabel("组合条件或说一句话，从照片库里精确找回",
                              objectName="pageSub"))
        root.addLayout(head)

        # 目录行
        row_dir = QHBoxLayout()
        row_dir.setSpacing(8)
        row_dir.addWidget(QLabel("照片库"))
        self._dir_edit = DragDirLineEdit()
        self._dir_edit.setPlaceholderText("把照片文件夹拖到这里，或点「选择」")
        self._dir_edit.setText(self._settings.get_gallery_dir() or "")
        row_dir.addWidget(self._dir_edit, 1)
        btn_dir = QPushButton("选择")
        btn_dir.clicked.connect(self._choose_dir)
        row_dir.addWidget(btn_dir)
        btn_scan = QPushButton("扫描")
        btn_scan.setObjectName("primaryBtn")
        btn_scan.clicked.connect(self._scan)
        row_dir.addWidget(btn_scan)
        root.addLayout(row_dir)

        # 一句话检索行
        row_nl = QHBoxLayout()
        row_nl.setSpacing(8)
        self._nl_edit = QLineEdit()
        self._nl_edit.setPlaceholderText(
            "说一句话，如「去年黄昏的海边」「评分 85 以上的夜景」「雾里的山」")
        self._nl_edit.returnPressed.connect(self._run_nl)
        row_nl.addWidget(self._nl_edit, 1)
        self._nl_btn = QPushButton("解析并检索")
        self._nl_btn.clicked.connect(self._run_nl)
        row_nl.addWidget(self._nl_btn)
        self._nl_clear = QPushButton("清空")
        self._nl_clear.setToolTip("清空一句话与所有条件，回到全量")
        self._nl_clear.clicked.connect(self._reset_all)
        row_nl.addWidget(self._nl_clear)
        root.addLayout(row_nl)

        # 条件行（多条件叠加）
        row_cond = FlowLayout(h_spacing=8, v_spacing=6)
        self._date_from = QDateEdit()
        self._date_from.setCalendarPopup(True)
        self._date_from.setDisplayFormat("yyyy-MM-dd")
        self._date_from.setDate(QDate(2000, 1, 1))
        self._date_from.setSpecialValueText("不限")
        self._date_from.setMinimumDate(QDate(2000, 1, 1))
        self._date_from.setToolTip("起始日期（2000-01-01 = 不限）")
        self._date_from.dateChanged.connect(self._apply)
        self._date_from.lineEdit().deselect()
        self._date_to = QDateEdit()
        self._date_to.setCalendarPopup(True)
        self._date_to.setDisplayFormat("yyyy-MM-dd")
        self._date_to.setDate(QDate.currentDate())
        self._date_to.setToolTip("结束日期")
        self._date_to.dateChanged.connect(self._apply)
        self._date_to.lineEdit().deselect()
        self._date_any = QPushButton("不限时间")
        self._date_any.setToolTip("清空时间范围")
        self._date_any.clicked.connect(self._clear_dates)
        date_pair = flow_pair("拍摄时间", self._date_from, QLabel("→"),
                              self._date_to, self._date_any)
        date_pair.setToolTip("按拍摄时间（EXIF）筛选；起始 2000-01-01 = 不限")
        row_cond.addWidget(date_pair)

        self._min_score = QSpinBox()
        self._min_score.setRange(0, 100)
        self._min_score.setValue(0)
        self._min_score.setFixedWidth(72)
        self._min_score.setToolTip("AI 评分下限，0 = 不限（未评分的照片不满足）")
        self._min_score.valueChanged.connect(self._apply)
        row_cond.addWidget(flow_pair("评分 ≥", self._min_score))

        self._min_stars = QComboBox()
        self._min_stars.addItem("不限", 0)
        for n in range(1, 6):
            self._min_stars.addItem("★" * n, n)
        self._min_stars.currentIndexChanged.connect(self._apply)
        row_cond.addWidget(flow_pair("星级 ≥", self._min_stars))

        self._fav_only = QCheckBox("只看收藏")
        self._fav_only.toggled.connect(self._apply)
        row_cond.addWidget(self._fav_only)

        self._cat = QComboBox()
        self._cat.addItem("全部", "")
        self._cat.currentIndexChanged.connect(self._apply)
        row_cond.addWidget(flow_pair("类别", self._cat))

        self._tag = QComboBox()
        self._tag.addItem("全部标签", "")
        self._tag.currentIndexChanged.connect(self._apply)
        row_cond.addWidget(flow_pair("标签", self._tag))

        self._kw = QLineEdit()
        self._kw.setFixedWidth(150)
        self._kw.setPlaceholderText("文件名/图说/标签")
        self._kw.textChanged.connect(self._apply)
        row_cond.addWidget(flow_pair("关键词", self._kw))

        btn_reset = QPushButton("重置条件")
        btn_reset.clicked.connect(self._reset_cond)
        row_cond.addWidget(btn_reset)
        root.addWidget(make_flow_host(row_cond))

        # 智能相册行
        row_album = QHBoxLayout()
        row_album.setSpacing(8)
        row_album.addWidget(QLabel("智能相册"))
        self._album_combo = QComboBox()
        self._album_combo.setMinimumWidth(200)
        self._album_combo.setToolTip("保存过的条件组合，选中即可一键复用")
        self._album_combo.activated.connect(self._apply_album)
        row_album.addWidget(self._album_combo)
        btn_save = QPushButton("存为相册")
        btn_save.setToolTip("把当前条件保存为智能相册，下次一键调用")
        btn_save.clicked.connect(self._save_album)
        row_album.addWidget(btn_save)
        btn_del = QPushButton("删除相册")
        btn_del.clicked.connect(self._delete_album)
        row_album.addWidget(btn_del)
        row_album.addStretch(1)
        row_album.addWidget(QLabel("双击照片看大图", objectName="pageSub"))
        root.addLayout(row_album)

        # 结果区
        self._result = QLabel("选择一个照片文件夹后点「扫描」", objectName="pageSub")
        root.addWidget(self._result)

        self._progress = QProgressBar()
        self._progress.setVisible(False)
        root.addWidget(self._progress)

        self._grid = QListWidget()
        self._grid.setViewMode(QListWidget.IconMode)
        self._grid.setIconSize(ICON)
        self._grid.setResizeMode(QListWidget.Adjust)
        self._grid.setMovement(QListWidget.Static)
        self._grid.setWrapping(True)
        self._grid.setSpacing(6)
        self._grid.setFrameShape(QFrame.NoFrame)
        self._grid.setUniformItemSizes(True)      # 结果格等高（无分组头）
        self._grid.setBatchSize(1000)
        self._grid.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._grid.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._grid.setTextElideMode(Qt.ElideRight)
        self._grid.itemDoubleClicked.connect(self._open_item)
        root.addWidget(self._grid, 1)

        row_act = QHBoxLayout()
        row_act.setSpacing(8)
        self._fav_btn = QPushButton("收藏所选")
        self._fav_btn.clicked.connect(lambda: self._set_fav(True))
        row_act.addWidget(self._fav_btn)
        self._unfav_btn = QPushButton("取消收藏")
        self._unfav_btn.clicked.connect(lambda: self._set_fav(False))
        row_act.addWidget(self._unfav_btn)
        self._reveal_btn = QPushButton("在访达中显示")
        self._reveal_btn.clicked.connect(self._reveal)
        row_act.addWidget(self._reveal_btn)
        row_act.addStretch(1)
        root.addLayout(row_act)

        self._refresh_albums()
        self._refresh_facets({}, {}, {})

    # ------------------------------------------------------------ 目录/扫描
    def _choose_dir(self):
        d = pick_directory(self, "选择照片文件夹", self._dir_edit.text().strip())
        if d:
            self._dir_edit.setText(d)

    def showEvent(self, event):
        """切进本页时取消日期框的文本全选：QDateEdit 显示 specialValueText
        （「不限」）时会被 Qt 全选，渲染成蓝底白字，像蓝色高亮一样突兀。"""
        super().showEvent(event)
        for w in (self._date_from, self._date_to):
            w.lineEdit().deselect()

    def on_enter(self):
        """从其他页切进来：若本页还没扫描过，沿用图库当前目录。"""
        if not self._paths:
            d = self._settings.get_gallery_dir() or ""
            if d and os.path.isdir(d) and self._dir_edit.text().strip() != d:
                self._dir_edit.setText(d)

    def _scan(self):
        folder = self._dir_edit.text().strip()
        if not folder or not os.path.isdir(folder):
            QMessageBox.warning(self, "智能检索", "请选择有效的照片文件夹。")
            return
        if self._scan_worker is not None and self._scan_worker.isRunning():
            return
        self._scan_token += 1
        self._progress.setVisible(True)
        self._progress.setRange(0, 0)
        self._result.setText(f"正在扫描 {os.path.basename(folder) or folder} …")
        worker = DirScanWorker(folder, token=self._scan_token, parent=self)
        worker.done.connect(self._on_scanned)
        worker.finished.connect(lambda w=worker: w.deleteLater())
        self._scan_worker = worker
        worker.start()

    def _on_scanned(self, token, paths):
        if token != self._scan_token:
            return
        self._progress.setVisible(False)
        self._paths = list(paths)
        self._settings.set_gallery_dir(self._dir_edit.text().strip())
        self._build_facts()
        self._refresh_facets()
        self._apply()

    def _build_facts(self):
        """组装每张照片的「事实」：评分/类别/星级/收藏/标签/拍摄时间。

        星级与收藏统一取自 photo_marks（唯一标注源）；批量只读用 peek，不落空条目。
        """
        shots = shoot_time.cached_many(self._paths)
        tags_map = tagger.cached_many(self._paths)
        facts = {}
        for p in self._paths:
            try:
                mtime = os.path.getmtime(p)
            except OSError:
                mtime = 0
            data = load_score(p, mtime) or {}
            total = data.get("total")
            td = tags_map.get(p) or {}
            mark = photo_marks.peek(p)
            facts[p] = {
                "score": float(total) if total is not None else None,
                "grade_str": grade(float(total)) if total is not None else "",
                "category": str(data.get("category", "") or ""),
                "stars": int(mark.get("stars") or 0),
                "fav": bool(mark.get("fav")),
                "exported": bool(mark.get("exported")),
                "tags": list(td.get("tags") or []),
                "shot": shots.get(p, "") or "",
                "name": os.path.basename(p),
                "text": " ".join(str(td.get(k, "") or "") for k in
                                 ("caption", "scene", "mood")),
            }
        self._facts = facts

    def _refresh_facets(self, *args):
        """把库里出现过的类别/标签填进下拉（只读缓存，零开销）。"""
        cats = sorted({f["category"] for f in self._facts.values() if f["category"]})
        cur_cat = self._cat.currentData()
        self._cat.blockSignals(True)
        self._cat.clear()
        self._cat.addItem("全部", "")
        for c in cats:
            self._cat.addItem(c, c)
        i = self._cat.findData(cur_cat)
        self._cat.setCurrentIndex(i if i >= 0 else 0)
        self._cat.blockSignals(False)

        counts = {}
        for f in self._facts.values():
            for t in f["tags"]:
                counts[t] = counts.get(t, 0) + 1
        cur_tag = self._tag.currentData()
        self._tag.blockSignals(True)
        self._tag.clear()
        self._tag.addItem("全部标签", "")
        for t, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            self._tag.addItem(f"{t} · {n}", t)
        i = self._tag.findData(cur_tag)
        self._tag.setCurrentIndex(i if i >= 0 else 0)
        self._tag.blockSignals(False)

    # ---------------------------------------------------------------- 条件
    def _collect(self):
        from_d = self._date_from.date()
        # 2000-01-01 视为「不限」（QDateEdit 无「空值」态，用哨兵表示）
        date_from = "" if from_d <= QDate(2000, 1, 1) else from_d.toString("yyyy-MM-dd")
        to_d = self._date_to.date()
        date_to = "" if to_d >= QDate.currentDate() else to_d.toString("yyyy-MM-dd")
        return searchlib.normalize_cond({
            "date_from": date_from,
            "date_to": date_to,
            "min_score": self._min_score.value() or None,
            "min_stars": self._min_stars.currentData() or 0,
            "fav_only": self._fav_only.isChecked(),
            "category": self._cat.currentData() or "",
            "tags_any": [self._tag.currentData()] if self._tag.currentData() else [],
            "keywords": [w for w in self._kw.text().split() if w],
        })

    def _clear_dates(self):
        self._date_from.blockSignals(True)
        self._date_to.blockSignals(True)
        self._date_from.setDate(QDate(2000, 1, 1))
        self._date_to.setDate(QDate.currentDate())
        self._date_from.blockSignals(False)
        self._date_to.blockSignals(False)
        self._apply()

    def _reset_cond(self):
        for w, val in ((self._min_score, 0),):
            w.blockSignals(True)
            w.setValue(val)
            w.blockSignals(False)
        self._min_stars.blockSignals(True)
        self._min_stars.setCurrentIndex(0)
        self._min_stars.blockSignals(False)
        self._fav_only.blockSignals(True)
        self._fav_only.setChecked(False)
        self._fav_only.blockSignals(False)
        self._cat.blockSignals(True)
        self._cat.setCurrentIndex(0)
        self._cat.blockSignals(False)
        self._tag.blockSignals(True)
        self._tag.setCurrentIndex(0)
        self._tag.blockSignals(False)
        self._kw.blockSignals(True)
        self._kw.clear()
        self._kw.blockSignals(False)
        self._clear_dates()

    def _reset_all(self):
        self._nl_edit.clear()
        self._reset_cond()

    def _apply(self, *args):
        self._cond = self._collect()
        self._hits = searchlib.apply_filters(self._paths, self._facts, self._cond)
        self._rebuild_grid()

    # ------------------------------------------------------- 一句话检索
    def _run_nl(self):
        text = self._nl_edit.text().strip()
        if not text:
            return
        if not self._paths:
            QMessageBox.information(self, "智能检索", "请先选择一个照片文件夹并扫描。")
            return
        s = self._settings
        model = None
        if s.get_text_api_key():
            try:
                from src.core.ai.factory import build_text_model
                model = build_text_model(s.get_text_model_id(), s.get_text_api_key(),
                                         base_url_override=s.get_text_base_url(),
                                         model_override=s.get_text_model_override())
            except Exception as exc:
                logger.warning("智能检索：构建文本模型失败，改用本地匹配：%s", exc)
        from src.core.ai import finder
        items = [{"path": p, **{k: v for k, v in f.items() if k != "grade_str"}}
                 for p, f in self._facts.items()]
        try:
            result = finder.search(
                text, items, text_model=model,
                available_tags=[t for t, _ in tagger.all_tags()],
                categories=sorted({f["category"] for f in self._facts.values()
                                   if f["category"]}),
                years=sorted({f["shot"][:4] for f in self._facts.values()
                              if f["shot"]} - {""}),
            )
        except Exception as exc:
            logger.warning("智能检索失败：%s", exc)
            QMessageBox.warning(self, "智能检索", f"检索失败：{exc}")
            return
        how = "AI 解析" if result.get("used_ai") else "本地匹配"
        self._cond = searchlib.cond_from_query(result.get("query") or {})
        self._hits = [it["path"] for it in result.get("hits") or []]
        # 把解析出的条件回填到界面，让用户看得见「AI 理解成了什么」
        self._reflect_cond(self._cond)
        self._rebuild_grid()
        self._result.setText(
            f"{how}：命中 {len(self._hits)} 张 · "
            f"{searchlib.describe(self._cond)}  {result.get('reason', '')}")

    def _reflect_cond(self, cond):
        """把条件回填界面（不触发重复检索）。"""
        c = searchlib.normalize_cond(cond)
        widgets = (self._min_score, self._min_stars, self._fav_only,
                   self._cat, self._tag, self._kw)
        for w in widgets:
            w.blockSignals(True)
        self._min_score.setValue(int(c["min_score"] or 0))
        i = self._min_stars.findData(int(c["min_stars"] or 0))
        self._min_stars.setCurrentIndex(max(0, i))
        self._fav_only.setChecked(bool(c["fav_only"]))
        i = self._cat.findData(c["category"])
        self._cat.setCurrentIndex(i if i >= 0 else 0)
        tag = (c["tags_any"] or [""])[0]
        i = self._tag.findData(tag)
        self._tag.setCurrentIndex(i if i >= 0 else 0)
        self._kw.setText(" ".join(c["keywords"] or []))
        for w in widgets:
            w.blockSignals(False)

    # ------------------------------------------------------------ 智能相册
    def _refresh_albums(self):
        self._album_combo.blockSignals(True)
        self._album_combo.clear()
        self._album_combo.addItem("选择相册…", "")
        for name in self._settings.get_search_albums():
            self._album_combo.addItem(name, name)
        self._album_combo.blockSignals(False)

    def _save_album(self):
        cond = self._collect()
        if searchlib.is_empty(cond):
            QMessageBox.information(self, "智能相册", "当前没有条件可保存，先设置筛选条件。")
            return
        default = searchlib.describe(cond)[:24]
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "存为智能相册", "相册名：", text=default)
        name = (name or "").strip()
        if not ok or not name:
            return
        self._settings.set_search_album(name, cond)
        self._refresh_albums()
        self._album_combo.setCurrentIndex(max(0, self._album_combo.findData(name)))
        self._result.setText(f"已保存智能相册「{name}」：{searchlib.describe(cond)}")

    def _apply_album(self, _idx):
        name = self._album_combo.currentData()
        if not name:
            return
        cond = self._settings.get_search_album(name) or {}
        self._reflect_cond(cond)
        self._album_name = name
        self._apply()
        self._result.setText(
            f"智能相册「{name}」：命中 {len(self._hits)} 张 · {searchlib.describe(cond)}")

    def _delete_album(self):
        name = self._album_combo.currentData()
        if not name:
            return
        if QMessageBox.question(self, "删除智能相册", f"确定删除「{name}」？") == QMessageBox.Yes:
            self._settings.delete_search_album(name)
            self._refresh_albums()

    # ---------------------------------------------------------------- 结果
    def _rebuild_grid(self):
        self._grid.clear()
        self._thumbs.clear()
        for p in self._hits:
            f = self._facts.get(p) or {}
            item = QListWidgetItem(os.path.basename(p))
            item.setData(Qt.UserRole, p)
            item.setSizeHint(GRID)
            item.setTextAlignment(Qt.AlignHCenter | Qt.AlignBottom)
            self._grid.addItem(item)
        if not self._paths:
            self._result.setText("选择一个照片文件夹后点「扫描」")
            return
        self._result.setText(
            f"命中 {len(self._hits)} / {len(self._paths)} 张 · "
            f"{searchlib.describe(self._cond)}")
        if self._hits:
            self._start_thumbs()

    def _start_thumbs(self):
        if self._thumb_loader is not None and self._thumb_loader.isRunning():
            self._thumb_loader.stop()
            return
        worker = ThumbLoader(self._cache, list(self._hits), self._scan_token, self)
        worker.thumb_ready.connect(self._on_thumb)
        worker.finished.connect(lambda w=worker: self._thumb_finished(w))
        self._thumb_loader = worker
        worker.start()

    def _thumb_finished(self, worker):
        if self._thumb_loader is worker:
            self._thumb_loader = None
        worker.deleteLater()

    def _on_thumb(self, token, idx, data):
        if idx >= len(self._hits):
            return
        path = self._hits[idx]
        pm = QPixmap()
        pm.loadFromData(data)
        if pm.isNull():
            return
        self._thumbs[path] = pm
        row = self._row_of(path)
        if row < 0:
            return
        f = self._facts.get(path) or {}
        item = self._grid.item(row)
        if item is not None and item.data(Qt.UserRole) == path:
            item.setIcon(QIcon(_decorate(pm, bool(f.get("fav")),
                                         f.get("score"), f.get("grade_str", ""),
                                         stars=int(f.get("stars") or 0),
                                         exported=bool(f.get("exported")))))

    def _row_of(self, path: str) -> int:
        for i in range(self._grid.count()):
            it = self._grid.item(i)
            if it is not None and it.data(Qt.UserRole) == path:
                return i
        return -1

    def _selected_paths(self):
        out = []
        for idx in self._grid.selectedIndexes():
            it = self._grid.item(idx.row())
            p = it.data(Qt.UserRole) if it else None
            if p and p not in out:
                out.append(p)
        return out

    def _set_fav(self, on: bool):
        paths = self._selected_paths()
        if not paths:
            QMessageBox.information(self, "智能检索", "请先选中照片（Ctrl/⌘ 多选）。")
            return
        for p in paths:
            photo_marks.set_fav(p, on)
            if p in self._facts:
                self._facts[p]["fav"] = on
        for p in paths:
            row = self._row_of(p)
            it = self._grid.item(row) if row >= 0 else None
            pm = self._thumbs.get(p)
            f = self._facts.get(p) or {}
            if it is not None and pm is not None:
                it.setIcon(QIcon(_decorate(pm, bool(f.get("fav")),
                                           f.get("score"), f.get("grade_str", ""),
                                           stars=int(f.get("stars") or 0),
                                           exported=bool(f.get("exported")))))
        self._result.setText(f"已{'收藏' if on else '取消收藏'} {len(paths)} 张")

    def _reveal(self):
        paths = self._selected_paths()
        if not paths:
            return
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(paths[0])))

    def _open_item(self, item):
        path = item.data(Qt.UserRole) if item else None
        if not path:
            return
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # ------------------------------------------------------------ 生命周期
    def is_running(self) -> bool:
        for w in (self._scan_worker, self._thumb_loader):
            try:
                if w is not None and w.isRunning():
                    return True
            except RuntimeError:
                continue
        return False

    def wait_workers(self, timeout_ms: int = 10000) -> bool:
        from src.app.workers.worker_cleanup import disconnect_signals
        ok = True
        for w in (self._scan_worker, self._thumb_loader):
            if w is None:
                continue
            try:
                if w.isRunning():
                    stop = getattr(w, "stop", None)
                    if callable(stop):
                        stop()
                    if not w.wait(timeout_ms):
                        ok = False
                # 已结束的 worker 同样要断：它的 queued done 可能还没投递，
                # 界面销毁后才投递就会 segfault（原来这里直接 continue 漏掉了）
                disconnect_signals(w)
            except RuntimeError:
                continue
        return ok and not self.is_running()
