# -*- coding: utf-8 -*-
"""
设置对话框模块 - 使用 Fluent Widgets
"""

from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from PySide6.QtCore import Qt, Signal, QObject, QThread

from qfluentwidgets import (
    MessageBoxBase, SubtitleLabel, BodyLabel,
    SpinBox, LineEdit, ComboBox, Slider,
    PushButton, PasswordLineEdit,
    CardWidget, InfoBar, InfoBarPosition
)

from core.config import Config
from core.api_client import APIClient
from core.llm_providers import get_provider
from core.ui_utils import track_thread


class ConnectionTestWorker(QObject):
    """测试连接工作线程"""
    finished = Signal(bool, str)
    
    def __init__(self, provider):
        super().__init__()
        self._provider = provider
    
    def run(self):
        success, message = self._provider.test_connection()
        self.finished.emit(success, message)


class SettingsDialog(MessageBoxBase):
    """设置对话框"""
    
    settings_changed = Signal()
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.config = Config()
        self.api_client = APIClient()
        self._test_thread: QThread | None = None
        self._test_worker: ConnectionTestWorker | None = None
        
        self.titleLabel = SubtitleLabel("设置")
        self.viewLayout.addWidget(self.titleLabel)
        
        self._init_ui()
        self._load_settings()
        
        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        
        self.widget.setMinimumWidth(500)
    
    def _init_ui(self):
        """初始化UI"""
        # API设置
        api_card = CardWidget()
        api_layout = QVBoxLayout(api_card)
        api_layout.setContentsMargins(16, 16, 16, 16)
        api_layout.setSpacing(12)
        
        api_title = BodyLabel("🔗 API配置")
        api_title.setStyleSheet("font-weight: bold;")
        api_layout.addWidget(api_title)
        
        # LLM提供商选择
        provider_row = QHBoxLayout()
        provider_row.addWidget(BodyLabel("服务商:"))
        self.provider_combo = ComboBox()
        self._providers = self.api_client.get_available_providers()
        for p in self._providers:
            self.provider_combo.addItem(p["display_name"], p["name"])
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        provider_row.addWidget(self.provider_combo)
        provider_row.addStretch()
        api_layout.addLayout(provider_row)
        
        self.embedding_hint = BodyLabel("该服务商不支持知识库使用的向量模型，检索将改用关键词匹配")
        self.embedding_hint.setStyleSheet("color: #d48806; font-size: 12px;")
        api_layout.addWidget(self.embedding_hint)
        
        # API地址
        url_row = QHBoxLayout()
        url_row.addWidget(BodyLabel("API地址:"))
        self.api_url = LineEdit()
        self.api_url.setPlaceholderText("使用默认地址")
        url_row.addWidget(self.api_url, 1)
        api_layout.addLayout(url_row)
        
        # API密钥
        key_row = QHBoxLayout()
        key_row.addWidget(BodyLabel("API密钥:"))
        self.api_key = PasswordLineEdit()
        self.api_key.setPlaceholderText("sk-...")
        key_row.addWidget(self.api_key, 1)
        api_layout.addLayout(key_row)
        
        # 模型选择
        model_row = QHBoxLayout()
        model_row.addWidget(BodyLabel("模型:"))
        self.model_combo = ComboBox()
        model_row.addWidget(self.model_combo, 1)
        api_layout.addLayout(model_row)
        
        # 自定义模型名称
        custom_model_row = QHBoxLayout()
        custom_model_row.addWidget(BodyLabel("自定义模型:"))
        self.custom_model_input = LineEdit()
        self.custom_model_input.setPlaceholderText("留空则使用上方选择的模型")
        custom_model_row.addWidget(self.custom_model_input, 1)
        api_layout.addLayout(custom_model_row)
        
        # 测试连接按钮
        test_row = QHBoxLayout()
        test_row.addStretch()
        self.test_btn = PushButton("测试连接")
        self.test_btn.clicked.connect(self._test_connection)
        test_row.addWidget(self.test_btn)
        api_layout.addLayout(test_row)
        
        self.viewLayout.addWidget(api_card)
        
        # 高级设置
        adv_card = CardWidget()
        adv_layout = QVBoxLayout(adv_card)
        adv_layout.setContentsMargins(16, 16, 16, 16)
        adv_layout.setSpacing(12)
        
        adv_title = BodyLabel("⚙️ 高级设置")
        adv_title.setStyleSheet("font-weight: bold;")
        adv_layout.addWidget(adv_title)
        
        # 最大令牌
        tokens_row = QHBoxLayout()
        tokens_row.addWidget(BodyLabel("最大令牌:"))
        self.max_tokens = SpinBox()
        self.max_tokens.setRange(256, 8192)
        self.max_tokens.setValue(2048)
        self.max_tokens.setSingleStep(256)
        tokens_row.addWidget(self.max_tokens)
        tokens_row.addStretch()
        adv_layout.addLayout(tokens_row)
        
        # 温度
        temp_row = QHBoxLayout()
        temp_row.addWidget(BodyLabel("温度:"))
        self.temp_slider = Slider(Qt.Horizontal)
        self.temp_slider.setRange(0, 100)
        self.temp_slider.setValue(70)
        self.temp_slider.setFixedWidth(150)
        temp_row.addWidget(self.temp_slider)
        self.temp_label = BodyLabel("0.7")
        self.temp_label.setFixedWidth(30)
        self.temp_slider.valueChanged.connect(
            lambda v: self.temp_label.setText(f"{v/100:.1f}")
        )
        temp_row.addWidget(self.temp_label)
        temp_row.addStretch()
        adv_layout.addLayout(temp_row)
        
        self.viewLayout.addWidget(adv_card)
    
    def _selected_provider(self) -> str:
        return self._providers[self.provider_combo.currentIndex()]["name"]
    
    def _is_provider_switched(self) -> bool:
        return self._selected_provider() != self.config.get("llm_provider", "siliconflow")
    
    def _selected_model(self) -> str:
        """优先使用自定义模型名称"""
        return self.custom_model_input.text().strip() or self.model_combo.currentText().strip()
    
    def _on_provider_changed(self, index: int):
        """提供商切换时更新模型列表、API地址和密钥提示"""
        if index < 0 or index >= len(self._providers):
            return
        
        provider = self._providers[index]
        switched = self._is_provider_switched()
        
        # 自定义地址和密钥属于原来的服务商，切换后不沿用
        self.api_url.setPlaceholderText(provider["default_api_url"])
        self.api_url.setText("" if switched else self.config.get("api_base_url", "", include_env=False))
        self.api_key.clear()
        if switched:
            has_key = self.config.get_provider_env_key(provider["name"])
            self.api_key.setPlaceholderText("已从环境变量读取" if has_key else "请输入该服务商的 API 密钥")
        else:
            self.api_key.setPlaceholderText("已配置（不显示）" if self.config.get("api_key", "") else "sk-...")
        self.embedding_hint.setVisible(provider["name"] != "siliconflow")
        
        # 更新模型列表
        self.model_combo.clear()
        self.model_combo.addItems(provider["supported_models"])
        model = provider["default_model"] if switched else self.config.get("model_name", "") or provider["default_model"]
        if self.model_combo.findText(model) >= 0:
            self.model_combo.setCurrentText(model)
            self.custom_model_input.clear()
        else:
            # 模型不在列表中，放到自定义输入框
            self.custom_model_input.setText(model)
    
    def _load_settings(self):
        """加载设置"""
        current_provider = self.config.get("llm_provider", "siliconflow")
        for i, p in enumerate(self._providers):
            if p["name"] == current_provider:
                self.provider_combo.setCurrentIndex(i)
                break
        self._on_provider_changed(self.provider_combo.currentIndex())
        
        # 加载高级设置
        self.max_tokens.setValue(self.config.get("max_tokens", 2048))
        temp = int(self.config.get("temperature", 0.7) * 100)
        self.temp_slider.setValue(temp)
        self.temp_label.setText(f"{temp/100:.1f}")
    
    def _show_error(self, title: str, message: str):
        InfoBar.error(title=title, content=message, parent=self, position=InfoBarPosition.TOP)
    
    def _needs_new_key(self) -> bool:
        """换了服务商却没提供新密钥：不能把原服务商的密钥发给新服务商"""
        return (
            self._is_provider_switched()
            and not self.api_key.text().strip()
            and not self.config.get_provider_env_key(self._selected_provider())
        )
    
    def validate(self) -> bool:
        """点击保存时调用，返回 False 则不关闭对话框"""
        if self._needs_new_key():
            self._show_error("无法保存", "更换服务商后，请输入该服务商的 API 密钥")
            return False
        return self._save_settings()
    
    def _save_settings(self) -> bool:
        """保存设置"""
        settings: dict = {
            "llm_provider": self._selected_provider(),
            "api_base_url": self.api_url.text().strip(),
            "model_name": self._selected_model(),
            "max_tokens": self.max_tokens.value(),
            "temperature": self.temp_slider.value() / 100
        }
        api_key = self.api_key.text().strip()
        if api_key or self._is_provider_switched():
            # 切换后没输入新密钥，说明使用环境变量里的，要清掉原服务商的密钥
            settings["api_key"] = api_key
        
        saved = self.config.update(settings)
        self.api_client.reload_provider()
        self.settings_changed.emit()
        if not saved:
            self._show_error("保存失败", "设置只在本次运行有效，请检查 data 目录是否可写后重试")
        return saved
    
    def _test_connection(self):
        """用当前填写的内容测试连接，在后台线程进行"""
        if self._test_thread is not None:
            return
        if self._needs_new_key():
            self._show_error("测试失败", "请输入该服务商的 API 密钥")
            return
        
        provider_name = self._selected_provider()
        api_key = self.api_key.text().strip()
        if not api_key:
            api_key = (self.config.get_provider_env_key(provider_name) if self._is_provider_switched()
                       else self.config.get("api_key", ""))
        if not api_key:
            self._show_error("测试失败", "请输入API密钥")
            return
        
        provider = get_provider(provider_name)(
            api_key=api_key,
            api_url=self.api_url.text().strip() or None,
            model=self._selected_model() or None
        )
        self.test_btn.setEnabled(False)
        self.test_btn.setText("测试中...")
        
        self._test_thread = QThread()
        self._test_worker = ConnectionTestWorker(provider)
        self._test_worker.moveToThread(self._test_thread)
        self._test_thread.started.connect(self._test_worker.run)
        self._test_worker.finished.connect(self._on_test_finished)
        self._test_worker.finished.connect(self._test_thread.quit)
        self._test_thread.finished.connect(self._on_test_thread_finished)
        self._test_thread.start()
        track_thread(self._test_thread, self._test_worker)
    
    def _on_test_finished(self, success: bool, message: str):
        if success:
            InfoBar.success(title="连接成功", content=message, parent=self, position=InfoBarPosition.TOP)
        else:
            self._show_error("连接失败", message)
    
    def _on_test_thread_finished(self):
        self._test_worker = None
        self._test_thread = None
        self.test_btn.setEnabled(True)
        self.test_btn.setText("测试连接")
