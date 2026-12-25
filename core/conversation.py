# -*- coding: utf-8 -*-
"""
对话管理模块
"""

import os
import json
import uuid
import logging
from datetime import datetime
from typing import Callable, List, Dict, Optional, Tuple

from core.file_lock import FileLock, atomic_write_json, quarantine_file, remove_file

logger = logging.getLogger(__name__)


class Message:
    """消息类"""
    
    def __init__(self, role: str, content: str, timestamp: str = None, confidence: float = None, rag_trace: dict = None):
        self.role = role  # "user" 或 "assistant"
        self.content = content
        self.timestamp = timestamp or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.confidence = confidence  # RAG置信度（仅assistant消息有）
        self.rag_trace = rag_trace
    
    def to_dict(self) -> dict:
        result = {
            "role": self.role,
            "content": self.content,
            "timestamp": self.timestamp
        }
        if self.confidence is not None:
            result["confidence"] = self.confidence
        if self.rag_trace is not None:
            result["rag_trace"] = self.rag_trace
        return result
    
    @classmethod
    def from_dict(cls, data: dict) -> "Message":
        return cls(
            role=data["role"],
            content=data["content"],
            timestamp=data.get("timestamp"),
            confidence=data.get("confidence"),
            rag_trace=data.get("rag_trace")
        )


HUMAN_REPLY_PREFIX = "[人工客服] "


def split_human_reply(content: str) -> Tuple[bool, str]:
    """判断是否人工客服的回复，返回 (是否人工回复, 去掉前缀的内容)"""
    if content.startswith(HUMAN_REPLY_PREFIX):
        return True, content[len(HUMAN_REPLY_PREFIX):]
    return False, content


class Conversation:
    """对话类"""
    
    # 对话状态常量
    STATUS_NORMAL = "normal"  # 正常AI对话
    STATUS_PENDING_HUMAN = "pending_human"  # 等待人工接入
    STATUS_HUMAN_HANDLING = "human_handling"  # 人工处理中
    STATUS_HUMAN_CLOSED = "human_closed"  # 人工处理完成
    STATUS_RESOLVED = "resolved"  # 已在工作台标记解决
    
    def __init__(self, conv_id: str = None, title: str = "新对话", messages: List[Message] = None):
        self.id = conv_id or str(uuid.uuid4())
        self.title = title
        self.messages = messages or []
        self.created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.updated_at = self.created_at
        self.status = self.STATUS_NORMAL  # 对话状态
        self.human_agent_id = None  # 处理的人工客服ID
        self.feedback = None  # 工作台评价："like"、"dislike" 或 None
    
    def add_message(self, role: str, content: str, confidence: float = None, rag_trace: dict = None) -> Message:
        """添加消息"""
        message = Message(role, content, confidence=confidence, rag_trace=rag_trace)
        self.messages.append(message)
        self.updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 客户在问题解决后继续提问，会话重新变为进行中
        if role == "user" and self.status in (self.STATUS_RESOLVED, self.STATUS_HUMAN_CLOSED):
            self.back_to_ai()
        # 自动更新标题（取第一条用户消息的前20个字符）
        if role == "user" and self.title == "新对话":
            self.title = content[:20] + ("..." if len(content) > 20 else "")
        return message
    
    @property
    def in_human_service(self) -> bool:
        """是否已转人工（等待接入或处理中）"""
        return self.status in (self.STATUS_PENDING_HUMAN, self.STATUS_HUMAN_HANDLING)
    
    def transfer_to_human(self) -> bool:
        """转人工客服；已在等待或处理中时不改变状态，返回 False"""
        if self.in_human_service:
            return False
        self.status = self.STATUS_PENDING_HUMAN
        self.add_message("assistant", "📞 您的对话已转接至人工客服，请稍候...")
        return True
    
    def accept_by_human(self, agent_id: str = "human_agent"):
        """人工客服接入"""
        self.status = self.STATUS_HUMAN_HANDLING
        self.human_agent_id = agent_id
        self.updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    def close_human_service(self):
        """关闭人工服务"""
        self.status = self.STATUS_HUMAN_CLOSED
        self.add_message("assistant", "📞 人工服务已结束，感谢您的咨询。如还有问题，可以继续提问。")
    
    def mark_resolved(self):
        """标记为已解决；人工服务中的对话同时结束人工服务"""
        if self.in_human_service:
            self.close_human_service()
            return
        self.status = self.STATUS_RESOLVED
        self.updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    def back_to_ai(self):
        """返回AI对话"""
        self.status = self.STATUS_NORMAL
        self.human_agent_id = None
        self.updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "messages": [msg.to_dict() for msg in self.messages],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "status": self.status,
            "human_agent_id": self.human_agent_id,
            "feedback": self.feedback
        }
    
    @classmethod
    def from_dict(cls, data: dict) -> "Conversation":
        conv = cls(
            conv_id=data["id"],
            title=data["title"],
            messages=[Message.from_dict(m) for m in data.get("messages", [])]
        )
        conv.created_at = data.get("created_at", conv.created_at)
        conv.updated_at = data.get("updated_at", conv.updated_at)
        conv.status = data.get("status", cls.STATUS_NORMAL)
        conv.human_agent_id = data.get("human_agent_id")
        conv.feedback = data.get("feedback")
        return conv


class ConversationManager:
    """对话管理器

    每个对话一个文件。客户窗口和管理后台可能是两个进程，因此所有修改都通过
    update_conversation 完成：先读取文件里的最新内容，再修改并写回。
    """
    
    _instance = None
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init_manager()
        return cls._instance
    
    def _init_manager(self):
        """初始化管理器"""
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.data_dir = os.path.join(base_dir, "data", "conversations")
        os.makedirs(self.data_dir, exist_ok=True)
        self.conversations: Dict[str, Conversation] = {}
        self.current_conversation: Optional[Conversation] = None
        # 对话ID -> 已加载文件的 (修改时间, 大小)，没变化的文件不重复读取
        self._signatures: Dict[str, Tuple[int, int]] = {}
        self.load_conversations()
    
    def _get_filepath(self, conv_id: str) -> str:
        return os.path.join(self.data_dir, f"{conv_id}.json")
    
    def _store(self, conv: Conversation, signature: Tuple[int, int]):
        """更新内存中的对话"""
        self.conversations[conv.id] = conv
        self._signatures[conv.id] = signature
        if self.current_conversation and self.current_conversation.id == conv.id:
            self.current_conversation = conv
    
    def _forget(self, conv_id: str):
        """从内存中移除对话"""
        self.conversations.pop(conv_id, None)
        self._signatures.pop(conv_id, None)
        if self.current_conversation and self.current_conversation.id == conv_id:
            self.current_conversation = None
    
    def load_conversations(self) -> None:
        """加载全部对话，只读取新增或有变化的文件"""
        found = set()
        with os.scandir(self.data_dir) as entries:
            for entry in entries:
                if entry.name.endswith(".json"):
                    conv_id = entry.name[:-5]
                    found.add(conv_id)
                    self.refresh_conversation(conv_id)
        
        for conv_id in set(self.conversations) - found:
            self._forget(conv_id)
    
    def refresh_conversation(self, conv_id: str) -> Optional[Conversation]:
        """文件有变化时重新读取单个对话；对话已被删除时返回 None"""
        filepath = self._get_filepath(conv_id)
        try:
            signature = self._get_signature(filepath)
            if signature != self._signatures.get(conv_id):
                self._store(self._read_file(conv_id), signature)
        except FileNotFoundError:
            self._forget(conv_id)
        except OSError:
            logger.warning("读取对话失败: %s", filepath)
        except (ValueError, KeyError, TypeError, AttributeError):
            # JSON 损坏或缺少必要字段
            logger.exception("对话文件已损坏")
            quarantine_file(filepath)
            self._forget(conv_id)
        return self.conversations.get(conv_id)
    
    @staticmethod
    def _get_signature(filepath: str) -> Tuple[int, int]:
        stat = os.stat(filepath)
        return stat.st_mtime_ns, stat.st_size
    
    def _read_file(self, conv_id: str) -> Conversation:
        with open(self._get_filepath(conv_id), 'r', encoding='utf-8') as f:
            conv = Conversation.from_dict(json.load(f))
        conv.id = conv_id
        return conv
    
    def update_conversation(self, conv_id: str, change: Callable[[Conversation], None]) -> Optional[Conversation]:
        """修改对话并保存
        
        Args:
            conv_id: 对话ID
            change: 修改函数，参数是文件中最新的对话
        
        Returns:
            修改后的对话，对话已被删除时返回 None
        
        Raises:
            RuntimeError: 保存失败，内存和文件都保持原样
        """
        filepath = self._get_filepath(conv_id)
        try:
            with FileLock(filepath, timeout=5.0):
                conv = self._read_file(conv_id)
                change(conv)
                atomic_write_json(filepath, conv.to_dict())
                self._store(conv, self._get_signature(filepath))
                return conv
        except FileNotFoundError:
            self._forget(conv_id)
            return None
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            logger.exception("保存对话失败")
            raise RuntimeError("对话保存失败，请稍后重试") from e
    
    def create_conversation(self) -> Conversation:
        """创建新对话"""
        conv = Conversation()
        filepath = self._get_filepath(conv.id)
        try:
            atomic_write_json(filepath, conv.to_dict())
            self._store(conv, self._get_signature(filepath))
        except OSError as e:
            logger.exception("创建对话失败")
            raise RuntimeError("对话保存失败，请稍后重试") from e
        self.current_conversation = conv
        return conv
    
    def get_conversation(self, conv_id: str) -> Optional[Conversation]:
        """获取对话"""
        return self.conversations.get(conv_id)
    
    def delete_conversation(self, conv_id: str) -> None:
        """删除对话，文件无法删除时抛出 OSError"""
        filepath = self._get_filepath(conv_id)
        # 与 update_conversation 使用同一把锁，避免删除后又被正在进行的保存写回来
        with FileLock(filepath, timeout=5.0):
            remove_file(filepath)
        self._forget(conv_id)
        self._cleanup_session_status(conv_id)
    
    def _cleanup_session_status(self, conv_id: str):
        """清理session_status.json中的记录"""
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        status_file = os.path.join(base_dir, "data", "session_status.json")
        if os.path.exists(status_file):
            try:
                with open(status_file, 'r', encoding='utf-8') as f:
                    statuses = json.load(f)
                if conv_id in statuses:
                    del statuses[conv_id]
                    atomic_write_json(status_file, statuses)
            except Exception as e:
                logger.exception("清理会话状态失败")
    
    def get_all_conversations(self) -> List[Conversation]:
        """获取所有对话，按更新时间倒序"""
        return sorted(
            self.conversations.values(),
            key=lambda x: x.updated_at,
            reverse=True
        )
    
    def get_conversation_count(self) -> int:
        """获取对话总数"""
        return len(self.conversations)
    
    def set_current_conversation(self, conv_id: str) -> Optional[Conversation]:
        """设置当前对话，对话已被删除时返回 None 且不切换"""
        conv = self.refresh_conversation(conv_id)
        if conv:
            self.current_conversation = conv
        return conv
    
    def add_message(self, role: str, content: str, confidence: float = None, rag_trace: dict = None) -> Optional[Message]:
        """向当前对话添加消息
        
        没有当前对话，或对话已被其他窗口删除时返回 None；保存失败抛出 RuntimeError。
        """
        if not self.current_conversation:
            return None
        conv = self.update_conversation(
            self.current_conversation.id,
            lambda c: c.add_message(role, content, confidence, rag_trace=rag_trace)
        )
        if not conv:
            return None
        if role == "user":
            # 清掉旧版本留下的"已解决"标记
            self._cleanup_session_status(conv.id)
        return conv.messages[-1]
