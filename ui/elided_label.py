# -*- coding: utf-8 -*-
"""
单行省略标签
"""

from PySide6.QtWidgets import QSizePolicy
from PySide6.QtCore import Qt

from qfluentwidgets import BodyLabel


class ElidedLabel(BodyLabel):
    """单行文字，超出宽度时末尾显示省略号，悬停可看全文；不会撑宽父布局"""
    
    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self._full_text = " ".join(text.split())
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(self._full_text)
    
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.ensurePolished()  # 先应用样式表中的字体再计算宽度
        shown = self.fontMetrics().elidedText(self._full_text, Qt.ElideRight, self.width())
        self.setText(shown)
        self.setToolTip(self._full_text if shown != self._full_text else "")
