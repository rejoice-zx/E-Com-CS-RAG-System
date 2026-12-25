# -*- coding: utf-8 -*-
"""
客户问答界面 - 集成知识库和会话同步
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QFrame,
    QScrollArea, QLabel, QStackedWidget, QSizePolicy, QApplication
)
from PySide6.QtCore import Qt, Signal, QTimer, QThread, QObject, QSize
from PySide6.QtGui import QFontMetrics

from qfluentwidgets import (
    PushButton, PrimaryPushButton, TransparentPushButton, LineEdit,
    CardWidget, BodyLabel, TitleLabel,
    SubtitleLabel, FluentIcon, TransparentToolButton,
    InfoBar, InfoBarPosition, MessageBox
)

from core.conversation import ConversationManager, Conversation, split_human_reply
from core.api_client import APIClient
from core.shared_data import KnowledgeStore
from core.statistics import StatisticsManager
from core.ui_utils import track_thread
from ui.markdown_renderer import set_markdown


class ChatWorker(QObject):
    """聊天工作线程 - 优化内存管理"""
    finished = Signal(str, str, float, dict)
    failed = Signal(str)

    def __init__(self, conv_id: str, text: str, history: list):
        super().__init__()
        self._conv_id = conv_id
        self._text = text
        self._history = history
        self._is_cancelled = False

    def cancel(self):
        """取消任务"""
        self._is_cancelled = True

    def run(self):
        if self._is_cancelled:
            return
            
        try:
            knowledge_store = KnowledgeStore()
            knowledge_store.search(self._text)

            context = None
            confidence = 0.0
            rag_trace: dict = {}
            search_result = knowledge_store.get_last_search_result()
            if search_result:
                if search_result.context_text:
                    context = search_result.context_text
                confidence = search_result.confidence

            if self._is_cancelled:
                return

            from core.config import Config
            from core.shared_data import (
                build_system_prompt,
                build_messages,
                format_prompt_preview,
                trim_history,
                truncate_text,
            )

            config = Config()
            max_history_messages = config.get("history_max_messages", 12)
            max_history_chars = config.get("history_max_chars", 6000)
            max_context_chars = config.get("context_max_chars", 4000)

            trimmed_history = trim_history(self._history, max_history_messages, max_history_chars)
            system_prompt = build_system_prompt(truncate_text(context, max_context_chars) if context else None)
            messages = build_messages(system_prompt, self._text, trimmed_history)
            final_prompt = format_prompt_preview(messages)

            if search_result:
                rag_trace = search_result.to_dict()
                rag_trace["final_prompt"] = final_prompt
            else:
                rag_trace = {
                    "query": self._text,
                    "rewritten_query": "",
                    "retrieved_items": [],
                    "context_text": context or "",
                    "confidence": confidence,
                    "search_method": "unknown",
                    "final_prompt": final_prompt,
                }

            if self._is_cancelled:
                return

            client = APIClient()
            if client.is_configured():
                response, error = client.chat(
                    messages,
                    history_len=len(trimmed_history),
                    context_len=len(truncate_text(context, max_context_chars)) if context else 0,
                )
            else:
                response = self._answer_from_knowledge(search_result)
                error = "未配置 API 密钥"
            rag_trace["llm_error"] = error
            
            if not self._is_cancelled:
                self.finished.emit(self._conv_id, response, confidence, rag_trace)
        except Exception as e:
            if not self._is_cancelled:
                self.failed.emit(str(e))


    @staticmethod
    def _answer_from_knowledge(search_result) -> str:
        """没有配置模型时，直接用知识库里最匹配的答案回复"""
        if search_result and search_result.retrieved_items:
            item, _ = search_result.retrieved_items[0]
            return f"{item.answer}\n\n（演示模式：未配置 API 密钥，以上内容直接取自知识库）"
        return (
            "抱歉，知识库里没有找到相关内容。您可以换个说法，或点击左侧的“转人工客服”。"
            "\n\n（演示模式：未配置 API 密钥）"
        )


class ConversationListItem(CardWidget):
    """对话列表项"""
    
    clicked = Signal(str)
    delete_clicked = Signal(str)
    
    def __init__(self, conversation: Conversation, parent=None):
        super().__init__(parent)
        self.conv_id = conversation.id
        self.title = conversation.title
        
        self.setFixedHeight(50)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumWidth(0)
        self.setCursor(Qt.PointingHandCursor)
        
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(12, 8, 8, 8)
        self._layout.setSpacing(8)
        
        # 对话图标 - 使用📝
        self.icon_label = BodyLabel("📝")
        self.icon_label.setFixedWidth(24)
        self._layout.addWidget(self.icon_label)
        
        # 标题
        self.title_label = BodyLabel(self.title)
        self.title_label.setStyleSheet("color: inherit;")
        self.title_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.title_label.setMinimumWidth(0)
        self._layout.addWidget(self.title_label, 1)
        
        # 删除按钮 - 使用BodyLabel作为按钮避免边框问题
        self.delete_btn = BodyLabel("✕")
        self.delete_btn.setFixedSize(24, 24)
        self.delete_btn.setAlignment(Qt.AlignCenter)
        self.delete_btn.setCursor(Qt.PointingHandCursor)
        self.delete_btn.setStyleSheet("""
            QLabel {
                color: #999;
                font-size: 14px;
                border-radius: 4px;
            }
            QLabel:hover {
                color: #ff4d4f;
                background-color: rgba(255, 77, 79, 0.1);
            }
        """)
        self.delete_btn.setVisible(False)
        self.delete_btn.mousePressEvent = lambda e: self.delete_clicked.emit(self.conv_id)
        self._layout.addWidget(self.delete_btn)

        self._update_title_elide()

    def _update_title_elide(self):
        margins = self._layout.contentsMargins()
        available = self.width() - margins.left() - margins.right()
        available -= self.icon_label.width()
        available -= self._layout.spacing()
        if self.delete_btn.isVisible():
            available -= self.delete_btn.width()
            available -= self._layout.spacing()
        if available < 0:
            available = 0
        fm = QFontMetrics(self.title_label.font())
        self.title_label.setText(fm.elidedText(self.title, Qt.ElideRight, available))
    
    def enterEvent(self, event):
        self.delete_btn.setVisible(True)
        self._update_title_elide()
        super().enterEvent(event)
    
    def leaveEvent(self, event):
        self.delete_btn.setVisible(False)
        self._update_title_elide()
        super().leaveEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_title_elide()
    
    def mousePressEvent(self, event):
        # 不调用父类的 mousePressEvent，避免触发 CardWidget 的点击效果
        pass
    
    def mouseReleaseEvent(self, event):
        # 重写以阻止 CardWidget 发出无参数的 clicked 信号
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.conv_id)


class Sidebar(QFrame):
    """简化版侧边栏 - 只有新建对话和历史列表"""
    
    new_conversation = Signal()
    conversation_selected = Signal(str)
    conversation_deleted = Signal(str)
    transfer_to_human = Signal()  # 转人工信号
    admin_clicked = Signal()  # 管理员入口信号
    
    PAGE_SIZE = 50  # 历史列表每次显示的数量
    
    def _ensure_valid_font_point_size(self, widget: QWidget) -> None:
        font = widget.font()
        if font.pointSize() > 0:
            return
        base = QApplication.font()
        point_size = base.pointSize()
        if point_size <= 0:
            point_size = 10
        font.setPointSize(point_size)
        widget.setFont(font)
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.conv_items = {}
        self.current_id = None
        self._conversations = []
        self._visible_count = self.PAGE_SIZE
        
        self.setFixedWidth(260)
        self.setStyleSheet("""
            Sidebar {
                background-color: transparent;
                border-right: 1px solid rgba(0,0,0,0.1);
            }
        """)
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 20, 16, 20)
        layout.setSpacing(16)
        
        # 标题 - 使用机器人图标
        title = TitleLabel("🤖 智能客服")
        layout.addWidget(title)
        
        # 新建对话按钮
        self.new_btn = PrimaryPushButton(FluentIcon.ADD, "新建对话")
        self.new_btn.setFixedHeight(40)
        self.new_btn.clicked.connect(self.new_conversation.emit)
        layout.addWidget(self.new_btn)
        
        # 转人工按钮
        self.transfer_btn = PushButton(FluentIcon.HEADPHONE, "转人工客服")
        self.transfer_btn.setFixedHeight(36)
        self.transfer_btn.clicked.connect(self.transfer_to_human.emit)
        layout.addWidget(self.transfer_btn)
        
        # 历史对话标签
        history_label = SubtitleLabel("历史对话")
        history_label.setStyleSheet("color: gray; margin-top: 8px;")
        layout.addWidget(history_label)
        
        # 历史对话列表区域
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        
        self.list_container = QWidget()
        self.list_container.setStyleSheet("background: transparent;")
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(6)
        self.list_layout.addStretch()
        
        self.scroll_area.setWidget(self.list_container)
        layout.addWidget(self.scroll_area, 1)
        
        # 管理员入口按钮（底部）
        self.admin_btn = TransparentToolButton(FluentIcon.PEOPLE)
        self.admin_btn.setFixedSize(36, 36)
        self.admin_btn.setIconSize(QSize(16, 16))
        self._ensure_valid_font_point_size(self.admin_btn)
        self.admin_btn.setToolTip("管理员入口")
        self.admin_btn.clicked.connect(self.admin_clicked.emit)
        
        admin_layout = QHBoxLayout()
        admin_layout.addWidget(self.admin_btn)
        admin_layout.addStretch()
        layout.addLayout(admin_layout)
    
    def set_conversations(self, conversations: list):
        """设置对话列表"""
        self._conversations = conversations
        self.conv_items.clear()
        
        while self.list_layout.count() > 0:
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        
        for conv in conversations[:self._visible_count]:
            self._add_item(conv)
        
        hidden = len(conversations) - self._visible_count
        if hidden > 0:
            more_btn = TransparentPushButton(f"显示更早的对话（还有 {hidden} 个）")
            more_btn.clicked.connect(self._show_more)
            self.list_layout.addWidget(more_btn)
        self.list_layout.addStretch()
        
        # 列表项重建后恢复当前对话的高亮
        self._select(self.current_id)
    
    def _show_more(self):
        self._visible_count += self.PAGE_SIZE
        self.set_conversations(self._conversations)
    
    def add_conversation(self, conv: Conversation):
        """添加新对话"""
        stretch = self.list_layout.takeAt(self.list_layout.count() - 1)
        self._add_item(conv, insert_at=0)
        self.list_layout.addStretch()
        self._select(conv.id)
    
    def _add_item(self, conv: Conversation, insert_at=-1):
        """添加项"""
        item = ConversationListItem(conv)
        item.clicked.connect(self._on_clicked)
        item.delete_clicked.connect(self._on_delete)
        
        if insert_at >= 0:
            self.list_layout.insertWidget(insert_at, item)
        else:
            self.list_layout.addWidget(item)
        self.conv_items[conv.id] = item
    
    def _on_clicked(self, conv_id: str):
        self._select(conv_id)
        self.conversation_selected.emit(conv_id)
    
    def _on_delete(self, conv_id: str):
        self.conversation_deleted.emit(conv_id)
    
    def _select(self, conv_id: str):
        if self.current_id and self.current_id in self.conv_items:
            self.conv_items[self.current_id].setStyleSheet("")
        if conv_id in self.conv_items:
            self.conv_items[conv_id].setStyleSheet(
                "CardWidget { border: 2px solid #0078d4; }"
            )
        self.current_id = conv_id


class MessageBubble(QFrame):
    """消息气泡 - 支持 Markdown 渲染，宽度自适应"""
    
    def __init__(self, role: str, content: str, parent=None):
        super().__init__(parent)
        self.role = role
        self.content = content
        
        # 设置大小策略为根据内容调整
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Minimum)
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)
        
        if role == "user":
            # 用户消息 - 浅蓝色气泡，纯文本
            self.setStyleSheet("""
                QFrame {
                    background-color: #bbdefb;
                    border-radius: 16px;
                    border: 1px solid #90caf9;
                }
                QLabel {
                    border: none;
                    background: transparent;
                }
            """)
            label = BodyLabel(content)
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            label.setStyleSheet("color: #000000; font-size: 14px; border: none; background: transparent;")
            layout.addWidget(label)
        else:
            # AI/人工客服消息 - 白色气泡，支持 Markdown
            self.setStyleSheet("""
                QFrame {
                    background-color: #ffffff;
                    border-radius: 16px;
                    border: 1px solid #e0e0e0;
                }
                QLabel {
                    border: none;
                    background: transparent;
                }
            """)
            
            # 根据消息内容判断是人工客服还是AI
            is_human, text = split_human_reply(content)
            if is_human:
                ai_label = BodyLabel("👨‍💼 人工客服")
                ai_label.setStyleSheet("color: #722ed1; font-weight: bold; font-size: 13px; border: none; background: transparent;")
            else:
                ai_label = BodyLabel("🤖 智能客服")
                ai_label.setStyleSheet("color: #1976d2; font-weight: bold; font-size: 13px; border: none; background: transparent;")
            layout.addWidget(ai_label)
            
            # 使用 QLabel 显示 Markdown 渲染后的 HTML
            content_label = QLabel()
            content_label.setStyleSheet("""
                QLabel {
                    border: none;
                    background: transparent;
                    color: #424242;
                    font-size: 14px;
                    line-height: 1.5;
                }
            """)
            
            set_markdown(content_label, text)
            
            layout.addWidget(content_label)


class WelcomeWidget(QWidget):
    """欢迎界面"""
    
    question_clicked = Signal(str)
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.api = APIClient()
        self._init_ui()
    
    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 60, 40, 40)
        layout.setSpacing(32)
        
        layout.addStretch(2)
        
        greeting = TitleLabel("有什么我能帮你的吗？")
        greeting.setAlignment(Qt.AlignCenter)
        greeting.setStyleSheet("font-size: 28px;")
        layout.addWidget(greeting)
        
        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(10)
        self._grid.setVerticalSpacing(12)
        self._question_buttons = []
        for q in self.api.get_recommended_questions():
            btn = PushButton(q)
            btn.clicked.connect(lambda checked, text=q: self.question_clicked.emit(text))
            self._question_buttons.append(btn)
        self._columns = 0
        self._arrange_questions(2)
        
        grid_row = QHBoxLayout()
        grid_row.addStretch()
        grid_row.addLayout(self._grid)
        grid_row.addStretch()
        layout.addLayout(grid_row)
        layout.addStretch(3)
    
    def _arrange_questions(self, columns: int):
        if columns == self._columns:
            return
        self._columns = columns
        for i, btn in enumerate(self._question_buttons):
            self._grid.addWidget(btn, i // columns, i % columns)
    
    def resizeEvent(self, event):
        """窗口较窄时每行放两个问题，避免文字被截断"""
        super().resizeEvent(event)
        widest = max(btn.sizeHint().width() for btn in self._question_buttons)
        available = self.width() - 80  # 左右边距
        self._arrange_questions(4 if available >= 4 * widest + 30 else 2)


class ChatArea(QWidget):
    """聊天区域"""
    
    message_sent = Signal(str)
    question_clicked = Signal(str)
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self._thinking_row: QWidget | None = None
        self._init_ui()
    
    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        
        self.stack = QStackedWidget()
        
        self.welcome = WelcomeWidget()
        self.welcome.question_clicked.connect(self.question_clicked.emit)
        self.stack.addWidget(self.welcome)
        
        self.chat_widget = QWidget()
        chat_layout = QVBoxLayout(self.chat_widget)
        chat_layout.setContentsMargins(0, 0, 0, 0)
        
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { border: none; }")
        
        self.msg_container = QWidget()
        self.msg_layout = QVBoxLayout(self.msg_container)
        self.msg_layout.setContentsMargins(40, 24, 40, 24)
        self.msg_layout.setSpacing(16)
        self.msg_layout.addStretch()
        
        self.scroll.setWidget(self.msg_container)
        chat_layout.addWidget(self.scroll)
        
        self.stack.addWidget(self.chat_widget)
        layout.addWidget(self.stack, 1)
        
        # 输入区
        input_card = CardWidget()
        input_layout = QHBoxLayout(input_card)
        input_layout.setContentsMargins(16, 8, 16, 8)
        input_layout.setSpacing(12)
        
        self.input_edit = LineEdit()
        self.input_edit.setPlaceholderText("输入您的问题...")
        self.input_edit.setFixedHeight(44)
        self.input_edit.setClearButtonEnabled(True)
        self.input_edit.returnPressed.connect(self._send)
        self.input_edit.setStyleSheet("""
            LineEdit {
                font-size: 14px;
                padding: 0 12px;
            }
        """)
        input_layout.addWidget(self.input_edit, 1)
        
        self.send_btn = PrimaryPushButton(FluentIcon.SEND, "发送")
        self.send_btn.setFixedSize(80, 38)
        self.send_btn.clicked.connect(self._send)
        input_layout.addWidget(self.send_btn)
        
        input_container = QWidget()
        ic_layout = QHBoxLayout(input_container)
        ic_layout.setContentsMargins(40, 16, 40, 24)
        ic_layout.addWidget(input_card)
        layout.addWidget(input_container)
    
    def show_welcome(self):
        self.stack.setCurrentIndex(0)
        self._clear_messages()
    
    def show_chat(self):
        self.stack.setCurrentIndex(1)
    
    def _clear_messages(self):
        self._thinking_row = None
        while self.msg_layout.count() > 1:
            item = self.msg_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
    
    def add_message(self, role: str, content: str):
        if self.stack.currentIndex() == 0:
            self.show_chat()
        
        stretch = self.msg_layout.takeAt(self.msg_layout.count() - 1)
        
        row = QHBoxLayout()
        row.setSpacing(0)
        
        bubble = MessageBubble(role, content)
        # 设置最大宽度为聊天区域的70%，最小100px
        max_width = max(100, int(self.scroll.viewport().width() * 0.7))
        bubble.setMaximumWidth(max_width)
        
        if role == "user":
            row.addStretch()
            row.addWidget(bubble)
        else:
            row.addWidget(bubble)
            row.addStretch()
        
        container = QWidget()
        container.setLayout(row)
        self.msg_layout.addWidget(container)
        self.msg_layout.addStretch()
        
        QTimer.singleShot(50, self._scroll_bottom)
    
    def set_thinking(self, visible: bool):
        """显示或移除末尾的“正在思考”气泡"""
        if visible == (self._thinking_row is not None):
            return
        if visible:
            self.add_message("assistant", "正在思考，请稍候…")
            self._thinking_row = self.msg_layout.itemAt(self.msg_layout.count() - 2).widget()
        else:
            self.msg_layout.removeWidget(self._thinking_row)
            self._thinking_row.deleteLater()
            self._thinking_row = None
    
    def load_conversation(self, conv: Conversation):
        self._clear_messages()
        if conv.messages:
            for msg in conv.messages:
                self.add_message(msg.role, msg.content)
            self.show_chat()
        else:
            self.show_welcome()
    
    def _scroll_bottom(self):
        sb = self.scroll.verticalScrollBar()
        sb.setValue(sb.maximum())
    
    def _send(self):
        text = self.input_edit.text().strip()
        if text:
            # 先清空再发送，发送失败时会把内容填回来
            self.input_edit.clear()
            self.message_sent.emit(text)


class ChatInterface(QWidget):
    """客户问答界面 - 集成知识库检索"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("chat_interface")
        
        self.conv_manager = ConversationManager()
        self.api = APIClient()
        self.knowledge_store = KnowledgeStore()

        self._sending = False
        self._chat_thread: QThread | None = None
        self._chat_worker: ChatWorker | None = None
        self._sending_conv_id: str | None = None  # 正在等待回复的对话

        self._displayed_conv: Conversation | None = None  # 界面当前显示的内容
        self._refresh_timer = QTimer(self)
        
        self._init_ui()
        self._connect_signals()
        self._load_conversations()

        # 客服回复、工作台转人工等操作可能来自其他窗口或进程
        self._refresh_timer.timeout.connect(self._poll_conversation)
        self._refresh_timer.start(1000)
    
    def _init_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        
        self.sidebar = Sidebar()
        layout.addWidget(self.sidebar)
        
        self.chat_area = ChatArea()
        layout.addWidget(self.chat_area, 1)
    
    def _connect_signals(self):
        self.sidebar.new_conversation.connect(self._new_conv)
        self.sidebar.conversation_selected.connect(self._select_conv)
        self.sidebar.conversation_deleted.connect(self._delete_conv)
        self.sidebar.transfer_to_human.connect(self._transfer_to_human)
        self.chat_area.message_sent.connect(self._send_message)
        self.chat_area.question_clicked.connect(self._send_message)
    
    def _load_conversations(self):
        convs = self.conv_manager.get_all_conversations()
        self.sidebar.set_conversations(convs)
    
    def _show_error(self, title: str, message: str):
        InfoBar.error(title=title, content=message, parent=self, position=InfoBarPosition.TOP)
    
    def _sync_messages(self):
        """让消息区与当前对话一致，并在等待回复的对话里显示“正在思考”"""
        self.chat_area.set_thinking(False)
        self._sync_bubbles()
        conv = self.conv_manager.current_conversation
        self.chat_area.set_thinking(self._sending and conv is not None and conv.id == self._sending_conv_id)
    
    def _sync_bubbles(self):
        """只追加新消息"""
        conv = self.conv_manager.current_conversation
        shown = self._displayed_conv
        self._displayed_conv = conv
        
        if conv is None:
            if shown is not None:
                self.chat_area.show_welcome()
            return
        if shown is conv:
            return
        shown_count = len(shown.messages) if shown and shown.id == conv.id else 0
        if shown is None or shown.id != conv.id or shown_count > len(conv.messages):
            self.chat_area.load_conversation(conv)
            return
        for msg in conv.messages[shown_count:]:
            self.chat_area.add_message(msg.role, msg.content)
    
    def _new_conv(self) -> bool:
        try:
            conv = self.conv_manager.create_conversation()
        except RuntimeError as e:
            self._show_error("新建失败", str(e))
            return False
        self.sidebar.add_conversation(conv)
        self._sync_messages()
        return True
    
    def _select_conv(self, conv_id: str):
        if self.conv_manager.set_current_conversation(conv_id) is None:
            # 已在其他窗口被删除，从列表中去掉
            self._load_conversations()
        self._sync_messages()
    
    def _delete_conv(self, conv_id: str):
        box = MessageBox("删除对话", "确定要删除这个对话吗？删除后无法恢复。", self.window())
        if not box.exec():
            return
        try:
            self.conv_manager.delete_conversation(conv_id)
        except OSError as e:
            self._show_error("删除失败", str(e))
        self._load_conversations()
        self._sync_messages()
    
    def _transfer_to_human(self):
        """转人工客服"""
        conv = self.conv_manager.current_conversation
        if not conv:
            InfoBar.warning(
                title="无法转接",
                content="请先创建或选择一个对话",
                parent=self,
                position=InfoBarPosition.TOP
            )
            return
        
        if not conv.messages:
            InfoBar.warning(
                title="无法转接",
                content="请至少发送一条消息后再转人工",
                parent=self,
                position=InfoBarPosition.TOP
            )
            return
        
        transferred = []
        
        def transfer(latest):
            if latest.transfer_to_human():
                transferred.append(True)
        
        try:
            conv = self.conv_manager.update_conversation(conv.id, transfer)
        except RuntimeError as e:
            self._show_error("转接失败", str(e))
            return
        
        self._sync_messages()
        self._load_conversations()
        if transferred:
            InfoBar.success(
                title="转接成功",
                content="已将对话转接至人工客服队列",
                parent=self,
                position=InfoBarPosition.TOP
            )
        elif conv:
            InfoBar.info(
                title="已转人工",
                content="该对话正在等待或接受人工服务，无需重复转接",
                parent=self,
                position=InfoBarPosition.TOP
            )
    
    def _send_message(self, text: str):
        """发送消息 - 标准RAG流程"""
        if self._sending:
            return
        
        try:
            if self.conv_manager.add_message("user", text) is None:
                # 还没有对话，或对话已在其他窗口被删除
                if not self._new_conv():
                    self.chat_area.input_edit.setText(text)
                    return
                self.conv_manager.add_message("user", text)
        except RuntimeError as e:
            self._show_error("发送失败", str(e))
            self.chat_area.input_edit.setText(text)
            return
        
        # 记录问题到统计
        try:
            StatisticsManager().record_question(text)
        except Exception:
            pass
        
        self._sync_messages()
        self._load_conversations()
        
        # 保存消息时已读到最新状态：人工服务中不调用AI
        conv = self.conv_manager.current_conversation
        if conv is None or conv.in_human_service:
            return
        conv_id = conv.id

        history = []
        for msg in conv.messages[:-1]:
            history.append({"role": msg.role, "content": msg.content})

        self._sending_conv_id = conv_id
        self._set_sending(True)
        self._sync_messages()

        self._chat_thread = QThread()
        self._chat_worker = ChatWorker(conv_id, text, history)
        self._chat_worker.moveToThread(self._chat_thread)

        self._chat_thread.started.connect(self._chat_worker.run)
        self._chat_worker.finished.connect(self._on_ai_finished)
        self._chat_worker.failed.connect(self._on_ai_failed)
        self._chat_worker.finished.connect(self._chat_thread.quit)
        self._chat_worker.failed.connect(self._chat_thread.quit)
        self._chat_thread.finished.connect(self._cleanup_chat_thread)

        self._chat_thread.start()
        track_thread(self._chat_thread, self._chat_worker)

    def _set_sending(self, sending: bool):
        self._sending = sending
        self.chat_area.input_edit.setEnabled(not sending)
        self.chat_area.send_btn.setEnabled(not sending)
        self.chat_area.input_edit.setPlaceholderText("正在生成回复..." if sending else "输入您的问题...")

    def _on_ai_finished(self, conv_id: str, response: str, confidence: float, rag_trace: dict = None):
        def add_reply(conv):
            # 生成期间人工客服已接入，就不再插入AI回复
            if conv.status != Conversation.STATUS_HUMAN_HANDLING:
                conv.add_message("assistant", response, confidence=confidence, rag_trace=rag_trace)
        
        self._sending_conv_id = None
        try:
            self.conv_manager.update_conversation(conv_id, add_reply)
        except RuntimeError as e:
            self._show_error("回复保存失败", str(e))
        self._sync_messages()
        self._load_conversations()

    def _on_ai_failed(self, message: str):
        self._sending_conv_id = None
        self._sync_messages()
        InfoBar.error(
            title="发送失败",
            content=message,
            parent=self,
            position=InfoBarPosition.TOP
        )

    def _cleanup_chat_thread(self):
        """清理聊天线程资源 - 确保正确释放内存"""
        if self._chat_worker is not None:
            try:
                self._chat_worker.cancel()  # 取消任务
                # 断开所有信号连接
                try:
                    self._chat_worker.finished.disconnect()
                except:
                    pass
                try:
                    self._chat_worker.failed.disconnect()
                except:
                    pass
                self._chat_worker.deleteLater()
            except:
                pass
            self._chat_worker = None
            
        if self._chat_thread is not None:
            try:
                if self._chat_thread.isRunning():
                    self._chat_thread.quit()
                    self._chat_thread.wait(1000)  # 等待最多1秒
                self._chat_thread.deleteLater()
            except:
                pass
            self._chat_thread = None

        # 旧线程清理完才允许再次发送，避免误取消新任务
        self._set_sending(False)

    def _poll_conversation(self):
        """当前对话在别处有变化时更新界面"""
        conv = self.conv_manager.current_conversation
        if conv is not None:
            self.conv_manager.refresh_conversation(conv.id)
        if self.conv_manager.current_conversation is not self._displayed_conv:
            self._sync_messages()
            self._load_conversations()
