# -*- coding: utf-8 -*-
"""
简易 Markdown 渲染 - 聊天窗口、AI 工作台、人工客服共用
"""

import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

_CODE_FONT = "font-family: Consolas, Monaco, monospace; font-size: 13px;"
_HEADING_SIZES = {1: 16, 2: 15, 3: 14}
_LIST_ITEM = re.compile(r'^(\s*)(?:([-*+•])|(\d+)[.)])\s+(.+)$')
_TABLE_SEPARATOR = re.compile(r'^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$')


class MarkdownRenderer:
    """将 Markdown 转换为 QLabel 能显示的 HTML"""
    
    @staticmethod
    def render(text: str) -> str:
        """将 Markdown 文本转换为 HTML"""
        if not text:
            return ""
        
        lines = text.replace("\r\n", "\n").split("\n")
        # 每个元素为 (类型, HTML)，类型：line 普通行 / item 列表项 / block 块级元素 / blank 空行
        parts = []
        i = 0
        while i < len(lines):
            line = lines[i]
            stripped = line.strip()
            
            if stripped.startswith("```"):
                code = []
                i += 1
                while i < len(lines) and not lines[i].strip().startswith("```"):
                    code.append(lines[i])
                    i += 1
                i += 1
                parts.append(("block", (
                    f'<pre style="background-color: #f5f5f5; margin: 6px 0; white-space: pre-wrap; {_CODE_FONT}">'
                    f'{_escape(chr(10).join(code))}</pre>'
                )))
                continue
            
            if "|" in line and i + 1 < len(lines) and "|" in lines[i + 1] and _TABLE_SEPARATOR.match(lines[i + 1]):
                rows = [_split_row(line)]
                i += 2
                while i < len(lines) and "|" in lines[i]:
                    rows.append(_split_row(lines[i]))
                    i += 1
                parts.append(("block", _render_table(rows)))
                continue
            
            i += 1
            heading = re.match(r'^(#{1,6})\s+(.+?)\s*#*$', stripped)
            item = _LIST_ITEM.match(line)
            if not stripped:
                parts.append(("blank", ""))
            elif heading:
                size = _HEADING_SIZES.get(len(heading.group(1)), 14)
                parts.append(("block", (
                    f'<div style="font-weight: bold; font-size: {size}px; margin: 6px 0;">'
                    f'{_inline(heading.group(2))}</div>'
                )))
            elif re.match(r'^(-{3,}|\*{3,}|_{3,})$', stripped):
                parts.append(("block", "<hr>"))
            elif item:
                indent = "&nbsp;" * (len(item.group(1).expandtabs(4)) * 2)
                marker = f"{item.group(3)}." if item.group(3) else "•"
                parts.append(("item", f"{indent}{marker} {_inline(item.group(4))}"))
            else:
                # 保留行首缩进，知识库里的规格参数依赖它对齐
                indent = "&nbsp;" * (len(line) - len(line.lstrip()))
                parts.append(("line", indent + _inline(stripped)))
        
        return _join(parts)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _inline(text: str) -> str:
    """处理行内语法：代码、链接、粗体、斜体"""
    saved = []
    
    def keep(html: str) -> str:
        # 代码和链接先换成占位符，避免其中的 * 和 _ 被当成格式
        saved.append(html)
        return f"\x00{len(saved) - 1}\x00"
    
    text = _escape(text.replace("\x00", ""))
    text = re.sub(
        r'`([^`]+)`',
        lambda m: keep(f'<code style="background-color: #f0f0f0; {_CODE_FONT}">{m.group(1)}</code>'),
        text
    )
    text = re.sub(
        r'\[([^\]]+)\]\(((?:https?://|mailto:)[^)\s]+)\)',
        lambda m: keep(f'<a href="{m.group(2)}" style="color: #1976d2;">{m.group(1)}</a>'),
        text
    )
    
    text = re.sub(r'\*\*(?!\s)(.+?)(?<!\s)\*\*', r'<b>\1</b>', text)
    text = re.sub(r'(?<!\w)__(?!\s)(.+?)(?<!\s)__(?!\w)', r'<b>\1</b>', text)
    # 单词或数字内部的 * 和 _ 不算格式，例如 my_file_name、2*3*4
    text = re.sub(r'(?<![A-Za-z0-9*])\*(?![\s*])(.+?)(?<![\s*])\*(?![A-Za-z0-9*])', r'<i>\1</i>', text)
    text = re.sub(r'(?<!\w)_(?![\s_])(.+?)(?<![\s_])_(?!\w)', r'<i>\1</i>', text)
    
    # 链接文字里可能还有代码占位符，因此倒序还原
    for index in range(len(saved) - 1, -1, -1):
        text = text.replace(f"\x00{index}\x00", saved[index])
    return text


def _split_row(line: str) -> list:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [cell.strip() for cell in line.split("|")]


def _render_table(rows: list) -> str:
    columns = len(rows[0])
    html = ['<table border="1" cellspacing="0" cellpadding="6" '
            'style="border-collapse: collapse; border-color: #d0d7de; margin: 6px 0;">']
    for index, row in enumerate(rows):
        tag = "th" if index == 0 else "td"
        style = ' style="background-color: #f5f5f5;"' if index == 0 else ""
        cells = (row + [""] * columns)[:columns]
        html.append("<tr>" + "".join(f"<{tag}{style}>{_inline(cell)}</{tag}>" for cell in cells) + "</tr>")
    html.append("</table>")
    return "".join(html)


def _join(parts: list) -> str:
    """拼接各行：连续空行合并为一个，列表项之间和块级元素旁边不留空行"""
    html = []
    previous = None
    blank = False
    for kind, content in parts:
        if kind == "blank":
            blank = previous is not None
            continue
        if previous is not None and "block" not in (previous, kind):
            html.append("<br><br>" if blank and not (previous == kind == "item") else "<br>")
        html.append(content)
        previous = kind
        blank = False
    return "".join(html)


def set_markdown(label: QLabel, text: str):
    """在 QLabel 上显示 Markdown 内容"""
    label.setWordWrap(True)
    label.setTextFormat(Qt.RichText)
    label.setOpenExternalLinks(True)
    label.setText(MarkdownRenderer.render(text))
