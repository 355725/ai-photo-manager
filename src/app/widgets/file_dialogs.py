"""统一的「选择文件夹 / 选择文件」对话框。

为什么不用 macOS 原生面板
--------------------------
`QFileDialog.getExistingDirectory(...)` / `getOpenFileNames(...)` 默认走系统原生
NSOpenPanel。用户反馈：点「选择文件夹」后**原生选目录窗口根本不出现/点不动**，整个
app 表现为卡死（其实是已进入模态等待，窗口却不可见）。原生面板依赖应用被系统正确
激活，在 ad-hoc 签名、从非标准位置启动、系统 beta 等情况下都可能踩到；一旦踩到，
用户既看不到窗口也操作不了主界面，只能强退。

因此这里统一改用 Qt **自绘**的对话框（`DontUseNativeDialog`）：
- 由应用自己绘制，必定可见、可交互，不依赖系统激活状态；
- 代价是外观不是 macOS 原生风格（可靠性优先，这是刻意的取舍）；
- 打开前后主动 raise/activate，避免被主窗口遮住而看起来"没反应"。

全应用统一走 `pick_directory()` / `pick_files()`，避免各处各写一份、行为不一致。
"""
from typing import List, Sequence

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QFileDialog


def _sidebar_urls() -> List[QUrl]:
    """访达常用位置侧栏：家目录 + 桌面/文档/图片/下载/影片 + 外接卷。"""
    import os

    home = os.path.expanduser("~")
    names = ["Desktop", "Documents", "Pictures", "Downloads", "Movies"]
    paths = [home] + [os.path.join(home, n) for n in names] + ["/Volumes"]
    return [QUrl.fromLocalFile(p) for p in paths if os.path.isdir(p)]


def _prepare(dlg: QFileDialog, parent, start_dir: str) -> None:
    """统一设置：禁用原生面板 + 定位起始目录 + 主动激活到前台。

    自绘面板的「好用性」补齐（否则像上一版一样难找文件）：
    - 访达常用位置侧栏（桌面/文档/图片/下载/外接盘）；
    - 详细列表视图 + 更大的窗口；
    - 文件名输入框支持直接粘贴完整路径后回车定位。
    """
    dlg.setOption(QFileDialog.Option.DontUseNativeDialog, True)
    dlg.setOption(QFileDialog.Option.DontResolveSymlinks, True)
    try:
        dlg.setViewMode(QFileDialog.ViewMode.Detail)
        dlg.resize(780, 540)
        dlg.setSidebarUrls(_sidebar_urls())
    except Exception:
        pass
    if start_dir:
        try:
            dlg.setDirectory(start_dir)
        except Exception:
            pass
    try:
        win = parent.window() if parent is not None else None
        if win is not None:
            win.raise_()
            win.activateWindow()
    except Exception:
        pass
    try:
        dlg.raise_()
        dlg.activateWindow()
    except Exception:
        pass


def pick_directory(parent, title: str = "选择文件夹", start_dir: str = "") -> str:
    """弹出目录选择框，返回所选目录；取消或未选择返回空串。

    永不抛异常、永不返回 None（调用方统一按 `if d:` 判断即可）。
    """
    dlg = QFileDialog(parent, title)
    dlg.setFileMode(QFileDialog.FileMode.Directory)
    dlg.setOption(QFileDialog.Option.ShowDirsOnly, True)
    _prepare(dlg, parent, start_dir)

    if dlg.exec() != QFileDialog.DialogCode.Accepted:
        return ""
    files = dlg.selectedFiles() or []
    return str(files[0]) if files and files[0] else ""


def pick_files(parent, title: str = "选择文件", start_dir: str = "",
               name_filter: str = "", extensions: Sequence[str] = ()) -> List[str]:
    """弹出多选文件框，返回所选文件路径列表；取消返回空列表。

    extensions：如 (".jpg", ".nef")，会自动拼成「支持的照片 (*.jpg *.nef)」过滤器；
    也可直接用 name_filter 传完整过滤器字符串（优先级更高）。
    """
    dlg = QFileDialog(parent, title)
    dlg.setFileMode(QFileDialog.FileMode.ExistingFiles)
    if not name_filter and extensions:
        patterns = " ".join(f"*{e}" for e in extensions)
        name_filter = f"支持的照片 ({patterns})"
    if name_filter:
        dlg.setNameFilter(name_filter)
    _prepare(dlg, parent, start_dir)

    if dlg.exec() != QFileDialog.DialogCode.Accepted:
        return []
    return [str(p) for p in (dlg.selectedFiles() or []) if p]
