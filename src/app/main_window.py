"""主窗口：默认进入本地选片工作台，AI 评分保持可选。"""
import sys

from PySide6.QtCore import QEvent, Qt, QTimer, QSize
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.app.widgets.analysis_page import AnalysisPage
from src.app.widgets.culling_page import CullingPage
from src.app.widgets.gallery_page import GalleryPage
from src.app.widgets.home_page import HomePage
from src.app.widgets.report_page import ReportPage
from src.app.widgets.search_page import SearchPage
from src.app.widgets.prompt_edit_page import PromptEditPage
from src.config.settings import SettingsManager
from src.utils.logger import get_logger

logger = get_logger()


def _nav_pix(name: str, selected: bool) -> "QPixmap":
    """侧栏导航图标：theme 缓存里的自绘 PNG（40px @dpr2 → 显示 20px）。

    未选中 = accent 蓝（HIG sidebars.md：macOS 侧栏图标默认 accent 色）；
    选中 = 白色。
    """
    from PySide6.QtCore import Qt as _Qt
    from PySide6.QtGui import QPixmap
    suffix = "white" if selected else "blue"
    path = _nav_icon_dir() / f"nav_{name}_{suffix}.png"
    pm = QPixmap(str(path))
    # 直接缩放到 20px：offscreen 下 setDevicePixelRatio 显示异常（实测只画出几像素宽）
    return pm.scaled(20, 20, _Qt.KeepAspectRatio, _Qt.SmoothTransformation)


def _nav_icon_dir():
    from src.app.styles.theme import _cache_dir
    return _cache_dir()


class _NavItem(QWidget):
    """侧栏单个导航项：自绘图标 + 文字格（收起模式只留图标）。

    为什么要自定义 widget（而不是 QListWidget.addItems 拼「图标+空格+文字」）：
      1) 图标各占一个等宽（20px）单元格并居中 -> 文字列起点处处一致，整列严格对齐；
         不再因字形宽度不同、空格数不一致而逐行错位。
      2) 文字是独立 QLabel、统一继承 14px 字号 -> 不会因图标字形走不同字体回落
         而让相邻文字看起来大小不一。
      3) 选中态（橙条 + 背景 + 白字）在 widget 内自绘，避免 QListWidget::item
         内混排文本导致的抖动/基线漂移。
    """

    def __init__(self, icon_key: str, text: str, nav=None, item=None, on_click=None,
                 page_key=None):
        super().__init__()
        self._nav = nav
        self._item = item
        self._on_click = on_click
        self._sel = False
        self._icon_key = icon_key        # 图标文件名（sparkle/gear/wand…）
        self._page_key = page_key or icon_key   # 页面 key（home/analysis/prompt…）
        self.setObjectName("navItem")
        # 关键：QWidget 默认不画样式表背景（Qt::WA_StyledBackground 缺省 false），
        # 只被子 QLabel 画到 -> 出现「图标一小块、整行不亮」的破碎观感。
        # 打开后父级整行铺底，子控件用 objectName 选择器隔离不受牵连。
        self.setAttribute(Qt.WA_StyledBackground, True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(10)
        self._bar = QLabel()
        self._bar.setObjectName("navBar")
        self._bar.setFixedWidth(3)
        self._icon = QLabel()
        self._icon.setObjectName("navIcon")
        self._icon.setFixedWidth(20)
        self._icon.setAlignment(Qt.AlignCenter)
        self._text = QLabel(text)
        self._text.setObjectName("navText")
        self._text.setStyleSheet("font-size:14px;background:transparent;")
        # 文字占满剩余宽度代替尾部 stretch：stretch 在收起态（文字隐藏）仍会
        # 抢走右侧空间，把图标顶到左边不居中。
        self._text.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay.addWidget(self._bar)
        lay.addWidget(self._icon)
        lay.addWidget(self._text)
        # 固定行高：底部「设置/收起侧栏」直接放在侧栏布局里（不在列表内），
        # 不设高度会被 QLabel 的 sizeHint 压成 20px，和列表项 38px 不一致。
        self.setFixedHeight(38)
        self.set_selected(False)

    def set_collapsed(self, collapsed: bool):
        """收起模式：只留图标居中；展开时恢复原槽宽/对齐（双向都要设全，
        否则收起过再展开图标槽停在 24px，各行文字起点错位）。"""
        self._text.setVisible(not collapsed)
        self._bar.setVisible(False)
        lay = self.layout()
        if collapsed:
            lay.setContentsMargins(0, 0, 0, 0)
            self._icon.setFixedWidth(24)
            lay.setAlignment(self._icon, Qt.AlignCenter)
            lay.setAlignment(Qt.AlignCenter)       # 整行布局居中（唯一可见项=图标）
        else:
            lay.setContentsMargins(12, 0, 12, 0)
            self._icon.setFixedWidth(20)
            lay.setAlignment(self._icon, Qt.Alignment())
            lay.setAlignment(Qt.Alignment())

    def mousePressEvent(self, ev):
        if self._on_click is not None:
            self._on_click()
            return
        # 自定义 widget 吃掉鼠标事件时，主动同步 QListWidget 的选中行
        if self._nav is not None and self._item is not None:
            self._nav.setCurrentRow(self._nav.row(self._item))
        super().mousePressEvent(ev)

    def set_text(self, text: str) -> None:
        self._text.setText(text)

    def enterEvent(self, ev):
        if not self._sel:
            self.setStyleSheet("QWidget#navItem{background:#2C2C2E;border-radius:8px;}")
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        if not self._sel:
            self.setStyleSheet("QWidget#navItem{background:transparent;}")
        super().leaveEvent(ev)

    def set_selected(self, sel: bool) -> None:
        self._sel = sel
        self._icon.setPixmap(_nav_pix(self._icon_key, sel))
        if sel:
            # 整行高亮已表达选中态，左侧竖条去掉（用户反馈：突兀）
            self._bar.setStyleSheet("background:transparent;")
            self.setStyleSheet("QWidget#navItem{background:#3A3A3C;border-radius:8px;}")
            self._text.setStyleSheet("font-size:14px;color:#FFFFFF;background:transparent;")
            self._icon.setStyleSheet("background:transparent;")
        else:
            self._bar.setStyleSheet("background:transparent;")
            self.setStyleSheet("QWidget#navItem{background:transparent;}")
            self._text.setStyleSheet("font-size:14px;color:rgba(235,235,245,220);background:transparent;")
            self._icon.setStyleSheet("background:transparent;")


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self._last_summary = None
        self.setWindowTitle("AI显影")
        # macOS：标题栏一体化（红绿灯浮在侧栏上、内容通到窗口顶）。
        # 两层配合：
        #   1) Qt 的 NoTitleBarBackgroundHint —— macOS 26/27 新窗口外观下
        #      负责「隐藏标题栏背景」（单独用不延伸内容区，但背景要靠它收掉）；
        #   2) AppKit 样式掩码 —— 负责「内容铺满窗口」（见下方 objc 调用）。
        self._titlebar_inset = 0
        self._mac_titlebar_done = False
        if sys.platform == "darwin":
            if hasattr(Qt.WindowType, "NoTitleBarBackgroundHint"):
                self.setWindowFlag(Qt.WindowType.NoTitleBarBackgroundHint, True)
            self._apply_macos_fullsize_content()
            # 关键：fullSizeContentView 生效后，Qt 默认按 macOS safe-area
            # （红绿灯所在区域）把顶层内容整体下移 28px —— 表现为窗口顶部
            # 一条异色空带，且鼠标落在空带上导致窗口拖不动。关掉这个避让，
            # 内容才真正从 y=0 铺满，红绿灯浮在侧栏上。
            if hasattr(Qt.WidgetAttribute, "WA_ContentsMarginsRespectsSafeArea"):
                self.setAttribute(
                    Qt.WidgetAttribute.WA_ContentsMarginsRespectsSafeArea, False)
        # 不设低于布局 hint 的假最小值（曾因选片页预览 setMinimumSize(640,420)
        # 把窗口最小高度顶到 845 → 缩不矮、底部被 Dock 挡住）；
        # 默认尺寸不超过可用屏幕（扣除 Dock 与菜单栏）。
        geo = (self.screen() or self.windowHandle().screen()).availableGeometry()
        remembered = SettingsManager().get_window_size() if             SettingsManager().get_window_remember() else None
        if remembered and remembered[0] <= geo.width() and remembered[1] <= geo.height():
            self.resize(*remembered)      # 「记住窗口大小」开启时恢复上次尺寸
        else:
            self.resize(min(1100, geo.width() - 40), min(720, geo.height() - 40))
        self._build_ui()
        self._build_menubar()   # macOS 原生菜单栏（屏幕顶部，App Store 级结构）
        if SettingsManager().get_sidebar_collapsed():
            self._toggle_collapse()
        # 最小尺寸：宽度对齐布局真实 hint（页面显式 min 已覆盖内部推导）；
        # 高度做屏幕兜底——布局推导值（历史上有过 1021）可能超过小屏可用高，
        # 直接锁死会导致窗口缩不矮、底部被 Dock 挡住。上限 760：任何主流
        # 屏（含 1080p 扣 Dock/菜单栏）都装得下，同时不低于常用内容高度。
        msh = self.minimumSizeHint()
        self.setMinimumSize(msh.width(), min(msh.height(), 760))

    def _build_ui(self):
        # 顶层用 QWidget 而不是 QMainWindow：后者会给自己保留 28px 的标题栏
        # 空间（central 偏移 (0,28)），在全尺寸内容模式下表现为窗口顶部一条
        # 异色空带，且吃掉鼠标导致窗口拖不动。QWidget 没有这个概念，内容从
        # y=0 起铺，红绿灯自然落在侧栏上。
        central = QFrame()
        self._central = central
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(210)
        self._sidebar = sidebar
        sb = QVBoxLayout(sidebar)
        # 顶部让开红绿灯（全尺寸内容模式下红绿灯浮在窗口左上角）
        sb.setContentsMargins(16, self._titlebar_inset + 28, 16, 16)
        sb.setSpacing(2)
        self._app_title = QLabel('<span style="color:#0A84FF;">●</span>&nbsp; AI显影',
                                 objectName="appTitle")
        from src.utils.app_info import app_version
        self._app_sub = QLabel(f"PHOTO MANAGER · v{app_version()}",
                               objectName="appSub")
        sb.addWidget(self._app_title)
        sb.addWidget(self._app_sub)
        sb.addSpacing(16)
        # 导航项用「固定宽图标格 + 文字格」的自定义 widget：
        # 1) 图标各居中等宽单元格 -> 整列文字严格对齐（不再因字形宽度/空格数错位）；
        # 2) 文字独立 QLabel、统一继承 14px 字号 -> 不会因图标字形走不同字体回落而大小不一；
        # 3) 选中态在 widget 内自绘（橙条 + 背景 + 白字），避免 ::item 内混排导致的抖动。
        self._nav = QListWidget()
        self._nav.setObjectName("sidebarNav")
        self._nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._nav.setSpacing(4)   # 项间竖向留白，选中背景呈圆角胶囊
        self._nav_items = []
        self._nav_rows = []          # row → 页面 key（节头为 None）
        from PySide6.QtGui import QFont as _QFont
        _f_head = _QFont()
        _f_head.setPixelSize(11)
        # (图标 key, 页面 key, 标题)：图标 key 与 _PAGE_KEYS 的页面 key 不同名
        # （sparkle→home / gear→analysis / wand→prompt），切页必须用页面 key。
        nav_defs = [("__header__", None, "浏览"),
                    ("gallery", "gallery", "图库"), ("search", "search", "检索"),
                    ("culling", "culling", "选片"),
                    ("__header__", None, "工具"),
                    ("sparkle", "home", "AI 精评"), ("gear", "analysis", "分析"),
                    ("report", "report", "报告"), ("wand", "prompt", "提示词修图")]
        for _ic, _pk, _tx in nav_defs:
            _item = QListWidgetItem()
            if _ic == "__header__":
                _item.setText(f"  {_tx}")
                _item.setFlags(Qt.NoItemFlags)      # 节头不可选中
                _item.setForeground(Qt.gray)
                _item.setFont(_f_head)
                _item.setSizeHint(QSize(0, 34))
                self._nav.addItem(_item)
                self._nav_rows.append(None)
                continue
            _item.setSizeHint(QSize(0, 38))
            _w = _NavItem(_ic, _tx, self._nav, _item, page_key=_pk)
            self._nav.addItem(_item)
            self._nav.setItemWidget(_item, _w)
            self._nav_items.append(_w)
            self._nav_rows.append(_pk)
        self._nav.setCurrentRow(1)   # row 0 是「浏览」节头，图库在 row 1
        sb.addWidget(self._nav, 1)   # 拉伸占满
        sb.addSpacing(8)
        # 底部固定组（微信侧栏样式：设置 + 收起侧栏贴底）
        # 宽度与导航列表胶囊一致（展开 153 / 收起 39），居中放置，不贴侧栏左右边
        self._settings_item = _NavItem("sliders", "设置", on_click=self._goto_settings)
        self._settings_item.setFixedWidth(153)
        sb.addWidget(self._settings_item, 0, Qt.AlignHCenter)
        self._collapse_item = _NavItem("panel", "收起侧栏", on_click=self._toggle_collapse)
        self._collapse_item.setFixedWidth(153)
        sb.addWidget(self._collapse_item, 0, Qt.AlignHCenter)
        sb.addSpacing(6)
        root.addWidget(sidebar)

        # 右侧内容顶部垫开标题栏高度：系统拖拽由 eventFilter 自己接管
        # （全尺寸内容模式下 Qt 内容盖住了系统热区），页面控件从其下开始
        self._stack = QStackedWidget()
        content = QWidget()
        self._content_wrap = content
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, self._titlebar_inset, 0, 0)
        cv.setSpacing(0)
        cv.addWidget(self._stack)
        # 顶部 28px 自己实现窗口拖拽 / 双击缩放
        sidebar.installEventFilter(self)
        content.installEventFilter(self)
        self._gallery = GalleryPage()
        self._search = SearchPage()
        self._culling = CullingPage()
        self._home = HomePage()
        self._analysis = AnalysisPage()
        self._report = ReportPage()
        self._prompt_edit = PromptEditPage(SettingsManager())
        self._prompt_edit.set_gallery(self._gallery)
        from src.app.widgets.settings_page import SettingsPage
        self._settings_page = SettingsPage()
        for _pg in (self._gallery, self._search, self._culling, self._home,
                    self._analysis, self._report, self._prompt_edit, self._settings_page):
            # 关键：显式最小尺寸**覆盖**页面内部布局推导的 minimumSizeHint。
            # 宽 700：图库工具行等会把最小宽顶到 1700+（v1.30 教训）；
            # 高 560：选片页预览面板在窄宽下按钮流式换行会把最小高顶到 1021
            # → 1080p 屏扣掉 Dock/菜单栏装不下，窗口缩不矮、底部被 Dock 挡住
            # （v1.33.2 用户报障）。显式值小于内容需要时，缩矮后页面内部
            # 局部裁剪（splitter 可再拖），但窗口本身永远可缩。
            _pg.setMinimumSize(700, 560)
        self._stack.addWidget(self._gallery)
        self._stack.addWidget(self._search)
        self._stack.addWidget(self._culling)
        self._stack.addWidget(self._home)
        self._stack.addWidget(self._analysis)
        self._stack.addWidget(self._report)
        self._stack.addWidget(self._prompt_edit)
        self._stack.addWidget(self._settings_page)
        # 首页「设置」按钮 → 侧栏最后一项（设置页）；保存后刷新首页模型状态
        self._home.goto_settings.connect(self._goto_settings)
        self._settings_page.saved.connect(self._home._refresh_ping)
        # 页面栈建好后再连导航选中信号（构造期 _stack 还不存在，先连会触发切换崩溃）；
        # 同步一次初始选中态（视觉 + 切到默认页）。
        self._nav.currentRowChanged.connect(self._on_nav_changed)
        self._on_nav_changed(self._nav.currentRow())
        root.addWidget(content, 1)
        # central 铺满整个窗口（QWidget 顶层无标题栏预留）
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(central)

    def _goto_page(self, k: int):
        """菜单/快捷键切页：k 是 _NAV_TITLES 索引（0-7），设置走底部项。"""
        if k >= len(self._PAGE_KEYS):
            return
        if self._PAGE_KEYS[k] == "settings":
            self._goto_settings()
            return
        key = self._PAGE_KEYS[k]
        if key in self._nav_rows:
            self._nav.setCurrentRow(self._nav_rows.index(key))

    def _goto_settings(self):
        """设置是底部固定项（不在 nav 列表里）：清 nav 选中，高亮设置项。"""
        self._nav.blockSignals(True)
        self._nav.clearSelection()
        self._nav.setCurrentRow(-1)
        self._nav.blockSignals(False)
        for w in self._nav_items:
            w.set_selected(False)
        self._settings_item.set_selected(True)
        self._current_nav_key = "settings"
        self._switch_page(self._PAGE_KEYS.index("settings"))

    # ---------------- macOS 原生菜单栏 ----------------
    _NAV_TITLES = ["图库", "检索", "选片", "AI 精评", "分析", "报告", "提示词修图", "设置"]

    def _build_menubar(self):
        """App Store 级原生菜单栏：App/文件/编辑/视图/照片/窗口/帮助。

        快捷键遵循 macOS 惯例（⌘,、⌘Q、⌘O、⌘C…）；「照片」类动作
        转发到当前上下文：大图查看器优先，其次图库选中项。
        """
        from PySide6.QtGui import QAction, QKeySequence
        from PySide6.QtWidgets import QApplication, QMenuBar
        # 主窗口是 QWidget（非 QMainWindow）：手动建 QMenuBar，
        # macOS 上 setNativeMenuBar(True) 会把它移到屏幕顶部原生菜单栏。
        mb = QMenuBar(self)
        mb.setNativeMenuBar(True)
        self._menubar = mb   # 测试与验证用
        self._menus = []     # 保住每个 QMenu 的 Python 引用，防止 wrapper 被 GC

        def mk(title, seq, slot, role=None):
            a = QAction(title, self)
            if seq:
                a.setShortcut(QKeySequence(seq))
            if role is not None:
                a.setMenuRole(role)
            if slot is not None:
                a.triggered.connect(slot)
            return a

        # App 菜单（Qt 按 role 自动归位：关于/设置/退出进加粗的 App 菜单）
        m_app = mb.addMenu("AI显影")
        self._menus.append(m_app)
        m_app.addAction(mk("关于 AI显影", None, self._menu_about, QAction.AboutRole))
        m_app.addAction(mk("设置…", "Ctrl+,", self._goto_settings, QAction.PreferencesRole))
        m_app.addSeparator()
        m_app.addAction(mk("退出 AI显影", "Ctrl+Q", QApplication.quit, QAction.QuitRole))

        # 文件
        m_file = mb.addMenu("文件")
        self._menus.append(m_file)
        m_file.addAction(mk("打开文件夹…", "Ctrl+O", self._menu_open_folder))
        m_file.addAction(mk("导出收藏…", "Shift+Ctrl+E", self._menu_export))
        m_file.addSeparator()
        m_file.addAction(mk("关闭窗口", "Ctrl+W", self._menu_close))

        # 编辑（转发给焦点文本控件；⌘C 在大图模式复制图片）
        m_edit = mb.addMenu("编辑")
        self._menus.append(m_edit)
        m_edit.addAction(mk("剪切", "Ctrl+X", lambda: self._forward_text("cut")))
        m_edit.addAction(mk("拷贝", "Ctrl+C", self._menu_copy))
        m_edit.addAction(mk("粘贴", "Ctrl+V", lambda: self._forward_text("paste")))
        m_edit.addAction(mk("全选", "Ctrl+A", lambda: self._forward_text("selectAll")))

        # 视图（⌘1-8 切换主页面）
        m_view = mb.addMenu("视图")
        self._menus.append(m_view)
        for i, tx in enumerate(self._NAV_TITLES):
            m_view.addAction(mk(tx, f"Ctrl+{i + 1}",
                                lambda _=False, k=i: self._goto_page(k)))
        m_view.addSeparator()
        self._act_sidebar = mk("隐藏侧栏", "Ctrl+\\", self._toggle_sidebar)
        m_view.addAction(self._act_sidebar)
        m_view.addSeparator()
        m_view.addAction(mk("重新扫描图库", "Ctrl+R", self._menu_rescan))

        # 照片
        m_photo = mb.addMenu("照片")
        self._menus.append(m_photo)
        m_photo.addAction(mk("收藏 / 取消收藏", "Ctrl+F", self._menu_favorite))
        m_photo.addSeparator()
        m_photo.addAction(mk("顺时针旋转 90°", "Ctrl+G", lambda: self._menu_rotate(True)))
        m_photo.addAction(mk("逆时针旋转 90°", "Ctrl+L", lambda: self._menu_rotate(False)))

        # 窗口
        m_win = mb.addMenu("窗口")
        self._menus.append(m_win)
        m_win.addAction(mk("最小化", "Ctrl+M", self.showMinimized))

        # 帮助
        m_help = mb.addMenu("帮助")
        self._menus.append(m_help)
        m_help.addAction(mk("AI显影帮助", None, self._menu_help))

    def _toggle_collapse(self):
        """收起/展开侧栏：收起后仅显示图标（宽 64），状态持久化。

        注意：导航 item 的 sizeHint 宽是 0（跟随视口），但 QListWidget 在
        布局失效时会按 hint 重算 itemWidget 几何（实测收起后被算成 7px 宽、
        图标裁成竖条）——所以两种模式都要给 item 显式宽度。
        """
        from src.config.settings import SettingsManager
        from PySide6.QtCore import QSize
        collapsed = not getattr(self, "_sidebar_collapsed", False)
        self._sidebar_collapsed = collapsed
        self._sidebar.setFixedWidth(64 if collapsed else 210)
        self._app_title.setVisible(not collapsed)
        self._app_sub.setVisible(not collapsed)
        self._collapse_item.set_text("" if collapsed else "收起侧栏")
        self._settings_item.set_collapsed(collapsed)
        self._collapse_item.set_collapsed(collapsed)
        # 收起态：侧栏 64 - 右边框 1 - 左右边距 8*2 = 47 内容宽；列表自身 QSS
        # padding(0 8px) 在收起态清零，视口即 47，item 宽 39 居中（左右各留 8px）。
        # 之前内边距 4 + padding 8 + item 宽 40 > 视口 39，右侧超出被裁 → 一边圆角一边直角。
        sb = self._sidebar.layout()
        m = sb.contentsMargins()
        sb.setContentsMargins(8 if collapsed else 16, m.top(),
                              8 if collapsed else 16, m.bottom())
        self._nav.setStyleSheet("#sidebarNav{padding:0;}" if collapsed else "")
        item_w = 39 if collapsed else 162      # 视口可用宽（超宽右侧圆角会被裁）
        bottom_w = 39 if collapsed else 153    # 底部项与列表胶囊同宽
        self._settings_item.setFixedWidth(bottom_w)
        self._collapse_item.setFixedWidth(bottom_w)
        for w in self._nav_items:
            w.set_collapsed(collapsed)
        for i in range(self._nav.count()):
            it = self._nav.item(i)
            is_head = self._nav_rows[i] is None
            if is_head:
                it.setHidden(collapsed)      # 收起态隐藏节头（否则截成「...」）
            it.setSizeHint(QSize(0 if is_head else item_w, 34 if is_head else 38))
        SettingsManager().set_sidebar_collapsed(collapsed)

    def _toggle_sidebar(self):
        """快捷键隐藏/显示侧栏（HIG sidebars.md：给内容腾空间的入口）。"""
        vis = not self._sidebar.isVisible()
        self._sidebar.setVisible(vis)
        self._act_sidebar.setText("显示侧栏" if vis else "隐藏侧栏")

    def _active_viewer(self):
        """当前运行中的大图查看器（应用级模态），没有则 None。"""
        from PySide6.QtWidgets import QApplication
        from src.app.widgets.gallery_page import _GalleryViewer
        w = QApplication.activeModalWidget()
        return w if isinstance(w, _GalleryViewer) else None

    def _forward_text(self, op):
        """编辑菜单转发：只作用于焦点文本控件，不拦截系统内置行为。"""
        from PySide6.QtWidgets import (QLineEdit, QApplication, QPlainTextEdit,
                                       QTextEdit)
        w = QApplication.focusWidget()
        if isinstance(w, (QLineEdit, QTextEdit, QPlainTextEdit)):
            try:
                getattr(w, op)()
            except Exception:
                pass

    def _menu_copy(self):
        v = self._active_viewer()
        if v is not None:
            v._copy_current()
            return
        self._forward_text("copy")

    def _menu_favorite(self):
        v = self._active_viewer()
        if v is not None:
            v._toggle_favorite()
            return
        path = self._gallery._active_path()
        if path:
            from src.app.widgets.gallery_page import _is_fav
            self._gallery._set_favorite(path, not _is_fav(path))

    def _menu_rotate(self, clockwise):
        v = self._active_viewer()
        if v is not None:
            v._request_rotate(clockwise)
            return
        path = self._gallery._active_path()
        if path:
            self._gallery._rotate_photo(path, clockwise)

    def _menu_open_folder(self):
        self._goto_page(0)
        self._gallery._choose_dir()

    def _menu_export(self):
        self._goto_page(0)
        self._gallery._export_favorites()

    def _menu_rescan(self):
        self._goto_page(0)
        self._gallery._open_folder()

    def _menu_close(self):
        """⌘W 关闭最前面的窗口：大图查看器开着先关它，否则关主窗口。"""
        v = self._active_viewer()
        if v is not None:
            v.close()
            return
        self.close()

    def _menu_about(self):
        from PySide6.QtWidgets import QMessageBox
        from src.utils.app_info import app_version
        QMessageBox.about(
            self, "关于 AI显影",
            f"<b>AI显影</b> v{app_version()}<br><br>"
            "本地优先的照片管理工具：图库浏览、AI 精评、选片、检索与导出。<br>"
            "照片只存本地；API Key 存于 macOS 钥匙串或本地加密文件。")

    def _menu_help(self):
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.information(
            self, "AI显影帮助",
            "图库：★ 收藏 · 双击/空格开大图 · 底部 +/− 调缩略图大小\n"
            "大图：←/→ 翻页 · F 收藏 · 1-5 评分 · Shift+1-6 色标 · ⌘C 复制\n"
            "选片：[/] 打精选/淘汰旗标 · 检索：按标签/人物/地点找照片\n\n"
            "完整快捷键见各按钮悬停提示。")

    def _apply_macos_fullsize_content(self):
        """macOS 原生：内容铺满窗口（红绿灯浮在侧栏上，标题栏不再占一行）。

        对应 AppKit 的 NSWindowStyleMaskFullSizeContentView +
        titlebarAppearsTransparent + titleVisibility=hidden。
        纯 ctypes 调用系统 objc 运行时，无第三方依赖；失败静默回退标准标题栏。
        全过程写日志（含自检探针），便于在打包环境里定位"没效果"的原因。
        """
        if sys.platform != "darwin":
            return False
        try:
            import ctypes
            import ctypes.util          # 必须显式导入：PyInstaller 只按字面收集子模块
            from ctypes import CFUNCTYPE, c_bool, c_long, c_ulong, c_void_p
            from PySide6.QtGui import QGuiApplication
            # 仅真实 cocoa 平台：offscreen（测试/CI）下 winId 不是 NSView，
            # 直接走 objc 会段错误
            plat = QGuiApplication.platformName()
            if plat != "cocoa":
                logger.info("[titlebar] 跳过：平台 %s 非 cocoa", plat)
                return False
            objc = None
            for cand in (ctypes.util.find_library("objc"), "/usr/lib/libobjc.A.dylib"):
                if not cand:
                    continue
                try:
                    lib = ctypes.cdll.LoadLibrary(cand)
                    if hasattr(lib, "objc_msgSend"):
                        objc = lib
                        break
                except OSError:
                    continue
            if objc is None:
                logger.warning("[titlebar] 无法加载 libobjc，回退标准标题栏")
                return False
            objc.sel_registerName.restype = c_void_p
            objc.sel_registerName.argtypes = [ctypes.c_char_p]
            send = ctypes.cast(objc.objc_msgSend, c_void_p).value
            # arm64 不允许同一函数对象复用于不同签名，逐签名各建一个
            msg_obj = CFUNCTYPE(c_void_p, c_void_p, c_void_p)(send)
            msg_ul = CFUNCTYPE(c_ulong, c_void_p, c_void_p)(send)
            msg_mask = CFUNCTYPE(None, c_void_p, c_void_p, c_ulong)(send)
            msg_bool = CFUNCTYPE(None, c_void_p, c_void_p, c_bool)(send)
            msg_int = CFUNCTYPE(None, c_void_p, c_void_p, c_long)(send)

            def _sel(name):
                return objc.sel_registerName(name.encode())

            # winId() 会强制创建原生窗口，拿到 NSWindow
            ns_view = c_void_p(int(self.winId()))
            ns_win = msg_obj(ns_view, _sel("window"))
            if not ns_win:
                logger.warning("[titlebar] 取不到 NSWindow（winId=%s）", ns_view.value)
                return False
            FULL_SIZE = 1 << 15          # NSWindowStyleMaskFullSizeContentView
            mask = msg_ul(c_void_p(ns_win), _sel("styleMask"))
            target = mask | FULL_SIZE
            msg_mask(c_void_p(ns_win), _sel("setStyleMask:"), target)
            msg_bool(c_void_p(ns_win), _sel("setTitlebarAppearsTransparent:"), True)
            msg_int(c_void_p(ns_win), _sel("setTitleVisibility:"), 1)   # NSWindowTitleHidden
            # 标题栏区域要「分区露出下方内容」：左侧标题栏 = 侧栏色、右侧标题栏 =
            # 内容区色。因此窗口背景必须透明（不能刷成单一颜色，那会把整条标题栏
            # 抹平），并把标题栏那层的系统材质 view 隐掉——macOS 26/27 上仅靠
            # titlebarAppearsTransparent 透不干净，会留一层灰。
            # 前提：WA_ContentsMarginsRespectsSafeArea 已关（内容铺到 y=0），
            # 否则露出来的是父 widget 背景而不是侧栏/内容。
            try:
                objc.objc_getClass.restype = c_void_p
                objc.objc_getClass.argtypes = [ctypes.c_char_p]
                msg_setcolor = CFUNCTYPE(None, c_void_p, c_void_p, c_void_p)(send)
                msg_idx = CFUNCTYPE(c_void_p, c_void_p, c_void_p, c_ulong)(send)
                msg_cls3 = CFUNCTYPE(c_bool, c_void_p, c_void_p, c_void_p)(send)
                msg_getbool = CFUNCTYPE(c_bool, c_void_p, c_void_p)(send)
                ns_color_cls = c_void_p(objc.objc_getClass(b"NSColor"))
                effect_cls = c_void_p(objc.objc_getClass(b"NSVisualEffectView"))
                clear = msg_obj(ns_color_cls, _sel("clearColor"))
                if clear:
                    msg_setcolor(c_void_p(ns_win), _sel("setBackgroundColor:"), clear)
                # 递归找标题栏背景材质层（macOS 26/27 在 NSTitlebarContainerView
                # 的子视图里，不在第一层）。只隐藏 NSVisualEffectView，跳过
                # contentView 及其子树——红绿灯按钮是独立子视图，不受影响。
                content_view = msg_obj(c_void_p(ns_win), _sel("contentView"))
                theme = msg_obj(c_void_p(content_view), _sel("superview")) if content_view else 0

                def _hide_effects(view, depth=0):
                    if not view or depth > 4:
                        return 0
                    cnt_v = 0
                    subs = msg_obj(c_void_p(view), _sel("subviews"))
                    cnt = msg_ul(c_void_p(subs), _sel("count")) if subs else 0
                    for i in range(int(cnt)):
                        v = msg_idx(c_void_p(subs), _sel("objectAtIndex:"), i)
                        if not v or v == content_view:
                            continue
                        if effect_cls and msg_cls3(c_void_p(v), _sel("isKindOfClass:"), effect_cls):
                            msg_bool(c_void_p(v), _sel("setHidden:"), True)
                            cnt_v += 1
                        else:
                            cnt_v += _hide_effects(v, depth + 1)
                    return cnt_v

                hidden = _hide_effects(theme) if theme else 0
                trans = msg_getbool(c_void_p(ns_win), _sel("titlebarAppearsTransparent"))
                logger.info("[titlebar] 窗口背景透明 + 隐藏标题栏材质层 %s 个 view；"
                            "titlebarAppearsTransparent=%s", hidden, trans)
            except Exception as exc:
                logger.warning("[titlebar] 设置窗口背景失败：%s: %s", type(exc).__name__, exc)
            self._mac_titlebar_done = True
            self._titlebar_inset = 28    # 红绿灯行高（顶部热区仍需避让）
            logger.info("[titlebar] 全尺寸内容模式已应用：mask %s → %s",
                        hex(mask), hex(target))
            return True
        except Exception as exc:
            logger.warning("[titlebar] 设置失败，回退标准标题栏：%s: %s",
                           type(exc).__name__, exc)
            return False

    def _verify_titlebar(self):
        """自检探针：客户区顶部偏移（28=标准标题栏，0=内容已铺满）。写日志留证据。"""
        try:
            off = self.geometry().y() - self.frameGeometry().y()
            logger.info("[titlebar] 自检：客户区顶部偏移 %s px（0=已铺满 / 28=标题栏仍在）", off)
        except Exception:
            pass

    def showEvent(self, event):
        """显示阶段反复应用：Qt 在 show 时可能重建原生窗口、覆盖样式掩码。"""
        super().showEvent(event)
        if sys.platform == "darwin":
            self._apply_macos_fullsize_content()
            # 事件循环回到空闲后再补一次并自检（show 期间 Qt 还会动窗口状态）
            QTimer.singleShot(0, self._late_titlebar_pass)

    def _late_titlebar_pass(self):
        self._apply_macos_fullsize_content()
        self._verify_titlebar()

    def eventFilter(self, obj, event):
        """顶部标题栏区域自己实现窗口拖拽 / 双击缩放。

        全尺寸内容模式下 Qt 内容盖住了系统的标题栏热区，窗口拖不动；
        这里在侧栏与内容容器顶部 _titlebar_inset 高度内接管鼠标：
        按下 → startSystemMove（交回系统拖拽，含跨屏/吸附），双击 → 最大化切换。
        """
        if self._titlebar_inset and obj in (getattr(self, "_sidebar", None),
                                            getattr(self, "_content_wrap", None)):
            et = event.type()
            if et in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                pt = obj.mapTo(self, event.position().toPoint())
                if pt.y() < self._titlebar_inset:
                    if et == QEvent.Type.MouseButtonPress and event.button() == Qt.LeftButton:
                        wh = self.windowHandle()
                        if wh is not None:
                            wh.startSystemMove()
                            return True
                    if et == QEvent.Type.MouseButtonDblClick:
                        self.showNormal() if self.isMaximized() else self.showMaximized()
                        return True
        return super().eventFilter(obj, event)

    _PAGE_KEYS = ["gallery", "search", "culling", "home", "analysis", "report",
                  "prompt", "settings"]

    def _on_nav_changed(self, idx: int):
        key = self._nav_rows[idx] if 0 <= idx < len(self._nav_rows) else None
        if key is None:
            # 点到节头（不可选）：回退到当前页对应的行
            self._sync_nav_to_page()
            return
        for w in self._nav_items:
            w.set_selected(w._page_key == key)
        self._settings_item.set_selected(False)
        self._current_nav_key = key
        self._switch_page(self._PAGE_KEYS.index(key))

    def _sync_nav_to_page(self):
        """按当前 stack 页把 nav 选中行对齐回来（节头误点回退用）。"""
        cur = self._stack.currentIndex()
        key = self._PAGE_KEYS[cur] if 0 <= cur < len(self._PAGE_KEYS) else "gallery"
        if key == "settings":
            self._goto_settings()
            return
        if key in self._nav_rows:
            row = self._nav_rows.index(key)
            if self._nav.currentRow() != row:
                self._nav.blockSignals(True)
                self._nav.setCurrentRow(row)
                self._nav.blockSignals(False)
            self._on_nav_changed(row)

    def _switch_page(self, idx: int):
        if getattr(self, "_stack", None) is None:
            return
        self._stack.setCurrentIndex(idx)
        # 按页面对象分派（不写死索引）：以后再加页面不会踩索引地雷
        page = self._stack.widget(idx)
        if page is self._report:
            page.refresh()          # 进报告页时刷新统计
        elif page is self._search:
            page.on_enter()         # 进检索页：沿用图库当前目录

    # ---- 跨页面协作 ----
    def start_analysis(self, model_id, api_key, input_dir, output_dir, top_n=10,
                       model_override="", options=None, base_url_override="",
                       image_paths=None):
        self._goto_page(self._PAGE_KEYS.index("analysis"))
        self._home.set_analyzing(True)
        try:
            self._analysis.start(model_id, api_key, input_dir, output_dir, top_n,
                                 model_override, options, base_url_override,
                                 image_paths=image_paths)
        except Exception:
            logger.exception("[DIAG] MainWindow.start_analysis 调用 AnalysisPage.start 失败")

    def start_quick_review(self, model_id, api_key, image_paths, model_override="",
                           base_url_override=""):
        """快速选片：比较 1–6 张照片，只展示结果，不归档、不生成报告。"""
        self._goto_page(self._PAGE_KEYS.index("analysis"))
        self._home.set_analyzing(True)
        self._analysis.start(
            model_id, api_key, "", "", 1, model_override,
            {"dedup_level": "关闭", "quick_review": True}, base_url_override,
            image_paths=image_paths,
        )

    def set_summary(self, summary):
        self._last_summary = summary
        self._report.set_summary(summary)

    def set_analyzing(self, busy: bool):
        self._home.set_analyzing(busy)

    def closeEvent(self, event):
        """关闭窗口前先安全收尾 AI 分析、选片、图库与检索线程；并按需记住窗口尺寸。"""
        try:
            sm = SettingsManager()
            if sm.get_window_remember():
                sm.set_window_size(self.width(), self.height())
        except Exception:
            pass
        analysis_busy = self._analysis.is_running()
        culling_busy = self._culling.is_running()
        gallery_busy = self._gallery.is_running()
        search_busy = self._search.is_running()
        home_busy = self._home.is_busy()
        prompt_busy = self._prompt_edit.is_busy()
        settings_busy = self._settings_page.is_busy()
        if not (analysis_busy or culling_busy or gallery_busy or search_busy
                or home_busy or prompt_busy or settings_busy):
            event.accept()
            return

        box = QMessageBox(self)
        box.setWindowTitle("后台任务仍在运行")
        box.setIcon(QMessageBox.Warning)
        if prompt_busy:
            text = "提示词修图仍在处理（生成或结果缩略图加载中），退出会中止本次处理（已生成的图保留）。"
        elif analysis_busy and culling_busy:
            text = "AI 精评与照片扫描/预览都在进行。退出会中止这些后台任务。"
        elif analysis_busy:
            text = "AI 精评仍在进行，退出将中止本次分析（不会导出结果）。"
        elif culling_busy:
            text = "照片扫描或 RAW 大图预览仍在进行。退出会停止当前后台任务。"
        elif gallery_busy or search_busy:
            text = "照片缩略图仍在加载。退出会停止当前后台任务。"
        else:
            text = "模型连通性检测或影像人格档案生成仍在进行，退出会等待线程安全收尾。"
        box.setText(text)
        box.setStandardButtons(QMessageBox.Cancel | QMessageBox.Ok)
        box.setDefaultButton(QMessageBox.Cancel)
        if box.exec() != QMessageBox.Ok:
            event.ignore()
            return

        analysis_ok = not analysis_busy or self._analysis.wait_worker(10000)
        culling_ok = not culling_busy or self._culling.wait_workers(10000)
        gallery_ok = not gallery_busy or self._gallery.wait_workers(10000)
        search_ok = not search_busy or self._search.wait_workers(10000)
        home_ok = not home_busy or self._home.wait_workers(10000)
        prompt_ok = self._prompt_edit.stop_worker(10000)
        settings_ok = not settings_busy or self._settings_page.wait_workers(10000)
        if not (analysis_ok and culling_ok and gallery_ok and search_ok
                and home_ok and prompt_ok and settings_ok):
            logger.warning("[DIAG] 后台线程未在 10s 内结束，取消关闭以避免 QThread 崩溃")
            QMessageBox.warning(self, "仍在收尾", "后台任务还没有结束，请稍后再关闭窗口。")
            event.ignore()
            return
        event.accept()