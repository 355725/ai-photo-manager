"""分析后台线程：在独立线程跑 AnalysisController，通过信号回报进度。

GUI 线程只接收信号，不阻塞。
"""
import threading

from PySide6.QtCore import QThread, Signal

from src.app.controllers.analysis_controller import AnalysisController
from src.utils.file_utils import list_images
from src.utils.logger import get_logger

logger = get_logger()


class AnalysisWorker(QThread):
    progress = Signal(str, int, int, str)   # stage, current, total, message
    finished = Signal(object)               # summary dict
    error = Signal(str)
    cancelled = Signal(object)              # {"reason","analysed","total","output_dir"}
    confirm = Signal(object)                # 精选确认：list[{"path","name","score","grade"}]

    # 用户确认对话框的最长等待（毫秒级 Event.wait 用秒）。防呆上限：
    # 正常人几秒内就会点完；万一主线程弹框失败，超时后按 AI 推荐继续，不卡死线程。
    _CONFIRM_TIMEOUT_SEC = 1800

    def __init__(self, model_id, api_key, input_dir, output_dir, top_n=10, options=None,
                 model_override="", base_url_override="", image_paths=None):
        super().__init__()
        self._model_id = model_id
        self._api_key = api_key
        self._input_dir = input_dir
        self._output_dir = output_dir
        self._top_n = top_n
        self._options = options
        self._model_override = model_override
        self._base_url_override = base_url_override
        self._image_paths = list(image_paths) if image_paths is not None else None
        self._ctrl = AnalysisController()
        self._confirm_event = threading.Event()
        self._confirm_result = None

    def stop(self):
        self._ctrl.stop()

    def reply_confirm(self, picked_paths):
        """主线程槽：把用户勾选结果交回工作线程（None = 跳过确认，按 AI 推荐）。"""
        self._confirm_result = picked_paths
        self._confirm_event.set()

    def _confirm_hook(self, items):
        """工作线程侧：发信号给主线程弹框，然后阻塞等结果。"""
        self._confirm_event.clear()
        self._confirm_result = None
        self.confirm.emit(items)
        if not self._confirm_event.wait(self._CONFIRM_TIMEOUT_SEC):
            logger.warning("[DIAG] 精选确认等待超时（%ds），按 AI 推荐继续",
                           self._CONFIRM_TIMEOUT_SEC)
            return None
        return self._confirm_result

    def run(self):
        try:
            # 单张体检直接使用指定文件；批量分析才递归扫描输入目录并排除输出副本。
            paths = self._image_paths
            if paths is None:
                paths = list_images(self._input_dir, exclude_dirs=[self._output_dir])
            if not paths:
                self.error.emit("所选文件夹没有受支持的图片（jpg/jpeg/png/webp/bmp/tif 或 NEF/CR2/ARW 等 RAW）。")
                return
            self._ctrl.run(
                paths, self._model_id, self._api_key, self._output_dir,
                self._top_n, self._options,
                model_override=self._model_override,
                base_url_override=self._base_url_override,
                on_progress=lambda s, c, t, m: self.progress.emit(s, c, t, m),
                on_done=lambda summary: self.finished.emit({
                    **summary,
                    "input_dir": self._input_dir,
                    "model_id": self._model_id,
                }),
                on_cancelled=lambda info: self.cancelled.emit({
                    **info,
                    "input_dir": self._input_dir,
                    "model_id": self._model_id,
                }),
                confirm_tier1=self._confirm_hook,
            )
        except Exception as e:
            logger.exception("[DIAG] AnalysisWorker.run 异常")
            self.error.emit(str(e))
