# -*- coding: utf-8 -*-
"""
用户管理界面 - 管理员专用
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QHeaderView, QAbstractItemView
)
from PySide6.QtCore import QTimer
from qfluentwidgets import (
    CardWidget, TitleLabel, SubtitleLabel,
    PrimaryPushButton, PushButton, LineEdit, ComboBox,
    InfoBar, InfoBarPosition, FluentIcon, MessageBox
)

from core.permissions import PermissionManager, get_permission_manager
from ui.login_dialog import AccountError, AuthManager


class UserInterface(QWidget):
    """用户管理界面"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("userInterface")
        self._auth = AuthManager()
        self._shown_pending = None  # 表格里正在显示的申请
        
        self._init_ui()
        self._load_data()
        
        # 定时刷新待审核列表
        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self._load_pending)
        self._refresh_timer.start(5000)  # 每5秒刷新
    
    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(20)
        
        # 标题
        title = TitleLabel("👥 用户管理")
        layout.addWidget(title)
        
        # 待审核注册申请区域
        pending_card = CardWidget()
        pending_layout = QVBoxLayout(pending_card)
        pending_layout.setContentsMargins(16, 16, 16, 16)
        
        pending_title = SubtitleLabel("📋 待审核注册申请")
        pending_layout.addWidget(pending_title)
        
        self.pending_table = QTableWidget()
        self.pending_table.setColumnCount(4)
        self.pending_table.setHorizontalHeaderLabels(["用户名", "申请角色", "申请时间", "操作"])
        self.pending_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.pending_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.pending_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.pending_table.setMaximumHeight(200)
        self.pending_table.verticalHeader().setDefaultSectionSize(42)  # 设置行高
        self.pending_table.verticalHeader().hide()
        pending_layout.addWidget(self.pending_table)
        
        layout.addWidget(pending_card)
        
        # 用户列表区域
        users_card = CardWidget()
        users_layout = QVBoxLayout(users_card)
        users_layout.setContentsMargins(16, 16, 16, 16)
        
        users_header = QHBoxLayout()
        users_title = SubtitleLabel("📝 用户列表")
        users_header.addWidget(users_title)
        users_header.addStretch()
        
        self.refresh_btn = PushButton("刷新")
        self.refresh_btn.setIcon(FluentIcon.SYNC)
        self.refresh_btn.clicked.connect(self._load_data)
        users_header.addWidget(self.refresh_btn)
        
        users_layout.addLayout(users_header)
        
        self.users_table = QTableWidget()
        self.users_table.setColumnCount(5)
        self.users_table.setHorizontalHeaderLabels(["用户名", "显示名称", "角色", "状态", "操作"])
        self.users_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.users_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.users_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.users_table.verticalHeader().setDefaultSectionSize(42)  # 设置行高
        self.users_table.verticalHeader().hide()
        users_layout.addWidget(self.users_table)
        
        layout.addWidget(users_card)
        
        # 添加用户区域
        add_card = CardWidget()
        add_layout = QVBoxLayout(add_card)
        add_layout.setContentsMargins(16, 16, 16, 16)
        
        add_title = SubtitleLabel("➕ 添加新用户")
        add_layout.addWidget(add_title)
        
        form_layout = QHBoxLayout()
        
        self.new_username = LineEdit()
        self.new_username.setPlaceholderText("用户名")
        self.new_username.setFixedWidth(150)
        form_layout.addWidget(self.new_username)
        
        self.new_password = LineEdit()
        self.new_password.setPlaceholderText("密码")
        self.new_password.setEchoMode(LineEdit.Password)
        self.new_password.setFixedWidth(150)
        form_layout.addWidget(self.new_password)
        
        self.new_role = ComboBox()
        self.new_role.addItems(["客服", "管理员"])
        self.new_role.setFixedWidth(100)
        form_layout.addWidget(self.new_role)
        
        self.add_btn = PrimaryPushButton("添加用户")
        self.add_btn.clicked.connect(self._add_user)
        form_layout.addWidget(self.add_btn)
        
        form_layout.addStretch()
        add_layout.addLayout(form_layout)
        
        layout.addWidget(add_card)
    
    def _load_data(self):
        self._load_users()
        self._load_pending()
    
    @staticmethod
    def _make_actions(*buttons) -> QWidget:
        """把操作按钮放进一个单元格，居中显示"""
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addStretch()
        for text, button_class, handler in buttons:
            button = button_class(text)
            button.setFixedSize(60, 30)
            button.clicked.connect(handler)
            layout.addWidget(button)
        layout.addStretch()
        return widget
    
    def _load_users(self):
        """加载用户列表"""
        try:
            users = self._auth.get_users()
        except AccountError as e:
            self._show_error(e)
            return
        
        self.users_table.setRowCount(0)
        for row, (username, data) in enumerate(users.items()):
            self.users_table.insertRow(row)
            active = data.get("is_active", True)
            texts = [
                username,
                data.get("name", username),
                PermissionManager.get_role_display_name(data.get("role", "cs")),
                "启用" if active else "已禁用",
            ]
            for column, text in enumerate(texts):
                self.users_table.setItem(row, column, QTableWidgetItem(text))
            
            self.users_table.setCellWidget(row, 4, self._make_actions(
                ("禁用" if active else "启用", PushButton,
                 lambda _=False, u=username, a=active: self._set_active(u, not a)),
                ("删除", PushButton, lambda _=False, u=username: self._delete_user(u)),
            ))
    
    def _load_pending(self):
        """加载待审核申请"""
        try:
            pending = self._auth.get_pending()
        except AccountError:
            # 每 5 秒会重新读取，不反复弹提示
            return
        
        # 没有变化时不重建表格，避免正要点击的按钮被换掉
        if pending == self._shown_pending:
            return
        self._shown_pending = pending
        
        self.pending_table.setRowCount(0)
        for row, (username, data) in enumerate(pending.items()):
            self.pending_table.insertRow(row)
            texts = [
                username,
                PermissionManager.get_role_display_name(data.get("role", "cs")),
                data.get("apply_time", ""),
            ]
            for column, text in enumerate(texts):
                self.pending_table.setItem(row, column, QTableWidgetItem(text))
            
            self.pending_table.setCellWidget(row, 3, self._make_actions(
                ("批准", PrimaryPushButton, lambda _=False, u=username: self._approve_registration(u)),
                ("拒绝", PushButton, lambda _=False, u=username: self._reject_registration(u)),
            ))
    
    def _show_error(self, error: Exception):
        InfoBar.error(title="操作失败", content=str(error), parent=self, position=InfoBarPosition.TOP)
    
    def _run(self, action, success_message: str) -> bool:
        """执行账号操作，提示结果并刷新列表"""
        try:
            action()
        except (AccountError, RuntimeError) as e:
            self._show_error(e)
            self._load_data()
            return False
        InfoBar.success(title="成功", content=success_message, parent=self, position=InfoBarPosition.TOP)
        self._load_data()
        return True
    
    @staticmethod
    def _current_username() -> str:
        user = get_permission_manager().get_current_user()
        return user.username if user else ""
    
    def _add_user(self):
        """添加新用户"""
        username = self.new_username.text().strip()
        password = self.new_password.text()
        role = "admin" if self.new_role.currentText() == "管理员" else "cs"
        
        if self._run(lambda: self._auth.add_user(username, password, role), f"用户 {username} 添加成功"):
            self.new_username.clear()
            self.new_password.clear()
    
    def _set_active(self, username: str, active: bool):
        """启用或禁用用户"""
        self._run(
            lambda: self._auth.set_user_active(username, active, self._current_username()),
            f"用户 {username} 已{'启用' if active else '禁用，下次登录起生效'}"
        )
    
    def _delete_user(self, username: str):
        """删除用户"""
        box = MessageBox("确认删除", f"确定要删除用户 {username} 吗？", self.window())
        if box.exec():
            self._run(
                lambda: self._auth.delete_user(username, self._current_username()),
                f"用户 {username} 已删除"
            )
    
    def _approve_registration(self, username: str):
        """批准注册申请"""
        self._run(lambda: self._auth.approve_registration(username), f"已批准用户 {username} 的注册申请")
    
    def _reject_registration(self, username: str):
        """拒绝注册申请"""
        self._run(lambda: self._auth.reject_registration(username), f"已拒绝用户 {username} 的注册申请")
