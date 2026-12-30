"""AI 提示词修图（左侧栏第 7 个页面）：提示词库 + 一键应用到照片。

设计取舍（改前先读）：
- 照片来源**只有**「图库当前选中的照片」一种，**故意不提供整文件夹全选**——
  那可能一次几百张 = 几百次计费；宁可用户多选几次。
- 界面同时是**提示词库管理器**（新建/改/删/保存），因为用户的需求就是
  「保存的提示词一键应用」。
- 三条约束在界面上直接可见：常驻「N 张 = N 次调用（每次计费）」、开始前二次
  确认、结果**一律写新文件**原图不动。
"""
import os
import time

from PySide6.QtCore import QSize, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QSlider, QSplitter, QVBoxLayout, QWidget,
)

from src.core.retouch.prompt_library import load_prompts, save_prompts
from src.utils.logger import get_logger

logger = get_logger()


# 图像编辑 API 单张实测要 100 秒上下（服务端推理，本地只占 1~2 秒），
# 原来串行跑 N 张 = N×100 秒。改成有限并发，纯等待（IO），不抢 GIL。
# 3 路是保守值：再高容易撞 Ark 的限流（429），得不偿失。
API_WORKERS = 3
# 撞限流时退避重试一次，别直接判失败让用户重跑全部。
_RATE_LIMIT_HINTS = ("429", "rate limit", "ratelimit", "too many requests")


def _drive(paths, do_one, *, workers: int = API_WORKERS,
           should_stop=lambda: False, on_event=None):
    """并发跑一批，返回 (成功数, 事件列表)。

    `events` 形如 [(kind, path, payload)]，kind ∈ {"done", "fail"}。
    **抽成纯函数是为了能不启线程直接测**（跨线程信号在测试里很难收）。

    `on_event(kind, path, payload)`：出一张就回调一次。它在 `_drive` 所在的
    线程里被调用（不在线程池里），所以 `_EditWorker` 直接转发成 Qt 信号是安全的。
    没有它就得等整批跑完才一次性报：处理 10 张的 10 分钟里界面毫无反馈，
    进度条卡在 0、最后跳满。**必须边跑边报。**
    """
    import time
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    done, events = 0, []
    pending = {}

    def _guarded(p):
        try:
            return do_one(p)
        except Exception as e:
            # 生产里失败一律走**异常**（image_edit：成功返路径、失败抛 RuntimeError），
            # 所以限流判断必须捕异常——原来只检查返回值，真撞 429 时反而漏重试。
            if not any(h in str(e).lower() for h in _RATE_LIMIT_HINTS):
                raise               # 真错误不重试，重试只会更慢
            time.sleep(3)
            return do_one(p)        # 再失败就把异常抛出去，按 fail 事件处理

    ex = ThreadPoolExecutor(max_workers=max(1, workers))
    try:
        for p in paths:
            if should_stop():
                break
            pending[ex.submit(_guarded, p)] = p
        while pending:
            finished, _ = wait(pending, timeout=0.2,
                               return_when=FIRST_COMPLETED)
            for f in finished:
                p = pending.pop(f)
                try:
                    ev = ("done", p, f.result())
                    done += 1
                except Exception as e:      # 逐张失败不影响其它张
                    ev = ("fail", p, str(e))
                events.append(ev)
                if on_event is not None:
                    on_event(*ev)           # 立刻报，别等整批跑完
            if should_stop():
                for f in pending:
                    f.cancel()
                break
    finally:
        # 不用 `with ThreadPoolExecutor`：它退出时会 join 所有线程。
        # `f.cancel()` 只取消**还没开始**的，已经在飞的那几张照跑不误
        # （真 API 单张 ~100 秒），于是点完取消 UI 还得干等它们跑完——
        # 按钮全灰、进度条不动，看着就是卡死。取消时改成「不等了」：
        # 界面立刻收尾，剩下的请求留在后台自己结束（结果已作废，不回传，见 _emit）。
        # 正常跑完仍然 wait=True：把线程池收干净再返回，别留下活线程到处跑。
        ex.shutdown(wait=not should_stop(), cancel_futures=True)
    return done, events


class _EditWorker(QThread):
    """并发处理：逐张调用图像编辑 API（每次都计费）。"""

    done_one = Signal(str, str)        # 原路径, 结果路径
    failed_one = Signal(str, str)      # 原路径, 原因
    progressed = Signal(int, int)      # 已处理, 总数
    finished_all = Signal(int, list)   # 成功数, [(路径, 原因)]

    def __init__(self, paths, prompt, api_key="", model="", base_url="",
                 strength=1.0, workers=API_WORKERS, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._prompt = prompt
        self._api_key, self._model, self._base_url = api_key, model, base_url
        self._strength = strength
        self._workers = workers
        self._stop = False
        self._seen = 0            # 已出结果的张数（进度分母是总张数，不是已报事件数）
        self._closed = False      # 收尾后置位：取消后残留线程的结果不许再往回发

    @property
    def stopped(self) -> bool:
        """这一批是不是被用户中途叫停的（`_on_finished` 要靠它说人话）。"""
        return self._stop

    def stop(self):
        self._stop = True

    def _emit(self, kind, path, payload):
        """出一张就转发成信号——进度条/结果列表因此是**实时**的。"""
        if self._closed:
            return          # 点过取消：在飞的那几张结果作废，别再去碰可能已销毁的界面
        try:
            if kind == "done":
                self.done_one.emit(path, payload)
            else:
                self.failed_one.emit(path, payload)
            self._seen += 1
            self.progressed.emit(self._seen, len(self._paths))
        except RuntimeError:
            return          # 页面已关闭

    def run(self):
        done, events = _drive(self._paths, self._one, workers=self._workers,
                              should_stop=lambda: self._stop, on_event=self._emit)
        # 每张的结果已在 _emit 里实时报过；这里只做收尾汇总
        failed = [(p, msg) for k, p, msg in events if k == "fail"]
        self._closed = True
        self.finished_all.emit(done, failed)

    def _one(self, path):
        from src.core.ai.image_edit import edit_image
        # strength 对万相 = 改动强度（1.0 接近重生成），必须传过去，
        # 否则走默认 0.5 又是一张“脸和场景全换”的图。豆包分支会忽略它。
        return edit_image(path, self._prompt, api_key=self._api_key,
                          model=self._model, base_url=self._base_url,
                          strength=self._strength)


class _ThumbWorker(QThread):
    """后台生成缩略图（原图 10~16MB，不能在主线程解码）。

    `paths` 是**有限列表**：跑完即结束（`finished` 会被发），调用方/测试都能安心等。
    `stop()` 只是让它在两张之间尽快退出，别把队列里剩下的全解完。
    """

    done = Signal(str, bytes)      # 路径, JPEG bytes
    failed = Signal(str)

    def __init__(self, paths, parent=None):
        super().__init__(parent)
        self._paths = list(paths or [])
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        from src.core.image_io import make_thumbnail
        for p in self._paths:
            if self._stop:
                return
            try:
                data = make_thumbnail(p, 256)
            except Exception:
                self.failed.emit(p)
                continue
            # 注意：解码失败时 make_thumbnail 返回 None（不抛），必须也报 failed，
            # 否则坏文件会留下一块永远空白的缩略图、用户还不知道出了事。
            if data:
                self.done.emit(p, data)
            else:
                self.failed.emit(p)


class _PreviewDialog(QDialog):
    """双击缩略图后的大图预览。Esc / 「关闭」退出。"""

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(os.path.basename(path))
        self.resize(900, 700)
        lay = QVBoxLayout(self)
        self._label = QLabel("载入中…")
        self._label.setAlignment(Qt.AlignCenter)
        lay.addWidget(self._label, 1)
        b = QPushButton("关闭")
        b.clicked.connect(self.accept)
        lay.addWidget(b)
        self._path = path
        QTimer.singleShot(0, self._load)

    def _load(self):
        """载入大图。两处坑：
        1) `QLabel.setPixmap()` 会**清空文本**，所以失败提示只能在 setPixmap 之前判好；
        2) `QPixmap.loadFromData(None)` 在 PySide6 里不抛异常、isNull() 还会是 False
           → 必须自己判 `data` 是否为空。
        另外整段要防御：这是 singleShot 回调，用户可能在解码完成前就关了窗口。
        """
        pix, msg = None, ""
        try:
            from PySide6.QtGui import QPixmap
            from src.core.image_io import make_thumbnail
            data = make_thumbnail(self._path, 1600)
            if data:
                pix = QPixmap()
                pix.loadFromData(data)
                if pix.isNull():
                    pix = None
            if pix is None:
                msg = "无法预览这张图"
        except Exception as e:
            pix, msg = None, f"无法预览：{e}"
        try:
            if pix is None:
                self._label.setText(msg)
            else:
                self._label.setPixmap(pix.scaled(
                    self._label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        except RuntimeError:
            pass          # 窗口已关闭，标签都没了，报错没意义


class _CompareDialog(QDialog):
    """结果 vs 原图 并排对比。左右各一张，同尺寸缩放，看差异最直观。"""

    def __init__(self, before: str, after: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("对比")
        self.resize(1180, 720)
        row = QHBoxLayout(self)
        self._imgs = []
        for cap, path in (("原图", before), ("结果", after)):
            col = QVBoxLayout()
            cap_lb = QLabel(cap)
            cap_lb.setAlignment(Qt.AlignCenter)
            lb = QLabel("载入中…")
            lb.setAlignment(Qt.AlignCenter)
            lb.setMinimumWidth(560)
            col.addWidget(cap_lb)
            col.addWidget(lb, 1)
            row.addLayout(col, 1)
            self._imgs.append((path, lb))
        b = QPushButton("关闭")
        b.clicked.connect(self.accept)
        row.addWidget(b, 0, Qt.AlignBottom)
        QTimer.singleShot(0, self._load)

    def _load(self):
        from PySide6.QtGui import QPixmap
        from src.core.image_io import make_thumbnail
        for path, lb in self._imgs:
            try:
                pix = QPixmap()
                pix.loadFromData(make_thumbnail(path, 1400))
                if not pix.isNull():
                    lb.setPixmap(pix.scaled(lb.size(), Qt.KeepAspectRatio,
                                            Qt.SmoothTransformation))
                else:
                    lb.setText("无法载入")
            except Exception as e:
                try:
                    lb.setText(f"无法载入：{e}")
                except RuntimeError:
                    pass
        # 窗口尺寸变了要重算缩放（上面的 scaled 用的是旧尺寸）
        for path, lb in self._imgs:
            try:
                if not lb.pixmap().isNull():
                    lb.setPixmap(lb.pixmap().scaled(lb.size(), Qt.KeepAspectRatio,
                                                    Qt.SmoothTransformation))
            except RuntimeError:
                return          # singleShot 迟到：弹窗已销毁，别再碰已删控件


class PromptEditPage(QWidget):
    """提示词库 + 一键应用到照片（固定走图像编辑 API）。

    照片来源有三种：图库当前选中、文件选择框、**直接把文件拖到本页**。
    """

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)          # 支持直接拖照片进来
        self._settings = settings
        self._paths = []
        self._items = load_prompts(settings)
        self._worker = None
        self._thumb_worker = None
        self._res_thumb_workers = []   # 结果缩略图线程（一张一个，退出时要全等）
        self._done = []
        self._failed = []          # 本轮失败 [(路径, 原因)]：要在列表里留痕，不能只飘一句状态栏
        self._history = []
        self._gallery = None

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        head = QLabel("AI 提示词修图", objectName="pageTitle")
        root.addWidget(head)
        root.addWidget(QLabel("用保存的提示词调用图像编辑模型重绘照片；"
                              "结果写成新文件，原图不动。", objectName="pageSub"))

        src = QHBoxLayout()
        self._take_btn = QPushButton("取图库当前选中的照片")
        self._take_btn.setToolTip("先到「图库」页选中照片（可多选），再回来点这个")
        self._take_btn.clicked.connect(self._take_from_gallery)
        src.addWidget(self._take_btn)
        b_pick = QPushButton("选择文件…")
        b_pick.clicked.connect(self._pick_files)
        src.addWidget(b_pick)
        b_clear = QPushButton("清空")
        b_clear.clicked.connect(self._clear_paths)
        src.addWidget(b_clear)
        self._src_label = QLabel("尚未选择照片 —— 也可以直接把照片拖到这个页面",
                                 objectName="pageSub")
        src.addWidget(self._src_label, 1)
        # 强度滑块并到来源行右侧：它只对万相生效，豆包会忽略，不该独占一行
        self._strength_label = QLabel("强度")
        self._strength_label.setStyleSheet("color:rgba(235,235,245,160);")
        src.addWidget(self._strength_label)
        self._strength = QSlider(Qt.Horizontal)
        self._strength.setRange(10, 100)
        # 默认 35：万相的 strength 是「改动强度」，1.0 基本等于整张重生成
        self._strength.setValue(35)
        self._strength.setFixedWidth(110)
        self._strength.setToolTip(
            "只对百炼万相生效：越小越靠近原图，越大越接近重生成。\n"
            "豆包/其他模型会忽略这个值。")
        src.addWidget(self._strength)
        root.addLayout(src)

        # 2026-10-07：本地滤镜整条路已删除，固定走 AI API，所以不再有「处理方式」下拉。
        self._thumbs = QListWidget()
        self._thumbs.setViewMode(QListWidget.IconMode)
        self._thumbs.setResizeMode(QListWidget.Adjust)
        self._thumbs.setIconSize(QSize(88, 88))
        self._thumbs.setFixedHeight(112)
        self._thumbs.setFlow(QListWidget.LeftToRight)
        self._thumbs.setWrapping(False)
        self._thumbs.setMovement(QListWidget.Static)
        self._thumbs.itemDoubleClicked.connect(self._on_thumb_activated)
        self._thumbs.setToolTip("双击可放大预览；选中后按 Delete 移除")
        self._thumbs.setVisible(False)      # 没照片时不占地方（原来白占 112px）
        root.addWidget(self._thumbs)

        self._split = QSplitter(Qt.Vertical)          # 上下可拖，源图区/结果区不再挤压提示词库
        mid = QHBoxLayout()
        left = QVBoxLayout()
        self._list = QListWidget()
        self._list.currentRowChanged.connect(self._on_row_changed)
        left.addWidget(self._list, 1)
        row = QHBoxLayout()
        b_new = QPushButton("新建")
        b_new.clicked.connect(self._on_new)
        b_del = QPushButton("删除")
        b_del.clicked.connect(self._on_delete)
        row.addWidget(b_new)
        row.addWidget(b_del)
        row.addStretch(1)
        left.addLayout(row)
        mid.addLayout(left, 1)

        right = QVBoxLayout()
        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("名称"))
        self._name = QLineEdit()
        name_row.addWidget(self._name, 1)
        b_save = QPushButton("保存到库")
        b_save.clicked.connect(self._on_save)
        name_row.addWidget(b_save)          # 跟着名称行，别横跨整页
        right.addLayout(name_row)
        right.addWidget(QLabel("提示词（发给图像编辑模型的指令）"))
        self._prompt = QPlainTextEdit()
        self._prompt.setMinimumHeight(200)   # 预置文案 300~500 字，原来只露 3 行
        right.addWidget(self._prompt, 1)
        mid.addLayout(right, 1)
        upper = QWidget()
        upper.setLayout(mid)
        self._split.addWidget(upper)                  # 上：提示词库 + 编辑区

        self._info = QLabel("")
        self._info.setStyleSheet("color:rgba(235,235,245,160);")
        root.addWidget(self._info)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        self._status.setStyleSheet("color:rgba(235,235,245,160);font-size:12px;")
        root.addWidget(self._status)

        self._progress = QProgressBar()
        self._progress.setTextVisible(True)
        self._progress.setFixedHeight(18)
        self._progress.setVisible(False)     # 没开始处理时不显示空槽
        root.addWidget(self._progress)

        # ---- 结果区：处理完成后直接在这里点开对比，别让用户去文件夹里翻 ----
        res_head = QHBoxLayout()
        res_head.addWidget(QLabel("结果 / 历史（双击可对比原图）", objectName="pageSub"))
        res_head.addStretch(1)
        b_clear_hist = QPushButton("清空历史")
        b_clear_hist.setToolTip("只删列表里的记录，**不会删磁盘上的图片文件**")
        b_clear_hist.clicked.connect(self._on_clear_history)
        res_head.addWidget(b_clear_hist)
        b_open_dir = QPushButton("在访达中打开文件夹")
        b_open_dir.clicked.connect(self._open_result_dir)
        res_head.addWidget(b_open_dir)
        self._result_list = QListWidget()
        self._result_list.setViewMode(QListWidget.IconMode)
        self._result_list.setResizeMode(QListWidget.Adjust)
        self._result_list.setIconSize(QSize(96, 96))
        self._result_list.setFixedHeight(120)
        self._result_list.itemDoubleClicked.connect(self._on_result_activated)
        lower = QWidget()
        lower_lay = QVBoxLayout(lower)
        lower_lay.setContentsMargins(0, 4, 0, 0)
        lower_lay.addLayout(res_head)
        lower_lay.addWidget(self._result_list)
        self._split.addWidget(lower)                  # 下：结果 / 历史
        self._split.setStretchFactor(0, 3)
        self._split.setStretchFactor(1, 1)
        self._split.setChildrenCollapsible(False)
        self._result_list.setMinimumHeight(96)
        upper.setMinimumHeight(220)
        root.addWidget(self._split, 1)

        bottom = QHBoxLayout()
        self._cancel_btn = QPushButton("停止")
        self._cancel_btn.setEnabled(False)
        self._cancel_btn.clicked.connect(self._on_stop)
        self._run_btn = QPushButton("开始处理")
        self._run_btn.setObjectName("primaryBtn")
        self._run_btn.clicked.connect(self._on_run)
        bottom.addStretch(1)
        bottom.addWidget(self._cancel_btn)
        bottom.addWidget(self._run_btn)
        root.addLayout(bottom)

        self._reload_list()
        self._load_history()
        self._refresh_info()

    def set_gallery(self, gallery):
        """注入图库页（取当前选中用）。"""
        self._gallery = gallery

    # ---------------- 照片来源 ----------------
    def _pick_files(self):
        from src.app.widgets.file_dialogs import pick_files
        from src.utils.file_utils import ALL_IMAGE_EXTS
        got = pick_files(self, "选择要修图的照片",
                         extensions=sorted(ALL_IMAGE_EXTS))
        self._add_paths(got)

    def _clear_paths(self):
        self._paths = []
        self._thumbs.clear()
        self._thumbs.setVisible(False)
        self._src_label.setText("尚未选择照片 —— 也可以直接把照片拖到这个页面")
        self._refresh_info()

    def _add_paths(self, paths):
        """三个入口（图库/文件框/拖拽）都汇总到这里：过滤、去重、刷新预览。"""
        from src.utils.file_utils import is_photo_file
        added = 0
        for p in paths or []:
            p = os.path.abspath(os.path.expanduser(str(p)))
            if not is_photo_file(p):        # 白名单含相机 RAW（.raf/.nef/...）
                continue
            if p in self._paths:
                continue
            self._paths.append(p)
            added += 1
        self._thumbs.setVisible(bool(self._paths))
        if added:
            self._src_label.setText(f"已选 {len(self._paths)} 张")
            self._reload_thumbs()
            self._refresh_info()
        return added

    def _reload_thumbs(self):
        from PySide6.QtGui import QIcon
        self._thumbs.clear()
        for p in self._paths:
            item = QListWidgetItem(os.path.basename(p))
            item.setData(Qt.UserRole, p)          # 完整路径藏在 item 里
            item.setToolTip(p)
            self._thumbs.addItem(item)
        self._start_thumb_worker()

    def _start_thumb_worker(self):
        """缩略图在后台线程生成——原图 10~16MB，主线程解码会卡住界面。"""
        if self._thumb_worker is not None and self._thumb_worker.isRunning():
            return
        if not self._paths:
            return
        self._thumb_worker = _ThumbWorker(self._paths, parent=self)
        self._thumb_worker.done.connect(self._on_thumb)
        self._thumb_worker.failed.connect(self._on_thumb_failed)
        self._thumb_worker.finished.connect(self._on_thumb_worker_finished)
        self._thumb_worker.start()

    def _on_thumb(self, path, data):
        from PySide6.QtGui import QIcon, QPixmap
        pix = QPixmap()
        pix.loadFromData(data)
        for i in range(self._thumbs.count()):
            item = self._thumbs.item(i)
            if item.data(Qt.UserRole) == path:
                item.setIcon(QIcon(pix))
                return

    def _on_thumb_failed(self, path):
        """坏文件（RAW 缺 rawpy / 文件损坏）必须给出提示，不能留一片空白。"""
        for i in range(self._thumbs.count()):
            item = self._thumbs.item(i)
            if item.data(Qt.UserRole) == path:
                item.setText(f"{item.text()} ⚠")
                item.setToolTip(f"{path}\n无法生成缩略图：文件损坏，"
                                f"或缺少 rawpy 无法解码 RAW")
                return

    def _on_thumb_worker_finished(self):
        self._thumb_worker = None

    def _on_thumb_activated(self, item):
        path = item.data(Qt.UserRole)
        if path:
            _PreviewDialog(path, self).exec()

    # ---- 拖拽 ----
    @staticmethod
    def _dropped_paths(mime) -> list:
        from src.utils.file_utils import is_photo_file
        out = []
        for url in mime.urls():
            p = url.toLocalFile()
            if is_photo_file(p):
                out.append(p)
        return out

    def dragEnterEvent(self, event):
        if self._dropped_paths(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        got = self._dropped_paths(event.mimeData())
        if got:
            self._add_paths(got)
            event.acceptProposedAction()

    def keyPressEvent(self, event):
        """列表里选中缩略图后按 Delete 移除。"""
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            rows = sorted((self._thumbs.row(i) for i in self._thumbs.selectedItems()),
                          reverse=True)
            if rows:
                drop = {self._thumbs.item(r).data(Qt.UserRole) for r in rows}
                self._paths = [p for p in self._paths if p not in drop]
                self._thumbs.setVisible(bool(self._paths))
                self._reload_thumbs()
                self._src_label.setText(f"已选 {len(self._paths)} 张")
                self._refresh_info()
                return
        super().keyPressEvent(event)

    def _take_from_gallery(self):
        if self._gallery is None:
            return
        paths = self._gallery._selected_paths()
        if not paths:
            QMessageBox.information(
                self, "AI 提示词修图",
                "先到「图库」页点选照片（可多选），再回来点这个按钮。")
            return
        self._add_paths(paths)
        self._src_label.setText(f"已选 {len(self._paths)} 张"
                                 f"（来自图库当前选中）")

    def set_source(self, paths):
        """直接设置待处理照片（供测试/外部调用）。"""
        self._paths = []
        self._add_paths(list(paths or []))
        self._src_label.setText(f"已选 {len(self._paths)} 张")

    # ---------------- 提示词库 ----------------
    def _reload_list(self, select=0):
        self._list.blockSignals(True)
        self._list.clear()
        for it in self._items:
            item = QListWidgetItem(it.get("name") or "未命名")
            if it.get("preset"):
                item.setToolTip("预置提示词（随软件提供；删除后不会再出现）")
            self._list.addItem(item)
        self._list.blockSignals(False)
        if self._items:
            self._list.setCurrentRow(min(select, len(self._items) - 1))

    def _on_row_changed(self, row):
        if 0 <= row < len(self._items):
            self._name.setText(self._items[row].get("name") or "")
            self._prompt.setPlainText(self._items[row].get("prompt") or "")

    def _on_new(self):
        name, ok = QInputDialog.getText(self, "新建提示词", "名称")
        if not ok or not name.strip():
            return
        self._items.append({"name": name.strip(), "prompt": ""})
        self._reload_list(len(self._items) - 1)

    def _on_delete(self):
        row = self._list.currentRow()
        if not (0 <= row < len(self._items)):
            return
        item = self._items[row]
        name = item.get("name") or ""
        if QMessageBox.question(self, "删除提示词",
                                f"从库里删除「{name}」？"
                                ) != QMessageBox.Yes:
            return
        if item.get("preset"):
            # 预置：记进隐藏名单（不进用户库），否则下次启动它又会回来
            try:
                hidden = self._settings.get_hidden_presets()
                if name not in hidden:
                    self._settings.set_hidden_presets(hidden + [name])
            except Exception as e:
                logger.warning("记录隐藏预置失败：%s", e)
        del self._items[row]
        self._reload_list(min(row, max(0, len(self._items) - 1)))
        self._persist()

    def _on_save(self):
        row = self._list.currentRow()
        text = self._prompt.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "保存失败", "提示词不能为空")
            return
        item = {"name": self._name.text().strip() or "未命名", "prompt": text}
        if 0 <= row < len(self._items):
            self._items[row] = item
        else:
            self._items.append(item)
        self._persist()
        self._reload_list(row if row >= 0 else len(self._items) - 1)
        self._status.setText("已保存到提示词库")

    def _persist(self):
        try:
            save_prompts(self._settings, self._items)
        except Exception as e:
            QMessageBox.warning(self, "保存失败", str(e))

    # ---------------- 处理 ----------------
    def _current_item(self) -> dict:
        row = self._list.currentRow()
        return self._items[row] if 0 <= row < len(self._items) else {}

    def _refresh_info(self):
        n = len(self._paths)
        model = self._settings.get_image_edit_model() or "（未配置模型名）"
        self._info.setText(
            f"待处理 {n} 张 ·共 {n} 次 API 调用（每次都计费）"
            f" · 模型：{model} · 照片会上传该服务商")

    def _on_run(self):
        if self._worker is not None and self._worker.isRunning():
            return
        prompt = self._prompt.toPlainText().strip()
        if not prompt:
            QMessageBox.warning(self, "无法开始", "先选一条提示词，或写一条")
            return
        if not self._paths:
            QMessageBox.warning(self, "无法开始", "还没取照片：点上方「取图库当前选中的照片」")
            return

        self._done = []
        self._failed = []               # 上一轮的失败别带到这一轮
        self._t0 = time.time()          # 进度条显示真实已用时长，不再写死「每张约 90~180 秒」
        self._progress.setVisible(True)       # 开始处理了才显示进度条
        self._progress.setRange(0, max(1, len(self._paths)))
        self._progress.setValue(0)

        strength = self._strength.value() / 100.0
        api_key = self._settings.get_api_key()
        model = self._settings.get_image_edit_model()
        base_url = self._settings.get_image_edit_endpoint()
        if not api_key or not model:
            QMessageBox.warning(
                self, "还没配置",
                "需要先在「设置」里填好：API Key + 修图模型名"
                "（端点留空=OpenAI 官方）")
            return
        if QMessageBox.question(
                self, "确认调用（要花钱）",
                f"将对 {len(self._paths)} 张照片各调用一次图像编辑 API（{model}），"
                f"每次都会计费。\n照片会上传到该服务商。\n\n"
                f"改动强度 {self._strength.value()}%"
                f"（仅万相生效：越小越接近原图；豆包会忽略）。\n\n"
                f"想先看一张对不对效果？先只选 1 张再点这里。"
        ) != QMessageBox.Yes:
            return

        self._run_btn.setEnabled(False)
        self._cancel_btn.setEnabled(True)
        self._status.setText("处理中…")
        w = _EditWorker(self._paths, prompt, api_key, model, base_url,
                        strength=strength, parent=self)
        w.done_one.connect(self._on_done)
        w.failed_one.connect(self._on_failed)
        w.progressed.connect(self._on_progress)
        w.finished_all.connect(self._on_finished)
        self._worker = w
        w.start()

    def _on_done(self, path, out):
        self._done.append((path, out))
        self._append_history(path, out)      # 落盘 + 立刻出现在列表里
        self._status.setText(f"已完成 {len(self._done)}/{len(self._paths)}："
                             f"{os.path.basename(out)}")

    def _on_failed(self, path, msg):
        logger.warning("提示词修图失败 %s：%s", path, msg)
        self._failed.append((path, msg))
        # 状态栏只有一行：整段（含中文提示和换行）塞进去会被截掉，只留首行。
        # 更关键的是**列表里要留痕**——10 张挂 3 张，只看状态栏根本不知道是哪 3 张。
        self._status.setText(
            f"失败 {len(self._failed)} 张 · {os.path.basename(path)}："
            f"{self._short_reason(msg)}")
        self._insert_failed_row(path, msg)

    @staticmethod
    def _short_reason(msg, limit=90):
        """错误只取首行并截短：完整原文放在列表项的 tooltip 里。"""
        first = (msg or "未知原因").strip().splitlines()[0]
        return first[:limit] + ("…" if len(first) > limit else "")

    @staticmethod
    def _group_failure_text(failed):
        """按原因合并失败清单。

        10 张一起撞 429 时，逐行打印会得到 10 行一模一样的英文，
        看不出重点。合并成「原因（N 张）文件名…」，一眼知道该干什么。
        """
        buckets, order = {}, []
        for p, m in failed:
            key = PromptEditPage._short_reason(m, 110)
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(os.path.basename(p))
        blocks = []
        for key in order:
            names = buckets[key]
            shown = "、".join(names[:8])
            if len(names) > 8:
                shown += f" 等 {len(names)} 张"
            blocks.append(f"{key}\n（{len(names)} 张）{shown}")
        return "\n\n".join(blocks)

    def _insert_failed_row(self, path, msg):
        """把「没出图」的那张插进结果列表（没有结果路径 → 双击不会弹对比窗）。"""
        from PySide6.QtGui import QBrush, QColor
        item = QListWidgetItem(f"⚠ 没出图：{os.path.basename(path)}")
        item.setData(Qt.UserRole, path)
        item.setData(Qt.UserRole + 1, "")
        item.setToolTip(f"失败原因：{msg}\n原图：{path}")
        item.setForeground(QBrush(QColor("#FF9F0A")))   # Apple 系统橙：深色底可读
        self._result_list.insertItem(0, item)
        self._result_list.scrollToTop()

    def _on_progress(self, i, total):
        # 分母是**总张数**（原来按「已报事件数」报，第一张完成进度条就满了）
        self._progress.setRange(0, max(1, total))
        self._progress.setValue(i)
        secs = int(time.time() - self._t0) if getattr(self, "_t0", 0) else 0
        self._progress.setFormat(f"{i}/{total} · 已用 {secs // 60} 分 {secs % 60} 秒")
        # 成功/失败都要能看出进展：原来只要出过一张成功，状态栏就再也不动了
        tail = f"已完成 {len(self._done)}"
        if self._failed:
            tail += f" · 失败 {len(self._failed)}"
        self._status.setText(f"处理中… {i}/{total}（{tail}）")

    # ---------------- 历史（关掉软件也要能看到）----------------
    def _append_history(self, src, out, prompt_name=None, prompt=None):
        rec = {"src": src, "out": out,
               "prompt_name": prompt_name if prompt_name is not None else self._current_prompt_name(),
               "prompt": prompt if prompt is not None else self._prompt.toPlainText().strip(),
               "model": self._settings.get_image_edit_model() or "",
               "ts": int(time.time())}
        items = self._settings.get_retouch_history()
        items.insert(0, rec)                # 新的在前
        try:
            self._settings.set_retouch_history(items)
        except Exception as e:
            logger.warning("保存修图历史失败：%s", e)
        self._history = items               # 内存副本同步，否则「清空历史」会误判为空
        self._insert_history_row(rec)       # 只插一行：别整表重绘 + 全量重解缩略图
        return rec

    def _insert_history_row(self, rec):
        """往结果列表顶部插一条（不动其它条目），并只为这一张生成缩略图。"""
        item = self._history_item(rec)
        self._result_list.insertItem(0, item)
        self._result_list.scrollToTop()
        self._ensure_result_thumbs([rec.get("out") or ""])

    def _current_prompt_name(self):
        row = self._list.currentRow()
        if 0 <= row < len(self._items):
            return self._items[row].get("name") or ""
        return (self._name.text().strip()
                or (self._prompt.toPlainText().strip()[:12] or "未命名"))

    def _load_history(self):
        """启动时把历史结果读回列表（文件已被手动删除的条目自动跳过）。"""
        items = self._settings.get_retouch_history()
        alive = [x for x in items if os.path.exists(x.get("out") or "")]
        if len(alive) != len(items):
            try:                      #顺手把失效记录清掉，避免每次启动都过滤
                self._settings.set_retouch_history(alive)
            except Exception:
                pass
        self._history = alive
        self._render_history()

    def _on_clear_history(self):
        if not self._history:
            return
        if QMessageBox.question(
                self, "清空历史",
                f"清掉列表里的 {len(self._history)} 条生成记录？\n"
                f"（**磁盘上的图片文件不会被删除**）"
        ) != QMessageBox.Yes:
            return
        self._history = []
        self._settings.clear_retouch_history()
        self._render_history()

    def _render_history(self):
        """把历史画成缩略图条目，标题写清「用的哪条提示词 + 何时生成」。"""
        self._result_list.blockSignals(True)
        self._result_list.clear()
        for rec in self._history:
            self._result_list.addItem(self._history_item(rec))
        self._result_list.blockSignals(False)
        self._ensure_result_thumbs(
            [rec.get("out") or "" for rec in self._history])

    def _history_item(self, rec):
        """一条历史记录 → 列表项（增量插入与整表重绘共用，别写两份）。"""
        item = QListWidgetItem(self._result_caption(rec))
        item.setData(Qt.UserRole, rec.get("src") or "")
        item.setData(Qt.UserRole + 1, rec.get("out") or "")
        item.setToolTip(
            f"提示词：{rec.get('prompt_name') or '未命名'}"
            f"\n模型：{rec.get('model') or '未知'}"
            f"\n时间：{time.strftime('%Y-%m-%d %H:%M', time.localtime(rec.get('ts') or 0))}"
            f"\n原图：{rec.get('src') or ''}"
            f"\n结果：{rec.get('out') or ''}\n\n指令全文：\n{rec.get('prompt') or ''}")
        return item

    @staticmethod
    def _result_caption(rec):
        ts = rec.get("ts") or 0
        when = time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else ""
        name = rec.get("prompt_name") or "未命名"
        return f"{name} · {when}" if when else name

    def _ensure_result_thumbs(self, outs):
        """给一批结果路径生成缩略图（每个新结果只传它自己那一张）。

        原来每完成一张就整表重扫：处理 10 张 = 把历史缩略图解 10 遍。
        线程登记在 `_res_thumb_workers` 里，退出时要逐个等干净。
        """
        outs = [o for o in (outs or []) if o]
        if not outs:
            return
        w = _ThumbWorker(outs, parent=self)
        w.done.connect(self._on_result_thumb)
        w.finished.connect(self._on_result_thumb_done)   # 绑定方法 → 排队到主线程
        w.finished.connect(w.deleteLater)
        self._res_thumb_workers.append(w)
        w.start()

    def _on_result_thumb_done(self):
        """线程结束（在主线程里执行）：把登记清掉。

        必须用**绑定方法**连接 `finished`：裸 lambda 会被 Qt 当成直接连接，
        在子线程里改 `self._res_thumb_workers`，和主线程的 stop_worker() 并发
        改同一个列表 → 踩内存（表现为下一次 processEvents 时段错误/挂死）。
        """
        w = self.sender()
        if w is not None:
            self._drop_thumb_worker(w)

    def _drop_thumb_worker(self, w):
        try:
            self._res_thumb_workers.remove(w)
        except ValueError:
            pass

    def _on_result_thumb(self, path, data):
        from PySide6.QtCore import Qt as _Qt
        from PySide6.QtGui import QIcon, QPixmap
        pix = QPixmap()
        pix.loadFromData(data)
        for i in range(self._result_list.count()):
            item = self._result_list.item(i)
            if item.data(_Qt.UserRole + 1) == path:
                item.setIcon(QIcon(pix))
                return

    def _on_result_activated(self, item):
        from PySide6.QtCore import Qt as _Qt
        before, after = item.data(_Qt.UserRole), item.data(_Qt.UserRole + 1)
        if before and after:
            _CompareDialog(before, after, self).exec()

    def _open_result_dir(self):
        if not self._done:
            return
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        folder = os.path.dirname(self._done[0][1])
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _on_finished(self, ok, failed):
        self._run_btn.setEnabled(True)
        self._cancel_btn.setEnabled(False)
        # 是不是被中途叫停的，决定了两件事：进度条能不能拉满、文案怎么说。
        stopped = bool(getattr(self._worker, "stopped", False))
        total = len(self._paths)
        if stopped:
            msg = f"已停止：完成 {ok} / 共 {total} 张"
            if failed:
                msg += f"，失败 {len(failed)} 张"
        else:
            msg = f"完成 {ok} 张"
            if failed:
                msg += f"，失败 {len(failed)} 张"
        self._status.setText(msg)
        # 取消后拉满进度条 = 假象（实际只做了 2/10）。只有真跑完才拉满。
        if not stopped and ok + len(failed) >= total:
            self._progress.setValue(self._progress.maximum())
        if failed:
            QMessageBox.warning(self, f"有 {len(failed)} 张没出图",
                                self._group_failure_text(failed))
        if self._done:
            # 结果已经进页面了，弹窗只做提示，不再要求用户自己去文件夹翻
            self._status.setText(f"{msg} —— 结果就在下方列表里，双击可对比原图；"
                                 f"新文件与原图同目录，名称以「AI显影_修图_」开头。")

    def _on_stop(self):
        if self._worker is not None:
            self._worker.stop()
        self._cancel_btn.setEnabled(False)
        # 已经在飞的那几张拦不住（只能等它自己回来），但界面**立刻**收尾，
        # 所以必须说清楚：不是卡住了，是剩下的我不要了。
        self._status.setText("已请求停止：在飞的几张不再等了，界面现在可用")

    # ---------------- 退出保护 ----------------
    def is_busy(self) -> bool:
        """主窗口退出前判断：主任务或结果缩略图线程是否还在跑。

        原来只看 `_worker`：结果缩略图线程（一张一个）在跑时关窗会被直接放行，
        线程被销毁 →「QThread: Destroyed while thread is still running」。
        """
        for w in [self._worker, self._thumb_worker] + list(self._res_thumb_workers):
            if w is None:
                continue
            try:
                if w.isRunning():
                    return True
            except RuntimeError:
                continue
        return False

    def stop_worker(self, wait_ms: int = 15000) -> bool:
        """主窗口退出/换页前调用：等线程收尾。返回是否已收干净。

        必须先 `stop()` 再 `wait()`——否则得把手里剩下的图全解完才结束。
        结果缩略图是「一张一个线程」，所以这里也要把登记过的全部等干净，
        否则退出时会撞上「QThread: Destroyed while thread still running」。
        """
        ok = True
        workers = [self._worker, self._thumb_worker] + list(self._res_thumb_workers)
        for w in workers:
            if w is None:
                continue
            if w.isRunning():
                w.stop()
                ok = w.wait(wait_ms) and ok
            self._disconnect_worker(w)
        self._res_thumb_workers = []
        return ok

    @staticmethod
    def _disconnect_worker(w):
        """线程停了 ≠ 收干净：事件队列里可能还压着它的 done/finished 信号。

        这些信号一旦在**界面销毁之后**才被投递，槽函数就会去碰已经删除的
        C++ 控件 → 直接 segfault（不是抛异常，try 也拦不住）。
        实测：修图页跑过一次生成结果、再进图库页处理事件循环，进程当场崩
        （不是偶发，稳定复现）。所以收尾必须把连接也断掉。
        """
        from src.app.workers.worker_cleanup import disconnect_signals
        disconnect_signals(w)