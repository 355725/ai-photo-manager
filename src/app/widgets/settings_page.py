"""设置页（微信/System Settings 风格）：左侧分类导航 + 右侧行式设置面板。

布局规范：
- 左栏 190px 分类列表，带分组节头（AI 服务 / 通用 / 其他），项 = 图标+文字；
- 右侧面板：当前分类标题 + 说明 + 分组卡片；卡片内为「行」式布局——
  左侧标题(粗体)+灰色说明，右侧控件右对齐，行间 1px 分隔线；
- 底部固定「保存设置」栏：改动需点保存才生效（Key/模型字段多，明确保存更稳）。

字段与保存逻辑与旧 SettingsDialog 一致；对话框保留供 test_worker_cleanup 使用。
"""
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from src.app.workers.ping_worker import PingWorker
from src.core.culling.thumb_cache import cache_stats, clear_cache
from src.config.models_config import list_presets
from src.config.settings import SettingsManager
from src.utils import autostart
from src.utils.app_info import app_name, app_version

_SEP_QSS = "background-color:#48484A;max-height:1px;border:none;"
_FIELD_W = 320


def _field_width(page_width: int) -> int:
    """右列控件宽度：宽窗 320，窄窗按可用宽收缩（最低 180）。

    可用宽 = 本页宽 - 分类栏 190 - 内容左右边距 56 - 卡片内边距 40
             - 行间距 16 - 左列最小宽 140。
    """
    return max(180, min(_FIELD_W, page_width - 190 - 56 - 40 - 16 - 140))


def _clear_bg(w: QWidget) -> QWidget:
    """容器透明背景。必须带选择器：无选择器的 background:transparent 会级联到
    所有后代，把卡片里输入框/下拉框/按钮的填充色一起抹掉（只剩一圈边框）；
    而不设的话容器又会露出全局 QWidget 的窗口底色，在卡片里成为一块异色。"""
    w.setObjectName("settingsClear")
    w.setStyleSheet("QWidget#settingsClear{background:transparent;}")
    return w


class SettingsPage(QWidget):
    saved = Signal()

    # (组名, [(key, 图标, 名称)])
    SECTIONS = [
        ("AI 服务", [("vision", "视觉模型"), ("text", "文案模型"), ("edit", "提示词修图")]),
        ("图库", [("gallery", "图库行为"), ("export", "导出参数")]),
        ("通用", [("general", "提醒与关机"), ("data", "缓存维护")]),
        ("其他", [("about", "关于")]),
    ]
    # key → (页名, 页说明)
    PAGE_META = {
        "vision": ("视觉模型", "AI 精评、分析、检索用的图片理解模型"),
        "text": ("文案模型", "社媒导出自动生成标题、正文与话题"),
        "edit": ("提示词修图", "图像编辑模型；API Key 沿用视觉 Key"),
        "gallery": ("图库行为", "启动与浏览的默认行为；保存后生效"),
        "export": ("导出参数", "「导出收藏」的默认选项；保存后生效"),
        "general": ("提醒与关机", "批量分析完成后的行为；保存后生效"),
        "data": ("缓存维护", "缩略图缓存占用与清理"),
        "about": ("关于", "版本信息与软件说明"),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._settings = SettingsManager()
        self._ping_worker = None
        self._field_widgets = []      # 需要随窗口宽度收缩的右列控件
        self._build_ui()

    # ---------------- UI ----------------
    def _build_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 左侧分类导航 ----
        side = QFrame()
        side.setObjectName("settingsSide")
        side.setFixedWidth(190)
        side.setStyleSheet(
            "#settingsSide{background-color:#161618;border-right:1px solid #38383A;}")
        sv = QVBoxLayout(side)
        sv.setContentsMargins(10, 14, 10, 14)
        sv.setSpacing(2)
        self._cats = QListWidget()
        self._cats.setObjectName("settingsCats")
        self._cats.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._cats.setFocusPolicy(Qt.NoFocus)
        self._cats.setStyleSheet("""
            QListWidget#settingsCats{background:transparent;border:none;outline:0;}
            QListWidget#settingsCats::item{
                padding:9px 12px;border-radius:8px;color:rgba(235,235,245,220);
                margin:1px 0;}
            QListWidget#settingsCats::item:hover{background:#2C2C2E;}
            QListWidget#settingsCats::item:selected{background:#3A3A3C;color:#FFFFFF;}
            QListWidget#settingsCats::item:focus{outline:0;}""")
        self._section_keys = []          # 与右侧 stack 页顺序一致
        f_head = QFont()
        f_head.setPixelSize(11)
        for group, items in self.SECTIONS:
            head = QListWidgetItem(f"  {group}")
            head.setFlags(Qt.NoItemFlags)               # 节头不可选中
            head.setForeground(Qt.gray)
            head.setSizeHint(QSize(0, 30))
            head.setFont(f_head)
            self._cats.addItem(head)
            for key, name in items:
                it = QListWidgetItem(f"  {name}")
                it.setData(Qt.UserRole, key)
                self._cats.addItem(it)
                self._section_keys.append(key)
        sv.addWidget(self._cats, 1)
        root.addWidget(side)

        # ---- 右侧内容 ----
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        scroll.setWidget(body)
        right_col.addWidget(scroll, 1)

        rv = QVBoxLayout(body)
        rv.setContentsMargins(28, 20, 28, 20)
        rv.setSpacing(14)
        self._stack = QStackedWidget()
        rv.addWidget(self._stack, 1)
        self._build_vision_page()
        self._build_text_page()
        self._build_edit_page()
        self._build_gallery_page()
        self._build_export_page()
        self._build_general_page()
        self._build_data_page()
        self._build_about_page()

        # 底部固定保存栏（所有分类页共享一份状态提示）
        save_bar = QFrame()
        save_bar.setStyleSheet("#settingsSave{border-top:1px solid #38383A;background:transparent;}")
        save_bar.setObjectName("settingsSave")
        sh = QHBoxLayout(save_bar)
        sh.setContentsMargins(28, 12, 37, 12)   # 右侧补 9px 滚动条，与上方卡片列严格对齐
        # 与上方 760 居中卡片列对齐（宽窗下保存按钮不再悬在卡片左侧）
        col_wrap = _clear_bg(QWidget())
        col_wrap.setMaximumWidth(760)
        col_wrap.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        ch = QHBoxLayout(col_wrap)
        ch.setContentsMargins(0, 0, 0, 0)
        ch.setSpacing(16)
        self._save_btn = QPushButton("保存设置")
        self._save_btn.setObjectName("primaryBtn")
        self._save_btn.clicked.connect(self._save)
        ch.addWidget(self._save_btn)
        self._save_status = QLabel("")
        self._save_status.setStyleSheet("color:rgba(235,235,245,160);background:transparent;")
        ch.addWidget(self._save_status, 1)
        sh.addStretch(1)
        sh.addWidget(col_wrap, 1000)
        sh.addStretch(1)
        right_col.addWidget(save_bar)

        wrap = QWidget()
        wrap.setLayout(right_col)
        root.addWidget(wrap, 1)

        # 节头占第 0 项：初始选中第 1 项
        self._cats.currentRowChanged.connect(self._on_cat_changed)
        self._cats.blockSignals(True)
        self._cats.setCurrentRow(1)
        self._cats.blockSignals(False)
        self._last_row = 1
        self._on_cat_changed(1)

    def resizeEvent(self, event):
        """窄窗口下收缩右列控件，避免输入框/下拉框被右边界裁掉。"""
        super().resizeEvent(event)
        fw = _field_width(self.width())
        for w in self._field_widgets:
            if w.width() != fw:
                w.setFixedWidth(fw)
        if getattr(self, "_check_wrap", None) is not None:
            self._check_wrap.setMinimumWidth(fw)

    def _field(self, w: QWidget) -> QWidget:
        w.setFixedWidth(_field_width(self.width()))
        self._field_widgets.append(w)
        return w

    # ---------------- 分类页公共件 ----------------
    def _section(self, key: str, build_rows):
        """一个分类页：标题 + 说明 + 行式卡片组。"""
        name, desc = self.PAGE_META[key]
        page = _clear_bg(QWidget())
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(14)

        head = QLabel(name)
        head.setStyleSheet("font-size:20px;font-weight:600;color:#FFFFFF;background:transparent;")
        sub = QLabel(desc)
        sub.setStyleSheet("font-size:12px;color:rgba(235,235,245,160);background:transparent;")
        outer.addWidget(head)
        outer.addWidget(sub)

        # 内容列限宽 760 居中
        col = QVBoxLayout()
        col.setSpacing(14)
        content = QWidget()
        content.setMaximumWidth(760)
        # Expanding：各分类卡片宽度统一撑满 760（之前随内容长度收缩，缓存维护页卡片明显偏窄）
        content.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        content.setLayout(col)
        crow = QHBoxLayout()
        crow.addStretch(1)
        # stretch 因子 1000：剩余宽度优先给内容列（撑满到 max 760），
        # 达到上限后多余空间才分给两侧 stretch → 内容列居中。
        # （之前 content stretch=0 被两侧 stretch 挤成 sizeHint 宽，各分类卡片宽度不一）
        crow.addWidget(content, 1000)
        crow.addStretch(1)
        outer.addLayout(crow)
        build_rows(col)
        outer.addStretch(1)
        self._stack.addWidget(page)

    def _group(self, col: QVBoxLayout, rows):
        """分组卡片：行列表，行间 1px 分隔线。rows=[(标题, 说明|QLabel, 控件)]。"""
        card = QFrame()
        card.setObjectName("settingsCard")
        card.setStyleSheet("""
            QWidget#settingsCard{background-color:#2C2C2E;border:1px solid #38383A;
            border-radius:14px;}""")
        v = QVBoxLayout(card)
        v.setContentsMargins(20, 4, 20, 4)
        v.setSpacing(0)
        for i, (title, desc, control) in enumerate(rows):
            if i:
                sep = QFrame()
                sep.setStyleSheet(_SEP_QSS)
                sep.setFixedHeight(1)
                v.addWidget(sep)
            v.addWidget(self._row(title, desc, control))
        col.addWidget(card)

    def _row(self, title: str, desc, control: QWidget) -> QWidget:
        """行：左侧标题+说明，右侧控件垂直居中。desc 可为 str 或 QLabel。"""
        row = _clear_bg(QWidget())
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 12, 0, 12)
        h.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(4)
        t = QLabel(title)
        t.setStyleSheet("font-size:14px;font-weight:600;color:#FFFFFF;background:transparent;")
        left.addWidget(t)
        if isinstance(desc, QLabel):
            left.addWidget(desc)
        elif desc:
            d = QLabel(desc)
            d.setWordWrap(True)
            d.setStyleSheet("font-size:12px;color:rgba(235,235,245,160);background:transparent;")
            left.addWidget(d)
        h.addLayout(left, 1)
        # 右侧控件统一右对齐：包一层透明容器 + 左侧 stretch。复选框等窄控件
        # 之前直接跟在左列后面（悬在行中间），与下拉框/输入框的右边缘对不齐。
        wrap = _clear_bg(QWidget())
        wh = QHBoxLayout(wrap)
        wh.setContentsMargins(0, 0, 0, 0)
        wh.setSpacing(0)
        wh.addStretch(1)
        wh.addWidget(control)
        h.addWidget(wrap, 0, Qt.AlignVCenter)
        return row

    def _storage_hint(self) -> str:
        storage = self._settings.get_api_key_storage()
        return {
            "keychain": "已存入 macOS 钥匙串（受系统权限保护）",
            "encrypted": "已存于本地加密文件（仅混淆级保护）",
            "none": "尚未配置",
        }.get(storage, "")

    # ---------------- 分类页：视觉模型 ----------------
    def _build_vision_page(self):
        def rows(col):
            self._key = QLineEdit()
            self._key.setEchoMode(QLineEdit.Password)
            self._key.setPlaceholderText("输入你的视觉模型 API Key")
            self._field(self._key)
            if self._settings.get_api_key():
                self._key.setText(self._settings.get_api_key())

            self._key_hint = QLabel(self._storage_hint())
            self._key_hint.setWordWrap(True)
            self._key_hint.setStyleSheet(
                "font-size:12px;color:rgba(235,235,245,130);background:transparent;")

            self._model = QComboBox()
            self._field(self._model)
            for p in list_presets("vision"):
                self._model.addItem(p["name"], p["id"])
            idx = self._model.findData(self._settings.get_model_id())
            if idx >= 0:
                self._model.setCurrentIndex(idx)

            self._override = QLineEdit()
            self._override.setPlaceholderText("留空使用 glm-4v-flash；不要填 glm-5.3")
            self._field(self._override)
            self._override.setText(self._settings.get_model_override())

            self._base_url = QLineEdit()
            self._base_url.setPlaceholderText("留空用预设端点；自定义兼容模型时填写")
            self._field(self._base_url)
            self._base_url.setText(self._settings.get_base_url())

            self._check_btn = QPushButton("测试连接")
            self._check_btn.clicked.connect(self._run_self_check)
            self._check_result = QLabel("")
            self._check_result.setWordWrap(True)
            self._check_result.setStyleSheet(
                "color:rgba(235,235,245,160);background:transparent;")
            check_wrap = _clear_bg(QWidget())
            self._check_wrap = check_wrap
            ch = QHBoxLayout(check_wrap)
            ch.setContentsMargins(0, 0, 0, 0)
            ch.setSpacing(10)
            ch.addWidget(self._check_btn)
            ch.addWidget(self._check_result, 1)
            check_wrap.setMinimumWidth(_field_width(self.width()))

            self._group(col, [
                ("API Key", self._key_hint, self._key),
                ("视觉模型", "", self._model),
                ("模型名(可覆盖)", "留空使用 glm-4v-flash；不要填 glm-5.3（不支持图片）", self._override),
                ("API 端点(可覆盖)", "留空用预设端点；自定义兼容模型时填写", self._base_url),
                ("连通性自检", "测试 Key、余额与模型可用性", check_wrap),
            ])
        self._section("vision", rows)

    # ---------------- 分类页：文案模型 ----------------
    def _build_text_page(self):
        def rows(col):
            self._text_model = QComboBox()
            self._field(self._text_model)
            for p in list_presets("text"):
                self._text_model.addItem(p["name"], p["id"])
            tidx = self._text_model.findData(self._settings.get_text_model_id())
            if tidx >= 0:
                self._text_model.setCurrentIndex(tidx)

            self._text_override = QLineEdit()
            self._text_override.setPlaceholderText("留空用预设（GLM=glm-4-flash / DeepSeek=deepseek-chat）")
            self._field(self._text_override)
            self._text_override.setText(self._settings.get_text_model_override())

            self._text_base_url = QLineEdit()
            self._text_base_url.setPlaceholderText("留空用预设端点（智谱 / DeepSeek）")
            self._field(self._text_base_url)
            self._text_base_url.setText(self._settings.get_text_base_url())

            self._text_key = QLineEdit()
            self._text_key.setEchoMode(QLineEdit.Password)
            self._text_key.setPlaceholderText("留空 = 沿用视觉 API Key")
            self._field(self._text_key)
            own = self._settings.get_text_api_key_own()
            if own:
                self._text_key.setText(own)

            self._group(col, [
                ("模型", "", self._text_model),
                ("模型名(可覆盖)", "留空用预设（GLM=glm-4-flash / DeepSeek=deepseek-chat）", self._text_override),
                ("API 端点(可覆盖)", "留空用预设端点（智谱 / DeepSeek）", self._text_base_url),
                ("API Key", "留空 = 沿用视觉 API Key；GLM 视觉+DeepSeek 文案时再填", self._text_key),
            ])
        self._section("text", rows)

    # ---------------- 分类页：提示词修图 ----------------
    def _build_edit_page(self):
        def rows(col):
            self._img_edit_model = QLineEdit()
            self._img_edit_model.setPlaceholderText("如 gpt-image-1（每次调用都会计费）")
            self._field(self._img_edit_model)
            self._img_edit_model.setText(self._settings.get_image_edit_model())
            self._img_edit_endpoint = QLineEdit()
            self._img_edit_endpoint.setPlaceholderText("留空 = OpenAI 官方端点（兼容服务商才填）")
            self._field(self._img_edit_endpoint)
            self._img_edit_endpoint.setText(self._settings.get_image_edit_endpoint())
            self._group(col, [
                ("模型名", "如 gpt-image-1（每次调用都会计费）", self._img_edit_model),
                ("API 端点", "留空 = OpenAI 官方端点（兼容服务商才填）", self._img_edit_endpoint),
            ])
        self._section("edit", rows)

    # ---------------- 分类页：通用 ----------------
    def _build_general_page(self):
        def rows(col):
            self._notify = QCheckBox()
            self._notify.setChecked(self._settings.get_notify_on_finish())
            self._notify.setStyleSheet("QCheckBox{color:#FFFFFF;background:transparent;}")
            self._shutdown = QCheckBox()
            self._shutdown.setChecked(self._settings.get_auto_shutdown())
            self._shutdown.setStyleSheet("QCheckBox{color:#FFFFFF;background:transparent;}")
            self._startup = QCheckBox()
            self._startup.setChecked(autostart.is_enabled())
            self._startup.setStyleSheet("QCheckBox{color:#FFFFFF;background:transparent;}")
            # 系统级开关即时生效（不走「保存」）：写 LaunchAgent + launchctl load
            self._startup.toggled.connect(self._toggle_startup)

            self._win_remember = QCheckBox()
            self._win_remember.setChecked(self._settings.get_window_remember())
            self._win_remember.setStyleSheet("QCheckBox{color:#FFFFFF;background:transparent;}")

            self._group(col, [
                ("完成时提醒", "批量分析完成后弹窗 + 提示音", self._notify),
                ("自动关机", "分析完成后自动关机", self._shutdown),
                ("开机自动启动", "写 launchd 用户项，登录后自动打开应用（即时生效）", self._startup),
                ("记住窗口大小", "下次启动恢复本次关闭时的窗口尺寸", self._win_remember),
            ])
        self._section("general", rows)

    def _toggle_startup(self, on: bool):
        try:
            autostart.set_enabled(on)
            self._save_status.setText(
                "✓ 开机启动已开启" if on else "✓ 开机启动已关闭")
        except Exception as exc:
            self._save_status.setText(f"设置失败：{exc}")
            self._startup.blockSignals(True)
            self._startup.setChecked(not on)
            self._startup.blockSignals(False)

    # ---------------- 分类页：图库行为 ----------------
    def _build_gallery_page(self):
        def rows(col):
            self._g_sort = QComboBox()
            self._field(self._g_sort)
            for label, key in (("名称", "name"), ("拍摄时间（新→旧）", "shot"),
                               ("文件时间（新→旧）", "time"), ("评分（高→低）", "score"),
                               ("收藏优先", "fav"), ("星级（高→低）", "stars")):
                self._g_sort.addItem(label, key)
            idx = self._g_sort.findData(self._settings.get_gallery_sort())
            self._g_sort.setCurrentIndex(max(0, idx))

            self._g_auto_open = QCheckBox()
            self._g_auto_open.setChecked(self._settings.get_gallery_auto_open())
            self._g_auto_open.setStyleSheet("QCheckBox{color:#FFFFFF;background:transparent;}")

            self._g_preload = QCheckBox()
            self._g_preload.setChecked(self._settings.get_viewer_preload())
            self._g_preload.setStyleSheet("QCheckBox{color:#FFFFFF;background:transparent;}")

            self._g_preview = QComboBox()
            self._field(self._g_preview)
            for v, label in ((1800, "流畅（长边 1800）"), (2600, "标准（长边 2600）"),
                             (3600, "高清（长边 3600）")):
                self._g_preview.addItem(label, v)
            self._g_preview.setCurrentIndex(max(0, self._g_preview.findData(
                self._settings.get_preview_long())))

            self._group(col, [
                ("默认排序", "打开图库时默认使用的排序方式", self._g_sort),
                ("自动打开上次文件夹", "启动后自动载入上一次浏览的文件夹（目录失效时跳过）", self._g_auto_open),
                ("大图预加载", "后台预解码相邻照片，翻页秒开（低配机可关）", self._g_preload),
                ("大图预览清晰度", "预览图解码尺寸；1:1 始终按原图显示", self._g_preview),
            ])
        self._section("gallery", rows)

    # ---------------- 分类页：导出参数 ----------------
    def _build_export_page(self):
        def rows(col):
            self._e_mode = QComboBox()
            self._field(self._e_mode)
            self._e_mode.addItem("手机尺寸（推荐）", "phone")
            self._e_mode.addItem("原图", "original")
            self._e_mode.setCurrentIndex(max(0, self._e_mode.findData(
                self._settings.get_export_mode())))

            self._e_edge = QComboBox()
            self._field(self._e_edge)
            for le in (2000, 3000, 4000):
                self._e_edge.addItem(f"长边 {le}px", le)
            self._e_edge.setCurrentIndex(max(0, self._e_edge.findData(
                self._settings.get_export_long_edge())))

            last = self._settings.get_export_dir() or "（未设置，默认桌面）"
            self._e_last = QLabel(last)
            self._e_last.setWordWrap(True)
            self._e_last.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self._e_last.setStyleSheet(
                "font-size:12px;color:rgba(235,235,245,160);background:transparent;")

            self._group(col, [
                ("默认导出模式", "导出收藏时的默认尺寸选项", self._e_mode),
                ("手机尺寸长边", "手机尺寸模式把照片长边缩到该值（约 3-6 MB/张）", self._e_edge),
                ("上次导出目录", "下次导出从这里开始选；每次成功导出后自动更新", self._e_last),
            ])
        self._section("export", rows)

    # ---------------- 分类页：缓存维护 ----------------
    def _build_data_page(self):
        def rows(col):
            n, sz = cache_stats()
            self._data_size = QLabel(
                f"{n} 个文件 · {sz / 1024 / 1024:.1f} MB" if n else "空")
            self._data_size.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self._data_size.setStyleSheet(
                "font-size:12px;color:rgba(235,235,245,160);background:transparent;")
            self._data_clear_btn = QPushButton("清理缓存")
            self._data_clear_btn.clicked.connect(self._clear_thumb_cache)
            self._group(col, [
                ("缩略图缓存", "清理后缩略图会自动重建，照片与标记不受影响", self._data_size),
                ("", "", self._data_clear_btn),
            ])
        self._section("data", rows)

    def _clear_thumb_cache(self):
        from src.core.culling.thumb_cache import clear_cache, cache_stats
        n = clear_cache()
        n2, sz2 = cache_stats()
        self._data_size.setText(
            f"{n2} 个文件 · {sz2 / 1024 / 1024:.1f} MB" if n2 else "空")
        self._save_status.setText(f"✓ 已清理 {n} 个缩略图缓存文件")

    # ---------------- 分类页：关于 ----------------
    def _build_about_page(self):
        def rows(col):
            ver = QLabel(f"{app_name()}  v{app_version()}")
            ver.setStyleSheet(
                "font-size:16px;font-weight:600;color:#FFFFFF;background:transparent;")
            desc = QLabel(
                "本地优先的照片管理工具：图库浏览、AI 精评、选片、检索与导出。\n"
                "照片只存本地；API Key 存于 macOS 钥匙串或本地加密文件，不会上传。\n"
                "支持 JPG / PNG / WEBP / TIFF 及主流 RAW 格式；旋转与标记持久化到照片本身或本地配置。")
            desc.setWordWrap(True)
            desc.setStyleSheet(
                "font-size:12px;color:rgba(235,235,245,160);background:transparent;")
            self._group(col, [
                ("软件", "", ver),
                ("说明", "", desc),
            ])
        self._section("about", rows)

    # ---------------- 导航 ----------------
    def _on_cat_changed(self, row: int):
        """左栏选中 → 右侧切页。row 0 是节头（不可选），跳回上一个有效页。"""
        item = self._cats.item(row)
        key = item.data(Qt.UserRole) if item is not None else None
        if key in self._section_keys:
            self._last_row = row
            self._stack.setCurrentIndex(self._section_keys.index(key))
        else:
            self._cats.blockSignals(True)
            self._cats.setCurrentRow(getattr(self, "_last_row", 1))
            self._cats.blockSignals(False)

    # ---------------- 自检 ----------------
    def _run_self_check(self):
        """读当前界面上的 Key/模型/端点，跑端到端自检（连通+余额+模型）。"""
        self._check_btn.setEnabled(False)
        self._check_result.setText("检测中…")
        model_id = self._model.itemData(self._model.currentIndex())
        worker = PingWorker(
            model_id, self._key.text().strip(),
            self._base_url.text().strip(), self._override.text().strip(), self)
        worker.done.connect(self._on_self_check_done)
        worker.finished.connect(lambda w=worker: w.deleteLater())
        worker.start()
        self._ping_worker = worker

    def _on_self_check_done(self, ok, ms, detail):
        self._check_btn.setEnabled(True)
        color = "#30D158" if ok and "但" not in detail else (
            "#FF9F0A" if ok else "#FF453A")   # Apple 语义色：成功/警告/失败
        self._check_result.setStyleSheet(f"color:{color};")
        self._check_result.setText(detail)

    # ---------------- 保存 ----------------
    def _save(self):
        self._settings.set_api_key(self._key.text().strip())
        self._settings.set_model_id(self._model.itemData(self._model.currentIndex()))
        self._settings.set_model_override(self._override.text())
        self._settings.set_base_url(self._base_url.text())
        self._settings.set_text_model_id(self._text_model.itemData(self._text_model.currentIndex()))
        self._settings.set_text_model_override(self._text_override.text())
        self._settings.set_text_base_url(self._text_base_url.text())
        self._settings.set_text_api_key(self._text_key.text())
        self._settings.set_image_edit_model(self._img_edit_model.text())
        self._settings.set_image_edit_endpoint(self._img_edit_endpoint.text())
        self._settings.set_notify_on_finish(self._notify.isChecked())
        self._settings.set_auto_shutdown(self._shutdown.isChecked())
        self._settings.set_gallery_sort(self._g_sort.currentData())
        self._settings.set_gallery_auto_open(self._g_auto_open.isChecked())
        self._settings.set_viewer_preload(self._g_preload.isChecked())
        self._settings.set_export_mode(self._e_mode.currentData())
        self._settings.set_export_long_edge(self._e_edge.currentData())
        self._settings.set_preview_long(self._g_preview.currentData())
        self._settings.set_window_remember(self._win_remember.isChecked())

        self._key_hint.setText(self._storage_hint())
        where = {"keychain": "已存入 macOS 钥匙串", "encrypted": "已存于本地加密文件",
                 "none": "未设置"}[self._settings.get_api_key_storage()]
        self._save_status.setText(f"✓ 已保存 · API Key {where}")
        self.saved.emit()

    def closeEvent(self, event):
        """自检线程还在跑时先等它结束，防止残留 queued 信号打已删窗口。"""
        from src.app.workers.worker_cleanup import disconnect_signals
        w = getattr(self, "_ping_worker", None)
        if w is not None:
            try:
                if w.isRunning():
                    w.wait(3000)
            except RuntimeError:
                pass
            disconnect_signals(w)
        super().closeEvent(event)

    def is_busy(self) -> bool:
        """关窗前判断：连通性自检线程是否还在跑。

        本页是主窗口里的一个页面（不是顶层窗口），关主窗口时**不会**收到 closeEvent，
        所以必须由主窗口统一问一句；否则自检在飞时关窗会销毁运行中的 QThread。
        """
        w = getattr(self, "_ping_worker", None)
        try:
            return w is not None and w.isRunning()
        except RuntimeError:
            return False

    def wait_workers(self, timeout_ms: int = 10000) -> bool:
        """关闭应用前等待自检线程收尾，并断开信号（防迟到信号碰已删控件）。"""
        from src.app.workers.worker_cleanup import disconnect_signals
        w = getattr(self, "_ping_worker", None)
        ok = True
        if w is not None:
            try:
                if w.isRunning():
                    ok = w.wait(timeout_ms)
            except RuntimeError:
                pass
            disconnect_signals(w)
        self._ping_worker = None
        return ok and not self.is_busy()