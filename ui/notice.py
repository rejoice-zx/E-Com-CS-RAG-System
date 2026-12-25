# -*- coding: utf-8 -*-
"""
保存结果提示
"""

from qfluentwidgets import InfoBar, InfoBarPosition


def show_saved(parent, message: str, index_warning: str | None):
    """提示知识或商品已保存；向量索引没有同步更新时说明原因"""
    if index_warning:
        InfoBar.warning(
            title="已保存",
            content=f"{message}。{index_warning}",
            parent=parent,
            position=InfoBarPosition.TOP,
            duration=5000
        )
    else:
        InfoBar.success(title="保存成功", content=message, parent=parent, position=InfoBarPosition.TOP)
