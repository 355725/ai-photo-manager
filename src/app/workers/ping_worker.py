"""后台线程：端到端自检（连通性 + 余额/权限 + 模型可用），避免阻塞 UI。"""
from PySide6.QtCore import QThread, Signal

from src.core.ai.ping import self_check


class PingWorker(QThread):
    done = Signal(bool, int, str)   # ok(端点可达), 延迟ms, 详情

    def __init__(self, model_id, api_key, base_url_override="", model_override="",
                 parent=None):
        super().__init__(parent)
        self._model_id = model_id
        self._api_key = api_key
        self._base_url_override = base_url_override
        self._model_override = model_override

    def run(self):
        ok, ms, detail = self_check(
            self._model_id, self._api_key,
            self._base_url_override, self._model_override,
        )
        self.done.emit(ok, ms, detail)
