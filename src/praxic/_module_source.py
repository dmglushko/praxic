"""Small editor for the UTF-8 entry point and declared helper files."""

from __future__ import annotations

import io
import keyword
import tokenize
from collections import defaultdict

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import (
    QColor, QFontDatabase, QKeySequence, QPainter, QShortcut, QSyntaxHighlighter,
    QTextCharFormat, QTextCursor,
)
from PySide6.QtWidgets import QLineEdit, QMessageBox, QPlainTextEdit, QWidget

from ._studio_style import ACCENT, AMBER, BLUE, MUTED, PANEL
from ._studio_widgets import button, layout, text
from ._workflow_forms import Form
from .module_source import ModuleSource


class _Python(QSyntaxHighlighter):
    """Use Python's tokenizer for display only. Incomplete code stays editable."""

    def __init__(self, editor):
        super().__init__(editor.document())
        self.rows = {}

    def refresh(self, source):
        rows = defaultdict(list)
        if len(source) < 160_000:
            # Python counts Unicode characters. Qt counts UTF-16 code units.
            lines = source.split("\n")
            try:
                for kind, token, (first, start), (last, end), _ in tokenize.generate_tokens(io.StringIO(source).readline):
                    if kind == tokenize.NAME and keyword.iskeyword(token):
                        color = BLUE
                    else:
                        color = {tokenize.COMMENT: MUTED, tokenize.STRING: ACCENT, tokenize.NUMBER: AMBER}.get(kind)
                    if not color:
                        continue
                    for number in range(first - 1, min(last, len(lines))):
                        line = lines[number]
                        left = start if number == first - 1 else 0
                        right = end if number == last - 1 else len(line)
                        if not line.isascii():
                            left = len(line[:left].encode("utf-16-le")) // 2
                            right = len(line[:right].encode("utf-16-le")) // 2
                        rows[number].append((left, right - left, color))
            except (tokenize.TokenError, SyntaxError):
                pass
        self.rows = rows
        self.rehighlight()

    def highlightBlock(self, _block):
        for start, count, color in self.rows.get(self.currentBlock().blockNumber(), ()):
            style = QTextCharFormat()
            style.setForeground(QColor(color))
            self.setFormat(start, count, style)


class _Gutter(QWidget):
    def paintEvent(self, _):
        editor = self.parentWidget()
        block = editor.firstVisibleBlock()
        top = round(editor.blockBoundingGeometry(block).translated(editor.contentOffset()).top())
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), QColor(PANEL))
            while block.isValid() and top <= self.height():
                height = round(editor.blockBoundingRect(block).height())
                selected = editor.textCursor().blockNumber() == block.blockNumber()
                painter.setPen(QColor(ACCENT if selected else MUTED))
                painter.drawText(QRect(0, top, self.width() - 9, editor.fontMetrics().height()),
                                 Qt.AlignmentFlag.AlignRight, str(block.blockNumber() + 1))
                top += height
                block = block.next()


class _Editor(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("Source code")
        self.setObjectName("code")
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setPixelSize(14)
        self.setFont(font)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setTabStopDistance(4 * self.fontMetrics().horizontalAdvance(" "))
        self.gutter = _Gutter(self)
        self.gutter.setFont(self.font())
        self.blockCountChanged.connect(self._layout)
        self.updateRequest.connect(lambda *_: self.gutter.update())
        self.cursorPositionChanged.connect(self.gutter.update)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout()

    def _layout(self):
        width = 17 + self.fontMetrics().horizontalAdvance("9") * max(3, len(str(self.blockCount())))
        self.setViewportMargins(width, 0, 0, 0)
        viewport = self.viewport().geometry()
        self.gutter.setGeometry(viewport.x() - width, viewport.y(), width, viewport.height())

    def contents(self):
        # toPlainText changes non-breaking spaces, including inside string literals.
        return self.document().toRawText().replace("\u2029", "\n")


class SourceForm(Form):
    def __init__(self, owner, name):
        super().__init__(owner, "Edit module source", "Save file")
        self.resize(924, min(740, max(500, owner.height() - 36)))
        self.saved = False
        module = owner.saved_module()
        self.source = ModuleSource.open(module.root, name)
        self.python = name.endswith(".py")
        bar = layout(horizontal=True, gap=10)
        bar.addWidget(text(name, "mono", wrap=True), 1)
        self.position = text("", "caption")
        bar.addWidget(self.position)
        self.syntax = button("Check syntax", image="quality", action=self.check)
        self.syntax.setVisible(self.python)
        self.syntax.setAutoDefault(False)
        bar.addWidget(self.syntax)
        self.body.addLayout(bar)
        self.code = _Editor()
        self.code.setPlainText(self.source.text)
        if self.code.contents() != self.source.text:
            raise ValueError("This editor cannot preserve the original characters. Use a text editor for this file.")
        self.body.addWidget(self.code, 1)
        row = layout(horizontal=True, gap=8)
        self.search = QLineEdit()
        self.search.setAccessibleName("Find in source")
        self.search.setPlaceholderText("Find in file    Ctrl+F")
        self.search.setMaximumWidth(260)
        self.search.returnPressed.connect(self.find)
        row.addWidget(self.search)
        self.next = button("Find next", action=self.find)
        self.next.setAutoDefault(False)
        row.addWidget(self.next)
        self.state = text("Code runs only when you start a test or a job.", "muted", wrap=True)
        row.addWidget(self.state, 1)
        self.body.addLayout(row)
        self.submit.setEnabled(False)
        self.submit.setAutoDefault(False)
        self.submit.setDefault(False)
        self.cancel.setAutoDefault(False)
        self.code.cursorPositionChanged.connect(self._position)
        self._position()
        if self.python:
            self.highlight = _Python(self.code)
            self.highlight.refresh(self.source.text)
            self.timer = QTimer(self)
            self.timer.setSingleShot(True)
            self.timer.timeout.connect(lambda: self.highlight.refresh(self.source.text))
        self.code.textChanged.connect(self._changed)
        QShortcut(QKeySequence.StandardKey.Find, self, activated=self._focus_search)
        QShortcut(QKeySequence.StandardKey.FindNext, self, activated=self.find)
        QShortcut(QKeySequence.StandardKey.Save, self, activated=self.submit.click)
        self.code.setFocus()

    def _position(self):
        cursor = self.code.textCursor()
        self.position.setText(f"Line {cursor.blockNumber() + 1}    Col {cursor.positionInBlock() + 1}")

    def _changed(self):
        content = self.code.contents()
        if content == self.source.text:
            return
        self.source.text = content
        self.state.setText("Unsaved edits" if self.source.dirty else "Matches the original file")
        self.submit.setEnabled(self.source.dirty)
        self.problem.hide()
        if self.python:
            self.timer.start(190)

    def _focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def find(self):
        query = self.search.text()
        if not query:
            self._focus_search()
            return
        if not self.code.find(query):
            old = self.code.textCursor()
            self.code.moveCursor(QTextCursor.MoveOperation.Start)
            if not self.code.find(query):
                self.code.setTextCursor(old)
                self.state.setText("No matches.")
                return
        self.state.setText("Match at " + self.position.text().lower())

    def check(self):
        try:
            compile(self.code.contents(), str(self.source.path), "exec", dont_inherit=True)
        except (ValueError, SyntaxError, OverflowError, RecursionError) as exc:
            if isinstance(exc, SyntaxError) and exc.lineno:
                block = self.code.document().findBlockByNumber(exc.lineno - 1)
                if block.isValid():
                    self.code.setTextCursor(QTextCursor(block))
                    self.code.centerCursor()
            self.problem.setText(str(exc)[:570])
            self.problem.show()
            self.state.setText("Syntax check failed.")
            return False
        self.problem.hide()
        self.state.setText("Python syntax checked. No code ran.")
        return True

    def commit(self):
        self.source.text = self.code.contents()
        if self.python and not self.check():
            raise ValueError(self.problem.text())
        self.source.save()
        self.saved = True

    def reject(self):
        if self.source.dirty:
            actions = QMessageBox.StandardButton
            reply = QMessageBox.question(self, "Unsaved code", "Save your edits before closing?",
                                         actions.Save | actions.Discard | actions.Cancel, actions.Cancel)
            if reply == actions.Save:
                self.apply()
                return
            if reply != actions.Discard:
                return
        super().reject()
