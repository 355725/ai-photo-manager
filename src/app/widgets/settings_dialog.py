"""设置弹窗：API Key（钥匙串/本地加密保存）+ 视觉模型 + 模型名/端点覆盖 + 完成行为。"""
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from src.config.models_config import list_presets
from src.config.settings import SettingsManager
from src.app.workers.ping_worker import PingWorker


class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.resize(470, 650)
        self._settings = SettingsManager()
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self._key = QLineEdit()
        self._key.setEchoMode(QLineEdit.Password)
        self._key.setPlaceholderText("输入你的视觉模型 API Key")
        saved = self._settings.get_api_key()
        if saved:
            self._key.setText(saved)
        form.addRow("API Key", self._key)

        # 告知实际存放位置：macOS 走系统钥匙串，其他平台回退到本地加密文件
        storage = self._settings.get_api_key_storage()
        hint = {
            "keychain": "已存入 macOS 钥匙串（受系统权限保护，可在「钥匙串访问」中搜索「AI摄影管家」）",
            "encrypted": "存于本地加密文件（仅混淆级保护，能读到本机配置的程序可解密）",
            "none": "尚未配置",
        }.get(storage, "")
        self._key_hint = QLabel(hint, objectName="pageSub")
        self._key_hint.setWordWrap(True)
        layout_hint = QHBoxLayout()
        layout_hint.addSpacing(90)
        layout_hint.addWidget(self._key_hint, 1)

        self._model = QComboBox()
        for p in list_presets("vision"):
            self._model.addItem(p["name"], p["id"])
        idx = self._model.findData(self._settings.get_model_id())
        if idx >= 0:
            self._model.setCurrentIndex(idx)
        form.addRow("视觉模型", self._model)

        self._override = QLineEdit()
        self._override.setPlaceholderText("留空使用 glm-4v-flash；不要填 glm-5.3（它不支持图片）")
        self._override.setText(self._settings.get_model_override())
        form.addRow("模型名(可覆盖)", self._override)

        self._base_url = QLineEdit()
        self._base_url.setPlaceholderText("留空用预设端点；自定义兼容模型时填写")
        self._base_url.setText(self._settings.get_base_url())
        form.addRow("API 端点(可覆盖)", self._base_url)

        # ---- 文案模型（社媒导出的标题/正文/话题）----
        self._text_model = QComboBox()
        for p in list_presets("text"):
            self._text_model.addItem(p["name"], p["id"])
        tidx = self._text_model.findData(self._settings.get_text_model_id())
        if tidx >= 0:
            self._text_model.setCurrentIndex(tidx)
        form.addRow("文案模型", self._text_model)

        self._text_override = QLineEdit()
        self._text_override.setPlaceholderText("留空用预设（GLM=glm-4-flash / DeepSeek=deepseek-chat）")
        self._text_override.setText(self._settings.get_text_model_override())
        form.addRow("文案模型名", self._text_override)

        self._text_base_url = QLineEdit()
        self._text_base_url.setPlaceholderText("留空用预设端点（智谱 / DeepSeek）")
        self._text_base_url.setText(self._settings.get_text_base_url())
        form.addRow("文案端点", self._text_base_url)

        # 文案专用 Key：留空 = 沿用上面的视觉 Key。
        # 回显必须用 get_text_api_key_own()——若回显「继承来的」视觉 Key，
        # 用户一保存就会把它写成文案专用 Key，之后改视觉 Key 就不再生效。
        self._text_key = QLineEdit()
        self._text_key.setEchoMode(QLineEdit.Password)
        self._text_key.setPlaceholderText("留空 = 沿用上面的视觉 API Key（GLM 视觉+DeepSeek 文案时再填）")
        own = self._settings.get_text_api_key_own()
        if own:
            self._text_key.setText(own)
        form.addRow("文案 API Key", self._text_key)

        # ---- AI 提示词修图（图像编辑模型；Key 沿用上面的视觉 Key）----
        self._img_edit_model = QLineEdit()
        self._img_edit_model.setPlaceholderText(
            "如 gpt-image-1 / 图像编辑模型名（每次调用都会计费）")
        self._img_edit_model.setText(self._settings.get_image_edit_model())
        form.addRow("修图模型名", self._img_edit_model)

        self._img_edit_endpoint = QLineEdit()
        self._img_edit_endpoint.setPlaceholderText("留空 = OpenAI 官方端点（OpenAI 兼容服务商才填）")
        self._img_edit_endpoint.setText(self._settings.get_image_edit_endpoint())
        form.addRow("修图 API 端点", self._img_edit_endpoint)

        layout.addLayout(form)
        layout.addLayout(layout_hint)

        storage = self._settings.get_text_api_key_storage()
        text_hint = {
            "keychain": "文案 Key：已单独存入 macOS 钥匙串（条目名 text-api-key）",
            "encrypted": "文案 Key：已单独存于本地加密文件",
            "shared": "文案 Key：未单独设置，当前沿用视觉 API Key",
            "none": "文案 Key：未设置（生成文案前请先填 Key）",
        }.get(storage, "")
        self._text_key_hint = QLabel(text_hint, objectName="pageSub")
        self._text_key_hint.setWordWrap(True)
        layout.addWidget(self._text_key_hint)

        # 连通性 / 余额自检
        row_check = QHBoxLayout()
        self._check_btn = QPushButton("测试连接")
        self._check_btn.clicked.connect(self._run_self_check)
        row_check.addWidget(self._check_btn)
        self._check_result = QLabel("")
        self._check_result.setWordWrap(True)
        self._check_result.setStyleSheet("color:rgba(235,235,245,160);")
        row_check.addWidget(self._check_result, 1)
        layout.addLayout(row_check)

        self._notify = QCheckBox("分析完成时提醒（弹窗 + 提示音）")
        self._notify.setChecked(self._settings.get_notify_on_finish())
        layout.addWidget(self._notify)

        self._shutdown = QCheckBox("分析完成后自动关机")
        self._shutdown.setChecked(self._settings.get_auto_shutdown())
        layout.addWidget(self._shutdown)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _run_self_check(self):
        """读当前界面上的 Key/模型/端点，跑端到端自检（连通+余额+模型）。"""
        self._check_btn.setEnabled(False)
        self._check_result.setText("检测中…")
        self._check_result.setStyleSheet("color:rgba(235,235,245,160);")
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
        color = "#30D158" if ok else "#FF453A"
        if ok and "但" not in detail:
            color = "#30D158"
        elif ok:
            color = "#FF9F0A"  # 连通但余额/权限有问题
        self._check_result.setStyleSheet(f"color:{color};")
        self._check_result.setText(detail)

    def closeEvent(self, event):
        from src.app.workers.worker_cleanup import disconnect_signals
        w = getattr(self, "_ping_worker", None)
        if w is not None:
            if w.isRunning():
                w.wait(3000)
            # 弹窗关掉后主事件循环还在跑：残留 queued 信号会打到已删除的窗口 → segfault
            disconnect_signals(w)
        super().closeEvent(event)

    def _save(self):
        key = self._key.text().strip()
        self._settings.set_api_key(key)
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

        storage = self._settings.get_api_key_storage()
        where = {
            "keychain": "已存入 macOS 钥匙串，不会上传服务器。",
            "encrypted": "已保存到本地加密文件，不会上传服务器。",
            "none": "未设置 API Key。",
        }.get(storage, "不会上传服务器。")
        QMessageBox.information(self, "已保存", f"设置已保存。API Key {where}")
        self.accept()
