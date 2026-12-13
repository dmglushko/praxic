"""Dark desktop palette and vector symbols shared by the settings views."""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

INK = "#eef3f6"
MUTED = "#a4b3bd"
ACCENT = "#61dfc2"
BLUE = "#89afff"
AMBER = "#f8b475"
ERROR = "#ff9995"
LINE = "#2c373e"
PAPER = "#101417"
PANEL = "#171d21"
RAISED = "#1d252a"

_SYMBOLS = {
    "workspace": "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
    "notebook": "M6 3h13v18H6zM3 7h5M3 12h5M3 17h5M11 8h5M11 12h4",
    "queue": "M3 5h2v2H3zM3 11h2v2H3zM3 17h2v2H3zM9 6h12M9 12h9M9 18h6",
    "search": "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6",
    "workflow": "M3 9h6v6H3zM15 3h6v6h-6zM15 15h6v6h-6zM9 12h3M12 6v12M12 6h3M12 18h3",
    "minus": "M5 12h14",
    "fit": "M3 9V3h6M15 3h6v6M3 15v6h6M15 21h6v-6",
    "trash": "M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7M14 10v7",
    "undo": "M8 4L3 9l5 5M3 9h12a5 5 0 0 1 0 10h-3",
    "redo": "M16 4l5 5-5 5M21 9H9a5 5 0 0 0 0 10h3",
    "edit": "M14 6l4 4M4 16L16 4l4 4L8 20H4z",
    "close": "M6 6l12 12M6 18L18 6",
    "setup": "M4 6h4m4 0h8M4 12h10m4 0h2M4 18h3m4 0h9M8 4h4v4H8zM14 10h4v4h-4zM7 16h4v4H7z",
    "execution": "M8 5l11 7-11 7zM3 5v14",
    "cache": "M3 6l9-4 9 4-9 4zM3 12l9 4 9-4M3 18l9 4 9-4",
    "memory": "M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3",
    "replay": "M3 5v5h5M4 9a8.5 8.5 0 1 1 0 7M12 7v5l3 2",
    "slurm": "M3 4h18v6H3zM3 14h18v6H3zM6 7h1m-1 10h1M14 7h4m-4 10h4",
    "effective": "M9 6h12M9 12h12M9 18h12M3 5h2v2H3zM3 11h2v2H3zM3 17h2v2H3z",
    "diagnostics": "M2 12h5l3-9 4 18 3-9h5",
    "review": "M4 3v17h17M8 14l4-5 4 3 5-7",
    "folder": "M3 6q0-2 2-2h5l2 3h7q2 0 2 2v9q0 2-2 2H5q-2 0-2-2z",
    "import": "M12 3v12m-5-5 5 5 5-5M4 15v4q0 2 2 2h12q2 0 2-2v-4",
    "export": "M12 15V3m-5 5 5-5 5 5M4 15v4q0 2 2 2h12q2 0 2-2v-4",
    "reset": "M4 4v6h6M5 9a8 8 0 1 1 .5 7",
    "save": "M4 12l5 5L20 6",
    "machine": "M3 4h18v13H3zM12 17v4M7 21h10",
    "file": "M5 3h9l5 5v13H5zM14 3v6h5M9 13h6m-6 4h5",
    "plus": "M5 12h14M12 5v14",
    "right": "M5 12h14m-5-5 5 5-5 5",
    "drop": "M6 9l6 6 6-6",
    "progress": "M3 17h6v-5h6V7h6",
    "quality": "M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18M8 12l3 3 5-6",
    "cost": "M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18M12 7v5l3 2",
    "gpu": "M2 6h19v12H2zM9 18v2h7v-2M9 9a3 3 0 1 0 0 6 3 3 0 1 0 0-6M15 10h3m-3 4h3",
    "storage": "M3 14l3-9h12l3 9v5H3zM3 14h18M16 16.5h2",
    "dots": "M5 12h.2M12 12h.2M19 12h.2",
}


def icon(name: str, color: str = MUTED, size: int = 18) -> QIcon:
    if name == "logo":
        content = (f'<rect width="24" height="24" rx="5.5" fill="{ACCENT}"/>'
                   f'<path d="M5 17l4-7 5 3 5-7" stroke="{PAPER}" stroke-width="2.3" fill="none"/>')
    else:
        content = (f'<path d="{_SYMBOLS[name]}" stroke="{color}" stroke-width="1.7" fill="none" '
                   'stroke-linecap="round" stroke-linejoin="round"/>')
    raw = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{content}</svg>'
    renderer = QSvgRenderer(QByteArray(raw.encode()))
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        renderer.render(painter, QRectF(0, 0, size * 2, size * 2))
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


def apply_style(app: QApplication) -> None:
    app.setStyle("Fusion")
    app.setApplicationName("Praxic Studio")
    app.setWindowIcon(icon("logo", size=48))
    names = QFontDatabase.families()
    family = next((name for name in ("Inter", "Ubuntu Sans", "Noto Sans", "DejaVu Sans") if name in names),
                  app.font().family())
    font = QFont(family)
    font.setPixelSize(14)
    app.setFont(font)
    palette = QPalette()
    colors = dict(Window=PAPER, WindowText=INK, Base=PANEL, AlternateBase=RAISED, Text=INK,
                  Button=RAISED, ButtonText=INK, Highlight="#275348", HighlightedText=INK,
                  Light="#45535a", Midlight="#39464d", Mid=LINE, Dark=PAPER, Shadow="#0c1012",
                  ToolTipBase=RAISED, ToolTipText=INK, Link=ACCENT, LinkVisited=BLUE,
                  BrightText=ERROR, PlaceholderText="#93a5ae", Accent=ACCENT)
    for name, value in colors.items():
        palette.setColor(getattr(QPalette.ColorRole, name), QColor(value))
    for role in ("Text", "WindowText", "ButtonText"):
        palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor("#82929a"))
    app.setPalette(palette)
    app.setStyleSheet(_STYLE)


_STYLE = """
QMainWindow, QDialog, QScrollArea, QWidget#page {background:#101417;}
QWidget {color:#eef3f6; selection-background-color:#275348; selection-color:#eef3f6;}
QScrollArea {border:0;}
QMenu {background:#1d252a; border:1px solid #39474f; padding:5px;}
QMenu::item {padding:8px 17px;}
QMenu::item:selected {background:#275348; color:#eef3f6; border-radius:4px;}
QMenu::separator {height:1px; background:#39474f; margin:4px;}
QPushButton::menu-indicator {width:0;}
QFrame#inspector {background:#13191d; border-left:1px solid #2c373e;}
QFrame#bar {background:#171d21; border-bottom:1px solid #2c373e;}
QLabel#emphasis {color:#61dfc2; font-weight:550;}
QLabel#warning {color:#f8b475;}
QLabel#invalid {color:#ff9995;}
QPlainTextEdit {background:#101417; border:1px solid #39474f; border-radius:6px; padding:8px;}
QPlainTextEdit:focus {border:1px solid #89afff;}
QPlainTextEdit#code {font-family:monospace; font-size:13px;}
QPushButton#mini {background:transparent; padding:3px; border:1px solid transparent; min-height:20px;}
QPushButton#mini:hover {border-color:#39474f; background:#273238;}
QPushButton#mini:focus {border-color:#89afff;}
QCheckBox {spacing:8px;}
QCheckBox::indicator {width:18px; height:18px;}
QCheckBox:checked {color:#61dfc2;}
QCheckBox:focus {color:#89afff;}
QLineEdit:disabled, QComboBox:disabled {background:#151b1f; color:#83949e; border-color:#2c373e;}
QLabel {background:transparent;}
QFrame#top {background:#13191d; border-bottom:1px solid #2c373e;}
QFrame#sidebar {background:#13191d; border-right:1px solid #2c373e;}
QFrame#bottom {background:#171d21; border-top:1px solid #2c373e;}
QFrame#panel {background:#171d21; border:1px solid #2c373e; border-radius:9px;}
QFrame#divider {background:#2c373e; border:none;}
QFrame#segment {background:#0e1316; border:1px solid #2c373e; border-radius:8px;}
QLabel#brand {font-size:21px; font-weight:700; letter-spacing:-0.5px;}
QLabel#studio {font-size:17px; color:#a4b3bd;}
QLabel#title {font-size:27px; font-weight:650; letter-spacing:-0.6px;}
QLabel#section {font-size:17px; font-weight:600; letter-spacing:-0.15px;}
QLabel#label {font-weight:550; font-size:15px;}
QLabel#resource {font-size:18px; font-weight:600;}
QLabel#muted {color:#a4b3bd;}
QLabel#caption {font-size:13px; color:#a4b3bd;}
QLabel#kicker {font-size:11px; color:#94a6af; font-weight:650; letter-spacing:1.2px;}
QLabel#mono {font-family:monospace; color:#ccd8de; font-size:13px;}
QLabel#notice {font-size:13px; color:#a4b3bd;}
QLabel#notice[severity="warn"] {color:#f8b475;}
QLabel#notice[severity="ok"] {color:#61dfc2;}
QLabel#notice[severity="error"] {color:#ff9995;}
QPushButton, QToolButton {background:#1d252a; color:#eef3f6; border:1px solid #34424a;
    border-radius:6px; padding:7px 13px; font-size:14px; min-height:18px;}
QPushButton:hover, QToolButton:hover {background:#273238; border-color:#53636b;}
QPushButton:pressed, QToolButton:pressed {background:#101417;}
QPushButton:disabled, QToolButton:disabled {background:transparent; color:#819098; border-color:#2c373e;}
QToolButton#quiet {padding:2px; min-height:16px;}
QFrame#sidebar[short="true"] QPushButton#nav {padding:4px 10px;}
QPushButton#primary {font-weight:600; padding-left:19px; padding-right:19px;}
QPushButton#primary:enabled {background:#61dfc2; color:#0d2722; border-color:#61dfc2;}
QPushButton#primary:hover {background:#87ecd5; border-color:#87ecd5;}
QPushButton#primary:pressed {background:#44c6a9;}
QPushButton#quiet, QPushButton#link, QToolButton#quiet {background:transparent; border:1px solid transparent;}
QPushButton#link {color:#61dfc2; font-weight:550; padding-left:8px; padding-right:8px;}
QPushButton#quiet:hover, QToolButton#quiet:hover, QPushButton#link:hover {background:#222d32; border-color:#2c373e;}
QPushButton#nav {text-align:left; border:1px solid transparent; padding:9px 10px;
    color:#bdcad1; border-radius:6px; background:transparent;}
QPushButton#nav:hover {background:#1d252a; color:#eef3f6;}
QPushButton#nav:checked {background:#1b3432; color:#75e7cd; font-weight:600;}
QPushButton#scope {border:1px solid transparent; color:#a4b3bd; background:transparent;
    border-radius:5px; font-size:13px; font-weight:550; padding:5px 6px;}
QPushButton#scope:hover {color:#eef3f6;}
QPushButton#scope:checked {background:#29343a; color:#eef3f6; border-color:#354149;}
QComboBox, QLineEdit, QSpinBox {background:#1d252a; border:1px solid #39474f; border-radius:6px;
    padding:7px 10px; min-height:20px; selection-background-color:#30534e; selection-color:#eef3f6;}
QComboBox {padding-right:26px;}
QComboBox#picker::drop-down {width:0; border:none;}
QComboBox:hover, QLineEdit:hover {border-color:#53636b;}
QComboBox QAbstractItemView {background:#1d252a; outline:0; padding:4px;
    border:1px solid #45565e; selection-background-color:#275348; color:#eef3f6;}
QComboBox QAbstractItemView::item {min-height:28px; padding:2px 6px;}
QLineEdit[invalid="true"] {border:1px solid #f19796;}
QPushButton:focus, QToolButton:focus, QLineEdit:focus, QComboBox:focus, QPushButton#scope:focus,
QPushButton#nav:focus, QPushButton#link:focus, QPushButton#quiet:focus, QPushButton#primary:focus,
QToolButton#quiet:focus {border:1px solid #89afff;}
QTableView {color:#e0e9ed; border:1px solid #2c373e; background:#171d21; border-radius:7px;
    gridline-color:#2c373e; alternate-background-color:#192125; outline:0;}
QTableView::item {padding:5px; border-bottom:1px solid #2c373e;}
QHeaderView::section {background:#1d252a; border:none; font-weight:600; color:#a4b3bd;
    font-size:13px; text-align:left; padding:8px; border-bottom:1px solid #34424a;}
QToolTip {color:#eef3f6; background:#20292e; border:1px solid #405057; padding:6px;}
QScrollBar:vertical {background:transparent; width:10px; margin:1px;}
QScrollBar:horizontal {background:transparent; height:10px; margin:1px;}
QScrollBar::handle {background:#3a484f; border-radius:4px; min-height:24px; min-width:24px;}
QScrollBar::handle:hover {background:#546871;}
QScrollBar::add-line, QScrollBar::sub-line {width:0; height:0;}
QScrollBar::add-page, QScrollBar::sub-page {background:transparent;}
"""
