# -*- coding: utf-8 -*-
"""
客服AI工作台界面 - 完善版（会话按对话分组显示）
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFrame,
    QScrollArea, QLabel
)
from PySide6.QtCore import Qt, Signal, QTimer, QFileSystemWatcher
import json
import os

from qfluentwidgets import (
    CardWidget, BodyLabel, TitleLabel, SubtitleLabel,
    PushButton, PrimaryPushButton, TransparentTogglePushButton,
    ComboBox, InfoBar, InfoBarPosition, FluentIcon,
    MessageBox
)

from core.shared_data import KnowledgeStore
from core.conversation import ConversationManager, Conversation
from ui.markdown_renderer import set_markdown

# 平均置信度低于此值的会话归为"低置信度"，与 RAG 追溯面板的分级一致
LOW_CONFIDENCE = 0.4


class ConversationSessionItem(CardWidget):
    """对话会话列表项 - 显示整个对话"""
    
    item_clicked = Signal(object)  # 重命名避免与CardWidget的clicked冲突
    delete_clicked = Signal(str)
    
    def __init__(self, conv_data: dict, parent=None):
        super().__init__(parent)
        self.conv_data = conv_data
        self.conv_id = conv_data.get("id", "")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(90)
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        
        # 顶部：状态 + 时间 + 删除按钮
        top = QHBoxLayout()
        
        status = conv_data.get("status", "进行中")
        status_colors = {
            "进行中": "#52c41a",
            "待处理": "#faad14", 
            "低置信度": "#ff4d4f",
            "转人工": "#722ed1",
            "已解决": "#1890ff"
        }
        status_label = BodyLabel(status)
        status_label.setStyleSheet(f"""
            background-color: {status_colors.get(status, '#999')};
            color: white;
            padding: 2px 8px;
            border-radius: 4px;
            font-size: 11px;
        """)
        top.addWidget(status_label)
        
        # 消息数量
        msg_count = len(conv_data.get("messages", []))
        count_label = BodyLabel(f"💬 {msg_count//2}轮对话")
        count_label.setStyleSheet("color: gray; font-size: 11px;")
        top.addWidget(count_label)
        
        top.addStretch()
        
        # 删除按钮（已解决时显示）
        if status == "已解决":
            self.delete_btn = BodyLabel("🗑️")
            self.delete_btn.setFixedSize(24, 24)
            self.delete_btn.setAlignment(Qt.AlignCenter)
            self.delete_btn.setCursor(Qt.PointingHandCursor)
            self.delete_btn.setStyleSheet("""
                QLabel {
                    color: #999;
                    font-size: 14px;
                }
                QLabel:hover {
                    color: #ff4d4f;
                }
            """)
            self.delete_btn.setToolTip("删除会话")
            self.delete_btn.mousePressEvent = lambda e: self.delete_clicked.emit(self.conv_id)
            top.addWidget(self.delete_btn)
        
        time_label = BodyLabel(conv_data.get("timestamp", ""))
        time_label.setStyleSheet("color: gray; font-size: 11px;")
        top.addWidget(time_label)
        
        layout.addLayout(top)
        
        # 对话标题/第一条消息预览
        title = conv_data.get("title", "新对话")
        title_text = title[:25] + "..." if len(title) > 25 else title
        title_label = BodyLabel(f"📋 {title_text}")
        title_label.setStyleSheet("font-weight: bold;")
        layout.addWidget(title_label)
        
        # 置信度
        confidence = conv_data.get("confidence", 0.8)
        conf_label = BodyLabel(f"平均置信度: {confidence:.0%}")
        conf_label.setStyleSheet("color: gray; font-size: 11px;")
        layout.addWidget(conf_label)
    
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.item_clicked.emit(self.conv_data)
        super().mousePressEvent(event)


class SessionListPanel(QFrame):
    """会话列表面板 - 按对话分组"""
    
    session_selected = Signal(object)
    sessions_reloaded = Signal()
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(300)
        self.setStyleSheet("SessionListPanel { background-color: transparent; border-right: 1px solid rgba(0,0,0,0.1); }")
        
        self.conv_manager = ConversationManager()
        self._fs_watcher = QFileSystemWatcher(self)
        self._refresh_debounce = QTimer(self)
        self._refresh_debounce.setSingleShot(True)
        self._refresh_debounce.timeout.connect(self.refresh)
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 16, 12, 16)
        layout.setSpacing(12)
        
        title = SubtitleLabel("📊 会话列表")
        layout.addWidget(title)
        
        self.filter_combo = ComboBox()
        self.filter_combo.addItems(["全部", "进行中", "低置信度", "待处理", "转人工", "已解决"])
        self.filter_combo.currentTextChanged.connect(self._filter_changed)
        layout.addWidget(self.filter_combo)
        
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { border: none; }")
        
        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(8)
        self.list_layout.addStretch()
        
        self.scroll.setWidget(self.list_container)
        layout.addWidget(self.scroll, 1)
        
        self._setup_fs_watch()
        self.refresh()

    def _setup_fs_watch(self):
        data_dir = self.conv_manager._get_data_dir()
        if data_dir and os.path.isdir(data_dir):
            self._fs_watcher.addPath(data_dir)
        self._reset_watch_files()
        self._fs_watcher.directoryChanged.connect(self._on_conversations_changed)
        self._fs_watcher.fileChanged.connect(self._on_conversations_changed)

    def _reset_watch_files(self):
        existing = set(self._fs_watcher.files())
        if existing:
            self._fs_watcher.removePaths(list(existing))

        data_dir = self.conv_manager._get_data_dir()
        if not data_dir or not os.path.isdir(data_dir):
            return

        for filename in os.listdir(data_dir):
            if filename.endswith(".json"):
                filepath = os.path.join(data_dir, filename)
                if os.path.isfile(filepath):
                    self._fs_watcher.addPath(filepath)

    def _on_conversations_changed(self, _path: str):
        self._refresh_debounce.start(120)
    
    def _load_sessions(self):
        """加载会话数据 - 从对话历史中获取"""
        self.session_data = []
        
        # 从对话管理器获取所有对话
        convs = self.conv_manager.get_all_conversations()
        
        legacy_statuses = self._load_legacy_statuses()
        for conv in convs:
            built = self._build_session_data(conv, legacy_statuses)
            if built:
                self.session_data.append(built)
        
        self._refresh_list()

    def _build_session_data(self, conv, legacy_statuses: dict):
        if not getattr(conv, "messages", None):
            return None

        confidence_scores = []
        for msg in conv.messages:
            if msg.role == "assistant" and hasattr(msg, "confidence") and msg.confidence is not None:
                confidence_scores.append(msg.confidence)

        if confidence_scores:
            confidence = sum(confidence_scores) / len(confidence_scores)
        else:
            confidence = 0.5

        if conv.status == Conversation.STATUS_PENDING_HUMAN:
            status = "待处理"
        elif conv.status == Conversation.STATUS_HUMAN_HANDLING:
            status = "转人工"
        elif conv.status in (Conversation.STATUS_HUMAN_CLOSED, Conversation.STATUS_RESOLVED):
            status = "已解决"
        elif legacy_statuses.get(conv.id) == "已解决":
            status = "已解决"
        elif confidence < LOW_CONFIDENCE:
            status = "低置信度"
        else:
            status = "进行中"

        return {
            "id": conv.id,
            "title": conv.title,
            "messages": [m.to_dict() for m in conv.messages],
            "timestamp": conv.updated_at,
            "confidence": confidence,
            "status": status,
            "feedback": conv.feedback,
        }
    
    def _load_legacy_statuses(self) -> dict:
        """读取旧版本保存在 session_status.json 里的状态，只用于兼容以前的"已解决"标记"""
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        status_file = os.path.join(base_dir, "data", "session_status.json")
        try:
            with open(status_file, 'r', encoding='utf-8') as f:
                statuses = json.load(f)
            return statuses if isinstance(statuses, dict) else {}
        except (OSError, ValueError):
            return {}
    
    def _filter_changed(self, _filter_text: str):
        self._refresh_list()
    
    def _refresh_list(self):
        filter_text = self.filter_combo.currentText()
        while self.list_layout.count() > 0:
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        
        for data in self.session_data:
            if filter_text == "全部" or data.get("status") == filter_text:
                item = ConversationSessionItem(data)
                item.item_clicked.connect(self._on_item_clicked)
                item.delete_clicked.connect(self._on_delete_clicked)
                self.list_layout.addWidget(item)
        
        self.list_layout.addStretch()
    
    def _on_item_clicked(self, conv_data: dict):
        self.session_selected.emit(conv_data)
    
    def _on_delete_clicked(self, conv_id: str):
        """删除会话"""
        w = MessageBox("确认删除", "确定要删除这个会话吗？\n\n客户窗口里的这段历史对话也会一起删除，且无法恢复。", self.window())
        if w.exec():
            try:
                self.conv_manager.delete_conversation(conv_id)
            except OSError as e:
                InfoBar.error(title="删除失败", content=str(e), parent=self, position=InfoBarPosition.TOP)
                return
            finally:
                self.refresh()
            InfoBar.success(
                title="删除成功",
                content="会话记录已删除",
                parent=self,
                position=InfoBarPosition.TOP
            )
    
    def refresh(self):
        """刷新列表"""
        self.conv_manager._load_conversations()
        self._reset_watch_files()
        self._load_sessions()
        self.sessions_reloaded.emit()

    def get_conv_data(self, conv_id: str) -> dict | None:
        """获取已加载的会话数据"""
        return next((data for data in self.session_data if data["id"] == conv_id), None)


class ConversationPanel(QFrame):
    """对话窗口面板 - 显示完整对话"""
    
    conversation_changed = Signal()
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.conv_manager = ConversationManager()
        self.current_conv = None
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        
        self.title = SubtitleLabel("💬 对话详情")
        layout.addWidget(self.title)
        
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { border: 1px solid rgba(0,0,0,0.1); border-radius: 8px; }")
        
        self.content = QWidget()
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(16, 16, 16, 16)
        self.content_layout.setSpacing(12)
        self.content_layout.addStretch()
        
        self.scroll.setWidget(self.content)
        layout.addWidget(self.scroll, 1)
        
        # 操作按钮
        btn_layout = QHBoxLayout()
        
        self.resolve_btn = PrimaryPushButton(FluentIcon.ACCEPT, "标记解决")
        self.resolve_btn.clicked.connect(self._mark_resolved)
        btn_layout.addWidget(self.resolve_btn)
        
        self.transfer_btn = PushButton(FluentIcon.PEOPLE, "转人工")
        self.transfer_btn.clicked.connect(self._transfer_to_human)
        btn_layout.addWidget(self.transfer_btn)
        
        btn_layout.addStretch()
        
        self.like_btn = TransparentTogglePushButton("👍")
        self.like_btn.setFixedSize(48, 40)
        self.like_btn.setToolTip("回答有帮助，再点一次取消")
        self.like_btn.clicked.connect(lambda: self._set_feedback("like"))
        btn_layout.addWidget(self.like_btn)
        
        self.dislike_btn = TransparentTogglePushButton("👎")
        self.dislike_btn.setFixedSize(48, 40)
        self.dislike_btn.setToolTip("回答需要改进，再点一次取消")
        self.dislike_btn.clicked.connect(lambda: self._set_feedback("dislike"))
        btn_layout.addWidget(self.dislike_btn)
        
        layout.addLayout(btn_layout)
        self._update_buttons()
    
    def _update_buttons(self):
        """按钮状态跟随当前会话"""
        has_conv = self.current_conv is not None
        status = self.current_conv.get("status") if has_conv else None
        feedback = self.current_conv.get("feedback") if has_conv else None
        self.resolve_btn.setEnabled(has_conv and status != "已解决")
        self.transfer_btn.setEnabled(has_conv and status not in ("待处理", "转人工"))
        self.like_btn.setEnabled(has_conv)
        self.dislike_btn.setEnabled(has_conv)
        self.like_btn.setChecked(feedback == "like")
        self.dislike_btn.setChecked(feedback == "dislike")
    
    def clear(self):
        """清空详情（会话被删除时）"""
        self.load_conversation(None)
    
    def load_conversation(self, conv_data: dict | None):
        """加载完整对话"""
        self.current_conv = conv_data
        self._update_buttons()
        conv_data = conv_data or {}
        
        while self.content_layout.count() > 0:
            item = self.content_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        
        self.title.setText(f"💬 {conv_data.get('title', '对话详情')}")
        
        messages = conv_data.get("messages", [])
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            
            card = CardWidget()
            if role == "user":
                card.setStyleSheet("CardWidget { background-color: #e6f7ff; border-radius: 8px; }")
                label_text = "👤 用户"
                label_color = "#1890ff"
            else:
                card.setStyleSheet("CardWidget { background-color: #f6ffed; border-radius: 8px; }")
                label_text = "🤖 AI客服"
                label_color = "#52c41a"
            
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(12, 10, 12, 10)
            
            role_label = BodyLabel(label_text)
            role_label.setStyleSheet(f"font-weight: bold; color: {label_color};")
            card_layout.addWidget(role_label)
            
            content_label = BodyLabel()
            if role == "user":
                content_label.setTextFormat(Qt.PlainText)
                content_label.setWordWrap(True)
                content_label.setText(content)
            else:
                set_markdown(content_label, content)
            card_layout.addWidget(content_label)
            
            self.content_layout.addWidget(card)
        
        self.content_layout.addStretch()
    
    def _update_current(self, change) -> bool:
        """读取最新的会话，修改后保存；会话已被删除时提示并返回 False"""
        if not self.current_conv:
            return False
        self.conv_manager._load_conversations()
        conv = self.conv_manager.get_conversation(self.current_conv.get("id"))
        if conv:
            change(conv)
            self.conv_manager._save_conversation(conv)
        else:
            InfoBar.warning(
                title="操作失败",
                content="该会话已不存在",
                parent=self,
                position=InfoBarPosition.TOP
            )
        self.conversation_changed.emit()
        return conv is not None
    
    def _mark_resolved(self):
        if self._update_current(lambda conv: conv.mark_resolved()):
            InfoBar.success(
                title="操作成功",
                content="已标记为解决",
                parent=self,
                position=InfoBarPosition.TOP
            )
    
    def _transfer_to_human(self):
        """转人工客服 - 实际转接功能"""
        def transfer(conv):
            conv.transfer_to_human()
            conv.add_message("assistant", "📞 该对话已转接至人工客服，请稍候...")
        
        if self._update_current(transfer):
            InfoBar.success(
                title="转接成功",
                content="已转接人工客服",
                parent=self,
                position=InfoBarPosition.TOP
            )
    
    def _set_feedback(self, feedback: str):
        """保存评价，重复点击则取消"""
        def change(conv):
            conv.feedback = None if conv.feedback == feedback else feedback
        
        self._update_current(change)


class RAGTracePanel(QFrame):
    """RAG追溯面板 - 支持选择查看每条用户消息的追溯"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(320)
        self.setStyleSheet("RAGTracePanel { background-color: transparent; border-left: 1px solid rgba(0,0,0,0.1); }")
        
        self.knowledge_store = KnowledgeStore()
        self.current_messages = []  # 存储当前对话的用户消息
        self._current_trace_data = None
        self._current_query = ""
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        
        title = SubtitleLabel("🔍 RAG 追溯")
        layout.addWidget(title)
        
        # 消息选择下拉框
        self.msg_selector = ComboBox()
        self.msg_selector.setPlaceholderText("选择要追溯的问题...")
        self.msg_selector.currentIndexChanged.connect(self._on_message_selected)
        layout.addWidget(self.msg_selector)
        
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { border: none; }")
        
        self.content = QWidget()
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(12)
        
        self.scroll.setWidget(self.content)
        layout.addWidget(self.scroll, 1)
        
        self.edit_kb_btn = PrimaryPushButton(FluentIcon.EDIT, "一键改知识")
        self.edit_kb_btn.clicked.connect(self._edit_knowledge)
        layout.addWidget(self.edit_kb_btn)
    
    def load_trace(self, conv_data: dict, index: int = 0):
        """加载对话的RAG追溯 - 填充消息选择器，并选中第 index 个问题"""
        self._clear_content()
        self.msg_selector.clear()
        self.current_messages = []
        self._current_trace_data = None
        self._current_query = ""
        
        messages = conv_data.get("messages", [])
        if not messages:
            self._add_section("📭 无数据", "该对话无消息记录")
            self.content_layout.addStretch()
            return

        parsed: list[dict] = []
        pending: dict | None = None
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            if role == "user":
                if pending:
                    parsed.append(pending)
                pending = {"query": msg.get("content", ""), "trace": None}
            elif role == "assistant":
                if pending and msg.get("rag_trace"):
                    pending["trace"] = msg.get("rag_trace")
                    parsed.append(pending)
                    pending = None

        if pending:
            parsed.append(pending)

        parsed = [p for p in parsed if (p.get("query") or "").strip()]
        if not parsed:
            self._add_section("📭 无数据", "该对话无可追溯的用户消息")
            self.content_layout.addStretch()
            return

        self.current_messages = parsed
        
        for i, item in enumerate(parsed):
            content = item.get("query", "")
            display_text = f"Q{i+1}: {content[:25]}..." if len(content) > 25 else f"Q{i+1}: {content}"
            self.msg_selector.addItem(display_text)
        
        index = index if 0 <= index < len(parsed) else 0
        self.msg_selector.setCurrentIndex(index)
        self._show_trace_for_query(parsed[index].get("query", ""), parsed[index].get("trace"))
    
    def _on_message_selected(self, index: int):
        """当选择消息改变时显示对应的追溯"""
        if 0 <= index < len(self.current_messages):
            item = self.current_messages[index]
            self._show_trace_for_query(item.get("query", ""), item.get("trace"))
    
    def _show_trace_for_query(self, query: str, trace: dict = None):
        """显示指定查询的RAG追溯"""
        self._clear_content()
        self._current_query = query or ""
        self._current_trace_data = trace
        
        if not query:
            self._add_section("📭 无数据", "查询内容为空")
            self.content_layout.addStretch()
            return

        trace_data = trace
        if not trace_data:
            self._add_section("📭 无追溯数据", "该消息未保存 rag_trace，无法保证追溯一致性")
            self.content_layout.addStretch()
            return

        if trace_data:
            # ① Query Rewrite
            raw_query = str(trace_data.get("query", query) or query)
            rewritten = str(trace_data.get("rewritten_query", "") or "")
            query_display = raw_query[:40] + "..." if len(raw_query) > 40 else raw_query
            rewrite_display = rewritten[:40] + "..." if len(rewritten) > 40 else rewritten
            self._add_section(
                "① Query Rewrite", 
                f"原始：{query_display}\n改写：{rewrite_display}"
            )
            
            # ② Retriever
            from core.config import Config
            config = Config()
            top_k = config.get("retrieval_top_k", 5)
            threshold = config.get("similarity_threshold", 0.4)
            
            retriever_text = f"TopK: {top_k}  相似度阈值: {threshold}\n检索方式: {trace_data.get('search_method', '')}\n\n"
            
            retrieved_items = trace_data.get("retrieved_items") or []
            if retrieved_items:
                for item in retrieved_items[:5]:
                    score = float(item.get("score", 0.0)) if isinstance(item, dict) else 0.0
                    score_color = "🟢" if score >= 0.7 else ("🟡" if score >= 0.4 else "🔴")
                    q = ""
                    if isinstance(item, dict):
                        q = str(item.get("question", ""))
                    question_preview = q[:20] + "..." if len(q) > 20 else q
                    retriever_text += f"{score_color} {score:.2f} {question_preview}\n"
            else:
                retriever_text += "⚠️ 未找到匹配的知识"
            
            self._add_section("② Retriever", retriever_text.strip())
            
            # ③ Context
            context_text = str(trace_data.get("context_text", "") or "")
            if context_text:
                context_preview = context_text[:150] + "..." if len(context_text) > 150 else context_text
                self._add_section("③ Context（注入的上下文）", context_preview, highlight=True)
            else:
                self._add_section("③ Context", "⚠️ 无命中片段，未注入上下文")
            
            # ④ 置信度评估
            confidence = float(trace_data.get("confidence", 0.0) or 0.0)
            if confidence >= 0.7:
                trigger = "✅ 高置信度 → 正常回复"
            elif confidence >= 0.4:
                trigger = "⚠️ 中置信度 → 建议补充信息"
            else:
                trigger = "🔴 低置信度 → 建议转人工"
            
            self._add_section("④ 置信度评估", f"置信度：{confidence:.0%}\n触发策略：{trigger}")
            
            # ⑤ 最终提示词（可折叠，默认关闭）
            final_prompt = str(trace_data.get("final_prompt", "") or "")
            if final_prompt:
                self._add_collapsible_section(
                    "⑤ Final Prompt（发送给LLM）", 
                    final_prompt,
                    collapsed=True
                )
            else:
                self._add_section("⑤ Final Prompt", "⚠️ 未生成提示词")
        else:
            self._add_section("📭 无追溯数据", "未执行RAG检索")
        
        self.content_layout.addStretch()
    
    def _clear_content(self):
        """清空内容区域"""
        while self.content_layout.count() > 0:
            item = self.content_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
    
    def _add_section(self, title: str, content: str, highlight: bool = False):
        card = CardWidget()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        
        title_label = BodyLabel(title)
        title_label.setStyleSheet("font-weight: bold; color: #1890ff;")
        layout.addWidget(title_label)
        
        content_label = BodyLabel(content)
        content_label.setWordWrap(True)
        if highlight:
            content_label.setStyleSheet("background-color: #fffbe6; padding: 8px; border-radius: 4px;")
        layout.addWidget(content_label)
        
        self.content_layout.addWidget(card)
    
    def _add_collapsible_section(self, title: str, content: str, collapsed: bool = True):
        """添加可折叠的区块"""
        card = CardWidget()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        
        # 标题行（可点击）
        header = QHBoxLayout()
        
        # 折叠图标
        arrow_label = BodyLabel("▶" if collapsed else "▼")
        arrow_label.setFixedWidth(20)
        header.addWidget(arrow_label)
        
        title_label = BodyLabel(title)
        title_label.setStyleSheet("font-weight: bold; color: #1890ff;")
        header.addWidget(title_label)
        header.addStretch()
        
        header_widget = QWidget()
        header_widget.setLayout(header)
        header_widget.setCursor(Qt.CursorShape.PointingHandCursor)
        layout.addWidget(header_widget)
        
        # 内容区域
        content_label = BodyLabel(content)
        content_label.setWordWrap(True)
        content_label.setStyleSheet("background-color: #f5f5f5; padding: 8px; border-radius: 4px;")
        content_label.setVisible(not collapsed)
        layout.addWidget(content_label)
        
        # 点击切换显示/隐藏
        def toggle_content():
            is_visible = content_label.isVisible()
            content_label.setVisible(not is_visible)
            arrow_label.setText("▼" if not is_visible else "▶")
        
        header_widget.mousePressEvent = lambda e: toggle_content()
        
        self.content_layout.addWidget(card)
    
    def _edit_knowledge(self):
        """一键编辑检索到的知识条目"""
        trace_data = self._current_trace_data
        if not isinstance(trace_data, dict):
            InfoBar.warning(
                title="无可编辑内容",
                content="请先选择一条用户消息进行RAG追溯",
                parent=self,
                position=InfoBarPosition.TOP
            )
            return

        retrieved_items = trace_data.get("retrieved_items") or []
        retrieved_items = [x for x in retrieved_items if isinstance(x, dict) and x.get("id")]
        if not retrieved_items:
            InfoBar.warning(
                title="无可编辑内容",
                content="该条追溯没有检索到可编辑的知识条目",
                parent=self,
                position=InfoBarPosition.TOP
            )
            return
        
        # 如果只有一条结果，直接编辑
        if len(retrieved_items) == 1:
            item_id = str(retrieved_items[0].get("id", "")).strip()
            item = self.knowledge_store.get_item_by_id(item_id)
            if not item:
                InfoBar.warning(
                    title="无法编辑",
                    content="对应知识条目不存在或已被删除",
                    parent=self,
                    position=InfoBarPosition.TOP
                )
                return
            self._open_edit_dialog(item)
            return
        
        # 多条结果，弹出选择对话框
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QListWidget, QListWidgetItem, QDialogButtonBox
        
        dialog = QDialog(self.window())
        dialog.setWindowTitle("选择要编辑的知识条目")
        dialog.setMinimumWidth(500)
        dialog.setMinimumHeight(300)
        
        layout = QVBoxLayout(dialog)
        
        hint = BodyLabel("检索到以下知识条目，请选择要编辑的：")
        layout.addWidget(hint)
        
        list_widget = QListWidget()
        list_widget.setStyleSheet("QListWidget::item { padding: 8px; }")
        
        for item in retrieved_items[:20]:
            item_id = str(item.get("id", "")).strip()
            score = float(item.get("score", 0.0) or 0.0)
            question = str(item.get("question", "") or "")
            question_preview = question[:50] + "..." if len(question) > 50 else question
            list_item = QListWidgetItem(f"[{score:.0%}] {question_preview}")
            list_item.setData(Qt.ItemDataRole.UserRole, item_id)
            list_widget.addItem(list_item)
        
        list_widget.setCurrentRow(0)
        layout.addWidget(list_widget)
        
        button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        button_box.accepted.connect(dialog.accept)
        button_box.rejected.connect(dialog.reject)
        layout.addWidget(button_box)
        
        if dialog.exec() == QDialog.Accepted:
            selected = list_widget.currentItem()
            if selected:
                item_id = selected.data(Qt.ItemDataRole.UserRole)
                item = self.knowledge_store.get_item_by_id(item_id)
                if not item:
                    InfoBar.warning(
                        title="无法编辑",
                        content="对应知识条目不存在或已被删除",
                        parent=self,
                        position=InfoBarPosition.TOP
                    )
                    return
                self._open_edit_dialog(item)
    
    def _open_edit_dialog(self, knowledge_item):
        """打开知识编辑对话框"""
        from ui.knowledge_interface import AddKnowledgeDialog
        
        dialog = AddKnowledgeDialog(self.window(), knowledge_item)
        result = dialog.exec()
        
        if result:
            data = dialog.get_data()
            try:
                ok = self.knowledge_store.update_item(
                    knowledge_item.id,
                    question=data["question"],
                    answer=data["answer"],
                    keywords=data["keywords"],
                    category=data["category"]
                )
                if not ok:
                    InfoBar.warning(
                        title="编辑失败",
                        content="对应知识条目已被删除",
                        parent=self,
                        position=InfoBarPosition.TOP
                    )
                    return
                index_error = getattr(self.knowledge_store, "last_vector_index_error", None)
                if isinstance(index_error, dict) and index_error.get("type") == "dimension_mismatch":
                    InfoBar.success(
                        title="编辑成功",
                        content="知识条目已更新（向量索引未更新）",
                        parent=self,
                        position=InfoBarPosition.TOP
                    )
                    InfoBar.warning(
                        title="需要重建索引",
                        content="检测到Embedding维度变化，请在知识库页面点击“重建向量索引”",
                        parent=self,
                        position=InfoBarPosition.TOP
                    )
                else:
                    InfoBar.success(
                        title="编辑成功",
                        content=f"知识条目已更新",
                        parent=self,
                        position=InfoBarPosition.TOP
                    )
                
                # 刷新当前追溯显示
                if self.current_messages and self.msg_selector.currentIndex() >= 0:
                    item = self.current_messages[self.msg_selector.currentIndex()]
                    query = item.get("query", "")
                    trace = item.get("trace")
                    if query:
                        self._show_trace_for_query(query, trace)
                        
            except Exception as e:
                InfoBar.error(
                    title="编辑失败",
                    content=str(e),
                    parent=self,
                    position=InfoBarPosition.TOP
                )


class WorkbenchInterface(QWidget):
    """客服AI工作台界面"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("workbench_interface")
        self._current_conv_id: str | None = None
        self._init_ui()
    
    def _init_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        
        self.session_panel = SessionListPanel()
        self.session_panel.session_selected.connect(self._on_session_selected)
        self.session_panel.sessions_reloaded.connect(self._on_sessions_reloaded)
        layout.addWidget(self.session_panel)
        
        self.conv_panel = ConversationPanel()
        self.conv_panel.conversation_changed.connect(self.session_panel.refresh)
        layout.addWidget(self.conv_panel, 1)
        
        self.trace_panel = RAGTracePanel()
        layout.addWidget(self.trace_panel)
    
    def _on_session_selected(self, conv_data: dict):
        self._current_conv_id = conv_data.get("id")
        self.conv_panel.load_conversation(conv_data)
        self.trace_panel.load_trace(conv_data)
    
    def _on_sessions_reloaded(self):
        if not self._current_conv_id:
            return
        latest = self.session_panel.get_conv_data(self._current_conv_id)
        if not latest:
            self._current_conv_id = None
            self.conv_panel.clear()
            self.trace_panel.load_trace({})
            return
        if latest == self.conv_panel.current_conv:
            # 内容没变就不重建，避免打断正在查看的位置
            self.conv_panel._update_buttons()
            return
        self.conv_panel.load_conversation(latest)
        self.trace_panel.load_trace(latest, self.trace_panel.msg_selector.currentIndex())
    
    def showEvent(self, event):
        """显示时刷新数据"""
        super().showEvent(event)
        self.session_panel.refresh()
