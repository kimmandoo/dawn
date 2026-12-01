"""Dawn's desktop palette and resolution-independent source glyphs."""
from functools import cache

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QComboBox


ACCENT = "#315BE8"
DEEP = "#2143B8"
TINT = "#EDF1FF"
INK = "#182033"
MUTED = "#58657B"
LINE = "#DAE0EA"
EDGE = "#98A4B8"
CANVAS = "#F4F6FA"
WHITE = "#FFFFFF"

_PATHS = {
    "settings": '<path d="M3 7h7m4 0h7M3 17h11m4 0h3"/><circle cx="12" cy="7" r="2.5"/><circle cx="16" cy="17" r="2.5"/>',
    "paste": '<path d="M8 5H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/><rect x="8" y="3" width="8" height="5" rx="2"/><path d="M8 13h8m-8 4h5"/>',
    "download": '<path d="M12 3v12m-5-5 5 5 5-5M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
    "inbox": '<path d="m3 13 4-8h10l4 8v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zm0 0h5l2 3h4l2-3h5"/>',
}


@cache
def glyph(name: str, color: str) -> QIcon:
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
           f'stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
           f'{_PATHS[name]}</svg>')
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    return QIcon(pixmap)


class Dropdown(QComboBox):
    """Draw a visible disclosure arrow independently of the native theme."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(MUTED), 1.5))
        x, y = self.width() - 16, self.height() // 2
        painter.drawLine(x - 4, y - 2, x, y + 2)
        painter.drawLine(x, y + 2, x + 4, y - 2)


STYLESHEET = f"""
QWidget {{ color: {INK}; font-size: 13px; }}
QMainWindow, #window, QDialog {{ background: {CANVAS}; }}
QLabel {{ background: transparent; }}
#masthead {{ background: {INK}; }}
#brandWord {{ color: {WHITE}; font-size: 24px; font-weight: 700; }}
#brandDescriptor {{ color: {LINE}; font-size: 12px; }}
#headerRule {{ background: {MUTED}; }}
#panel, #settingsPage {{ background: {WHITE}; }}
#panel {{ border: 1px solid {LINE}; border-radius: 16px; }}
#panelTitle {{ font-size: 20px; font-weight: 700; }}
#fieldLabel, #jobTitle, #emptyTitle {{ font-weight: 600; }}
#fieldLabel {{ font-size: 12px; }}
#hint, #statusLbl, #quiet {{ color: {MUTED}; font-size: 12px; }}
#countBadge {{ background: {TINT}; color: {DEEP}; border-radius: 9px; padding: 2px 8px; font-weight: 600; }}
#divider {{ background: {LINE}; }}
QLineEdit, QComboBox, QPlainTextEdit {{
    background: {WHITE}; border: 1px solid {EDGE}; border-radius: 8px;
    padding: 7px 9px; selection-background-color: {ACCENT}; selection-color: {WHITE};
    placeholder-text-color: {MUTED};
}}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {{ border-color: {ACCENT}; }}
QLineEdit:disabled, QComboBox:disabled {{ background: {CANVAS}; color: {MUTED}; border-color: {LINE}; }}
#urlInput {{ font-size: 14px; background: {CANVAS}; }}
#urlInput:focus {{ border-color: {ACCENT}; background: {WHITE}; }}
#urlInput[dropActive="true"] {{ border: 2px dashed {ACCENT}; background: {TINT}; }}
#folderPath {{ background: {CANVAS}; border-color: {LINE}; color: {MUTED}; }}
#folderPath:focus {{ border-color: {ACCENT}; }}
QComboBox {{ padding-right: 26px; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox::down-arrow {{ image: none; }}
QComboBox QAbstractItemView {{ background: {WHITE}; color: {INK}; selection-background-color: {TINT}; selection-color: {DEEP}; }}
QMenu {{ background: {WHITE}; color: {INK}; border: 1px solid {EDGE}; padding: 4px; }}
QMenu::item {{ padding: 6px 14px; border-radius: 5px; }}
QMenu::item:selected {{ background: {TINT}; color: {DEEP}; }}
QMenu::item:disabled {{ color: {MUTED}; }}
QMenu::separator {{ height: 1px; background: {LINE}; margin: 3px 8px; }}
QPushButton {{ background: {WHITE}; border: 1px solid {LINE}; border-radius: 8px; padding: 7px 12px; font-weight: 500; }}
QPushButton:hover {{ background: {CANVAS}; border-color: {EDGE}; }}
QPushButton:pressed {{ background: {LINE}; }}
QPushButton:focus {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ background: {CANVAS}; color: {MUTED}; border-color: {LINE}; }}
#settingsBtn {{ background: {INK}; color: {WHITE}; border-color: {MUTED}; }}
#settingsBtn:hover, #settingsBtn:focus {{ border-color: {WHITE}; }}
#pasteBtn {{ color: {DEEP}; background: {TINT}; border-color: {TINT}; }}
#pasteBtn:hover, #pasteBtn:focus {{ border-color: {ACCENT}; }}
#textBtn {{ background: transparent; border-color: transparent; color: {MUTED}; padding: 5px 7px; }}
#textBtn:hover, #textBtn:focus {{ background: {TINT}; border-color: {ACCENT}; color: {DEEP}; }}
#textBtn:disabled {{ background: transparent; border-color: transparent; color: {EDGE}; }}
#modeSwitch {{ background: {CANVAS}; border-radius: 9px; }}
#modeBtn {{ background: transparent; border-color: transparent; padding: 4px 7px; color: {MUTED}; }}
#modeBtn:checked {{ background: {TINT}; color: {DEEP}; border-color: {ACCENT}; font-weight: 600; }}
#modeBtn:focus {{ border: 2px solid {ACCENT}; }}
#accentBtn {{ background: {ACCENT}; color: {WHITE}; border-color: {ACCENT}; font-weight: 600; }}
#accentBtn:hover, #accentBtn:pressed {{ background: {DEEP}; border-color: {DEEP}; }}
#accentBtn:focus {{ border: 2px solid {INK}; }}
#accentBtn:disabled {{ background: {LINE}; color: {MUTED}; border-color: {LINE}; }}
#emptyIcon, #mediaBadge {{ background: {TINT}; color: {DEEP}; border-radius: 10px; }}
#mediaBadge {{ font-size: 11px; font-weight: 700; }}
#emptyTitle {{ font-size: 16px; }}
QListWidget {{ background: {WHITE}; border: none; }}
QListWidget::item {{ background: {WHITE}; border: 1px solid {LINE}; border-radius: 10px; }}
QListWidget::item:selected {{ background: {TINT}; border-color: {ACCENT}; }}
QListWidget#historyList::item {{ padding: 8px 12px; }}
QListWidget#historyList::item:selected {{ color: {DEEP}; }}
#jobRow {{ background: transparent; }}
QProgressBar {{ border: none; border-radius: 2px; background: {LINE}; }}
QProgressBar::chunk {{ border-radius: 2px; background: {ACCENT}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: {WHITE}; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 0; }}
QScrollBar::handle:vertical {{ background: {EDGE}; border-radius: 4px; min-height: 26px; }}
QScrollBar::handle:vertical:hover {{ background: {MUTED}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QTabWidget::pane {{ background: {WHITE}; border: 1px solid {LINE}; border-radius: 10px; }}
QTabBar::tab {{ background: transparent; border: none; border-bottom: 2px solid transparent; padding: 8px 14px; color: {MUTED}; }}
QTabBar::tab:selected {{ color: {DEEP}; border-bottom-color: {ACCENT}; font-weight: 600; }}
QTabBar::tab:hover {{ background: {TINT}; }}
QTabBar::tab:focus {{ border-bottom-color: {INK}; }}
QCheckBox {{ spacing: 10px; padding: 4px 0; }}
QCheckBox::indicator {{ width: 20px; height: 20px; border: none; background: transparent; image: none; }}
QToolTip {{ background: {INK}; color: {WHITE}; border: none; padding: 6px; }}
"""
