"""Dawn — 링크를 확인하고 간편하게 저장하는 다운로더."""
from __future__ import annotations

import os
import queue
import re
import sys
import threading
from collections import Counter
from dataclasses import replace

from PySide6.QtCore import (
    QItemSelection,
    QItemSelectionModel,
    QRectF,
    QSettings,
    QSignalBlocker,
    QSize,
    QStandardPaths,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QKeySequence, QPainter, QPen, QPixmap, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QScrollArea,
    QStyle,
    QStyleOptionButton,
    QStackedWidget,
    QSystemTrayIcon,
    QTabBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .bypass import bypass_supported, find_bypass_engine, shutdown_bypass
from .downloader import CookieConfig, DownloadJob, run_job
from .history import HistoryDialog
from .theme import ACCENT, DEEP, EDGE, INK, MUTED, STYLESHEET, WHITE, glyph

APP_NAME = "Dawn"
BROWSERS = [
    ("사용 안 함", None),
    ("Chrome", "chrome"),
    ("Edge", "edge"),
    ("Firefox", "firefox"),
    ("Safari", "safari"),
    ("Brave", "brave"),
    ("Opera", "opera"),
    ("Vivaldi", "vivaldi"),
    ("Whale", "whale"),
]
VIDEO_QUALITIES = [
    ("최고 화질", "best"),
    ("1080p", "1080"),
    ("720p", "720"),
    ("480p", "480"),
]
AUDIO_QUALITIES = [
    ("MP3 · 최고 음질 (VBR)", "mp3:0"),
    ("MP3 · 320 kbps", "mp3:320"),
    ("MP3 · 192 kbps", "mp3:192"),
    ("MP3 · 128 kbps", "mp3:128"),
    ("M4A/AAC · 최고 음질", "m4a:0"),
    ("M4A/AAC · 256 kbps", "m4a:256"),
    ("FLAC · 무손실", "flac:0"),
]
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
PLAYLIST_RE = re.compile(r"[?&]list=", re.IGNORECASE)

STATUS_TEXT = {
    "wait": "대기 중",
    "extract": "정보 가져오는 중…",
    "downloading": "다운로드 중",
    "postprocess": "변환/태그 중…",
    "done": "저장 완료",
    "error": "실패",
    "cancelled": "취소됨",
    "skipped": "건너뜀",
}
ACTIVE_STATES = ("wait", "extract", "downloading", "postprocess")
CLEARABLE_STATES = ("done", "skipped", "cancelled")
TERMINAL_STATES = (*CLEARABLE_STATES, "error")
RETRYABLE_STATES = ("error", "cancelled")
QUEUE_FILTERS = (
    ("전체 상태", ()), ("진행 중", ACTIVE_STATES),
    ("완료·건너뜀", ("done", "skipped")), ("실패·취소", ("error", "cancelled")),
)

def _output_key(mode: str, codec: str, outdir: str) -> tuple:
    return mode, codec if mode == "audio" else None, os.path.normcase(os.path.realpath(outdir))


def _job_key(job: DownloadJob) -> tuple:
    return (job.url, *_output_key(job.mode, job.audio_codec, job.outdir))


def _res(name: str) -> str:
    """Asset path that works in dev (dawn/) and inside the PyInstaller bundle."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return os.path.join(meipass, "dawn", name)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), name)


def human_bytes(n) -> str:
    if not n:
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return "-"


def human_speed(s) -> str:
    return f"{human_bytes(s)}/s" if s else ""


def is_playlist_url(url: str) -> bool:
    return bool(PLAYLIST_RE.search(url))


def _links_in(text: str):
    for match in URL_RE.finditer(text):
        link = match.group()
        url = QUrl(link, QUrl.StrictMode)
        host = url.host().rstrip(".")
        if url.isValid() and ("." in host or ":" in host or host == "localhost"):
            yield link


def _mime_text(mime) -> str:
    if mime is None:  # An empty system clipboard need not provide a QMimeData.
        return ""
    return mime.text() or "\n".join(url.toString(QUrl.FullyEncoded) for url in mime.urls())


class LinkInput(QPlainTextEdit):
    submitted = Signal()
    linksInserted = Signal()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and event.modifiers() in (Qt.NoModifier, Qt.KeypadModifier):
            self.submitted.emit()
            event.accept()
        else:
            super().keyPressEvent(event)

    def insertFromMimeData(self, source) -> None:
        text = _mime_text(source)
        if not text:
            return
        has_link = next(_links_in(text), None) is not None
        cursor = self.textCursor()
        if (has_link and not cursor.hasSelection() and cursor.atBlockEnd() and not cursor.atBlockStart()
                and not cursor.block().text()[-1].isspace() and not text[0].isspace()):
            text = "\n" + text
        self.insertPlainText(text)
        if has_link:
            self.linksInserted.emit()

    def append_links(self, text: str) -> bool:
        links = "\n".join(_links_in(text))
        if not links:
            return False
        self.appendPlainText(links)
        self.moveCursor(QTextCursor.End)
        self.setFocus()
        self.linksInserted.emit()
        return True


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


class OptionCheckBox(QCheckBox):
    """Keep native checkbox behavior with a consistent, high-contrast indicator."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        rect = self.style().subElementRect(QStyle.SE_CheckBoxIndicator, option, self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        checked = self.isChecked()
        painter.setPen(QPen(QColor(ACCENT if checked or self.hasFocus() else EDGE), 1.5))
        painter.setBrush(QColor(ACCENT if checked else WHITE))
        painter.drawRoundedRect(QRectF(rect).adjusted(1, 1, -1, -1), 5, 5)
        if checked:
            painter.setPen(QPen(QColor(WHITE), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            x, y = rect.x(), rect.y()
            painter.drawLine(x + 5, y + 10, x + 8, y + 13)
            painter.drawLine(x + 8, y + 13, x + 14, y + 6)


class ElidedLabel(QLabel):
    """Elide only when painting; notifications and accessibility get the full text."""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text) -> None:
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, event) -> None:
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, rect.width())
        painter = QPainter(self)
        self.style().drawItemText(painter, rect, self.alignment(), self.palette(),
                                  self.isEnabled(), text, self.foregroundRole())

# ---------------------------------------------------------------------------
# Worker thread: FIFO dispatch with bounded parallel downloads.
# ---------------------------------------------------------------------------

class Worker(QThread):
    progressed = Signal(int, dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.q: "queue.Queue" = queue.Queue()
        self._cancels = {}
        self._lock = threading.Lock()
        self.max_parallel = 2
        self._running = 0
        self._cv = threading.Condition()
        from concurrent.futures import ThreadPoolExecutor

        self._pool = ThreadPoolExecutor(max_workers=8)

    def add(self, job_id: int, job: DownloadJob) -> None:
        ev = threading.Event()
        with self._lock:
            self._cancels[job_id] = ev
        self.q.put((job_id, job, ev))

    def cancel(self, job_id: int) -> None:
        with self._lock:
            ev = self._cancels.get(job_id)
        if ev:
            ev.set()

    def stop(self) -> None:
        with self._lock:
            for ev in self._cancels.values():
                ev.set()
        self.q.put(None)

    def run(self) -> None:
        while True:
            item = self.q.get()
            if item is None:
                self._pool.shutdown(wait=True)
                return
            with self._cv:
                while self._running >= self.max_parallel:
                    self._cv.wait()
                self._running += 1
            self._pool.submit(self._run_one, *item)

    def _run_one(self, job_id: int, job: DownloadJob, ev: threading.Event) -> None:
        import time

        last_emit = 0.0

        def emit(d: dict) -> None:
            nonlocal last_emit
            if d.get("event") == "progress" and d.get("phase") != "postprocess":
                now = time.monotonic()
                if (d.get("fraction") or 0) < 1.0 and now - last_emit < 0.08:
                    return
                last_emit = now
            self.progressed.emit(job_id, d)

        try:
            if ev.is_set():
                emit({"event": "cancelled"})
            else:
                run_job(job, emit, ev)
        finally:
            # The UI can already have retried after receiving the terminal event.
            with self._lock:
                if self._cancels.get(job_id) is ev:
                    del self._cancels[job_id]
            with self._cv:
                self._running -= 1
                self._cv.notify()


# ---------------------------------------------------------------------------
# One row = one download job
# ---------------------------------------------------------------------------

def _label(text: str, role: str, *, wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setObjectName(role)
    label.setWordWrap(wrap)
    return label


class JobRow(QFrame):
    cancelRequested = Signal()
    retryRequested = Signal()

    def __init__(self, job: DownloadJob, parent=None):
        super().__init__(parent)
        self.setObjectName("jobRow")
        self.job = job
        self.output_format = job.output_format.upper()

        self.icon = QLabel(self.output_format)
        self.icon.setObjectName("mediaBadge")
        self.icon.setFixedSize(44, 40)
        self.icon.setAlignment(Qt.AlignCenter)
        self.icon.setToolTip(job.url)
        self.title = ElidedLabel(job.url)
        self.title.setObjectName("jobTitle")
        self.cancel_btn = QPushButton("취소")
        self.cancel_btn.setMinimumHeight(32)
        self.cancel_btn.clicked.connect(self.cancelRequested)
        self.retry_btn = QPushButton("다시 시도")
        self.retry_btn.setMinimumHeight(32)
        self.retry_btn.setToolTip("같은 설정으로 다시 다운로드")
        self.retry_btn.clicked.connect(self.retryRequested)
        self.folder_btn = QPushButton("폴더 열기")
        self.folder_btn.setMinimumHeight(32)
        self.folder_btn.setToolTip("저장 폴더 열기")
        self.detail_btn = QPushButton("오류 보기")
        self.detail_btn.setObjectName("textBtn")
        self.detail_btn.clicked.connect(self._show_error)

        self.status_lbl = ElidedLabel()
        self.status_lbl.setObjectName("statusLbl")
        labels = QVBoxLayout()
        labels.setSpacing(3)
        labels.addWidget(self.title)
        labels.addWidget(self.status_lbl)

        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(self.icon)
        top.addLayout(labels, 1)
        top.addWidget(self.detail_btn)
        top.addWidget(self.retry_btn)
        top.addWidget(self.folder_btn)
        top.addWidget(self.cancel_btn)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 9, 10, 9)
        lay.setSpacing(8)
        lay.addLayout(top)
        lay.addWidget(self.bar)

        self.folder_btn.clicked.connect(self._open_folder)
        self.set_state("wait")

    def _open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.job.outdir))

    def _show_error(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("다운로드 오류")
        box.setTextFormat(Qt.PlainText)
        box.setText(self.status_lbl.text())
        box.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        box.exec()

    def set_state(self, status: str, detail: str = "") -> None:
        self.status = status
        text = f"{self.output_format} · {STATUS_TEXT.get(status, status)}"
        if detail:
            text = f"{text} — {detail}"
        self.status_lbl.setText(text)
        self.detail_btn.setVisible(status == "error")
        self.status_lbl.setStyleSheet(f"color: {DEEP};" if status == "done" else
                                     f"color: {INK}; font-weight: 600;" if status == "error" else "")
        if status in ("extract", "postprocess"):
            self.bar.setRange(0, 0)  # indeterminate while preparing/converting
        elif status == "wait":
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
            self.cancel_btn.setEnabled(True)
            self.cancel_btn.setText("취소")
            self.cancel_btn.show()
            self.retry_btn.hide()
            self.folder_btn.hide()
            self.setToolTip("")
        if status in TERMINAL_STATES:
            self.cancel_btn.hide()
            self.retry_btn.setText("다시 받기" if status == "skipped" else "다시 시도")
            self.retry_btn.setVisible(status in ("error", "cancelled", "skipped"))
            self.folder_btn.setVisible(status in ("done", "skipped"))
            self.bar.setRange(0, 100)
            self.bar.setValue(100 if status == "done" else 0)

    def set_progress(self, fraction, speed=None, eta=None) -> None:
        bits = []
        if fraction is None:
            self.bar.setRange(0, 0)  # indeterminate
        else:
            if self.bar.maximum() == 0:
                self.bar.setRange(0, 100)
            pct = int(fraction * 100)
            self.bar.setValue(pct)
            bits.append(f"{pct}%")
        if speed:
            bits.append(human_speed(speed))
        if eta:
            bits.append(f"남은 시간 {eta}초")
        self.status = "downloading"
        self.status_lbl.setText(f"{self.output_format} · {STATUS_TEXT['downloading']}  {' · '.join(bits)}".rstrip())


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------

class MainWindow(QMainWindow):

    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(960, 600)
        self.setMinimumSize(460, 530)
        self.setAcceptDrops(True)
        self.settings = QSettings("Dawn", "Dawn")
        self.history = HistoryDialog(self.settings, self)
        self._next_id = 1
        self._rows = {}  # id -> (QListWidgetItem, JobRow)
        self._mode = "video"
        self._last_clip = ""
        self._input_urls: tuple[str, ...] = ()
        self._tray = QSystemTrayIcon(self)
        self._tray.setIcon(self.windowIcon())
        if self._tray.isSystemTrayAvailable():
            self._tray.show()
        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.setInterval(700)
        self._auto_timer.timeout.connect(self.enqueue)

        self.worker = Worker(self)
        self.worker.progressed.connect(self._on_progress)
        self.worker.start()

        self._build_ui()
        self._load_settings()
        self._on_url_changed()
        if self.dpi_chk is None and self.settings.value("dpi_bypass", False, type=bool):
            # A previously requested route is gone. Do not start unattended transfers.
            self.auto_chk.setChecked(False)
            self.clip_chk.setChecked(False)
            self._save_settings()
            self.feedback_lbl.setText("내장 DPI 우회 지원이 종료되어 자동 시작과 클립보드 감시를 껐습니다. 설정에서 프록시를 확인하세요.")
        self._update_options_hint()
        self._update_summary()
        self.url_edit.setFocus()

        # clipboard watcher (opt-in via adv checkbox)
        self._clip_timer = QTimer(self)
        self._clip_timer.setInterval(1200)
        self._clip_timer.timeout.connect(self._clipboard_tick)
        self.clip_chk.toggled.connect(
            lambda on: self._clip_timer.start() if on else self._clip_timer.stop()
        )
        if self.clip_chk.isChecked():
            self._clip_timer.start()

    # ----- UI -----

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("window")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        masthead = QFrame()
        masthead.setObjectName("masthead")
        header = QHBoxLayout(masthead)
        header.setContentsMargins(20, 10, 20, 10)
        header.setSpacing(10)
        mark = QLabel()
        mark.setPixmap(QIcon(_res("icon.png")).pixmap(QSize(40, 40), self.devicePixelRatioF()))
        header.addWidget(mark)
        header.addWidget(_label(APP_NAME, "brandWord"))
        rule = QFrame()
        rule.setObjectName("headerRule")
        rule.setFixedSize(1, 17)
        header.addWidget(rule)
        header.addWidget(_label("미디어 다운로더", "brandDescriptor"))
        header.addStretch()
        self.adv_btn = QPushButton("설정")
        self.adv_btn.setObjectName("settingsBtn")
        self.adv_btn.setIcon(glyph("settings", WHITE))
        self.adv_btn.clicked.connect(self._show_settings)
        header.addWidget(self.adv_btn)
        layout.addWidget(masthead)

        workspace = QVBoxLayout()
        workspace.setContentsMargins(16, 12, 16, 16)
        workspace.setSpacing(8)
        self.view_tabs = QTabBar()
        self.view_tabs.setAccessibleName("작업 공간")
        self.view_tabs.setDrawBase(False)
        self.view_tabs.addTab("새 다운로드")
        self.view_tabs.addTab("작업 목록")
        workspace.addWidget(self.view_tabs)
        panes = QHBoxLayout()
        panes.setSpacing(14)
        self.compose_panel = self._build_composer()
        self.queue_panel = self._build_queue()
        panes.addWidget(self.compose_panel, 9)
        panes.addWidget(self.queue_panel, 10)
        workspace.addLayout(panes, 1)
        layout.addLayout(workspace, 1)
        self.view_tabs.currentChanged.connect(self._layout_workspace)
        self.setCentralWidget(root)
        self._layout_workspace()

        QShortcut(QKeySequence("Ctrl+L"), self).activated.connect(self._focus_links)
        QShortcut(QKeySequence.StandardKey.Find, self).activated.connect(self._focus_search)
        QShortcut(QKeySequence.StandardKey.Paste, self).activated.connect(self._paste)
        QShortcut(QKeySequence("Ctrl+,"), self).activated.connect(self._show_settings)
        self._build_settings()
        self.setStyleSheet(STYLESHEET)
        self._set_mode(self.settings.value("mode", "video"))

    def _build_composer(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("panel")
        body = QVBoxLayout(panel)
        body.setContentsMargins(18, 16, 18, 16)
        body.setSpacing(8)
        body.addWidget(_label("새 다운로드", "panelTitle"))
        entry = QHBoxLayout()
        link_label = _label("다운로드 링크", "fieldLabel")
        entry.addWidget(link_label)
        entry.addStretch()
        self.clear_input_btn = QPushButton("비우기")
        self.clear_input_btn.setObjectName("textBtn")
        self.clear_input_btn.setAccessibleName("입력한 링크 비우기")
        entry.addWidget(self.clear_input_btn)
        paste = QPushButton("붙여넣기")
        paste.setObjectName("pasteBtn")
        paste.setIcon(glyph("paste", DEEP))
        paste.setToolTip("복사한 링크를 기존 입력 뒤에 추가")
        paste.clicked.connect(self._paste)
        entry.addWidget(paste)
        body.addLayout(entry)

        self.url_edit = LinkInput()
        self.url_edit.setObjectName("urlInput")
        self.url_edit.setPlaceholderText("링크를 붙여넣거나 이곳에 놓으세요.")
        self.url_edit.setAccessibleName("다운로드할 링크")
        self.url_edit.setAccessibleDescription("Enter로 다운로드, Shift+Enter로 줄바꿈")
        self.url_edit.setTabChangesFocus(True)
        self.url_edit.setAcceptDrops(False)
        self.url_edit.setMinimumHeight(66)
        self.url_edit.setMaximumHeight(112)
        self.url_edit.textChanged.connect(self._on_url_changed)
        self.url_edit.submitted.connect(self.enqueue)
        self.url_edit.linksInserted.connect(self._schedule_auto_start)
        self.clear_input_btn.clicked.connect(self.url_edit.clear)
        self.clear_input_btn.clicked.connect(self.url_edit.setFocus)
        link_label.setBuddy(self.url_edit)
        body.addWidget(self.url_edit, 2)
        self.feedback_lbl = _label("", "hint", wrap=True)
        body.addWidget(self.feedback_lbl)
        body.addSpacing(4)

        formats = QGridLayout()
        formats.setHorizontalSpacing(10)
        formats.setVerticalSpacing(5)
        formats.setColumnStretch(0, 1)
        formats.setColumnStretch(1, 1)
        mode_lbl = _label("저장 형식", "fieldLabel")
        formats.addWidget(mode_lbl, 0, 0)
        segments = QFrame()
        segments.setObjectName("modeSwitch")
        mode_layout = QHBoxLayout(segments)
        mode_layout.setContentsMargins(3, 3, 3, 3)
        mode_layout.setSpacing(2)
        self.btn_video = QPushButton("영상 · MP4")
        self.btn_audio = QPushButton("음원")
        self.btn_video.setToolTip("영상과 소리를 MP4로 저장")
        self.btn_audio.setToolTip("MP3 · M4A · FLAC 음원 저장")
        for button in (self.btn_video, self.btn_audio):
            button.setObjectName("modeBtn")
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setMinimumHeight(30)
            mode_layout.addWidget(button, 1)
        self.btn_video.clicked.connect(lambda: self._set_mode("video"))
        self.btn_audio.clicked.connect(lambda: self._set_mode("audio"))
        mode_lbl.setBuddy(self.btn_video)
        formats.addWidget(segments, 1, 0)
        self.quality_lbl = _label("화질", "fieldLabel")
        self.quality_combo = Dropdown()
        self.quality_combo.setMinimumHeight(36)
        self.quality_combo.setAccessibleName("저장 화질 또는 음질")
        self.quality_lbl.setBuddy(self.quality_combo)
        formats.addWidget(self.quality_lbl, 0, 1)
        formats.addWidget(self.quality_combo, 1, 1)
        body.addLayout(formats)

        folder_lbl = _label("저장 위치", "fieldLabel")
        body.addWidget(folder_lbl)
        destination = QHBoxLayout()
        self.folder_edit = QLineEdit()
        self.folder_edit.setObjectName("folderPath")
        self.folder_edit.setReadOnly(True)
        self.folder_edit.setAccessibleName("저장 폴더 경로")
        self.folder_edit.textChanged.connect(self.folder_edit.setToolTip)
        folder_lbl.setBuddy(self.folder_edit)
        folder_btn = QPushButton("변경…")
        folder_btn.setAccessibleName("저장 위치 변경")
        folder_btn.clicked.connect(self._pick_folder)
        destination.addWidget(self.folder_edit, 1)
        destination.addWidget(folder_btn)
        body.addLayout(destination)
        self.options_hint = ElidedLabel()
        self.options_hint.setObjectName("hint")
        body.addWidget(self.options_hint)
        body.addStretch(1)
        self.start_btn = QPushButton("다운로드")
        self.start_btn.setObjectName("accentBtn")
        self.start_btn.setIcon(glyph("download", WHITE))
        self.start_btn.setMinimumHeight(42)
        self.start_btn.clicked.connect(self.enqueue)
        body.addWidget(self.start_btn)
        return panel

    def _build_queue(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("panel")
        body = QVBoxLayout(panel)
        body.setContentsMargins(16, 16, 16, 12)
        body.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(_label("작업 목록", "panelTitle"))
        self.count_badge = _label("0", "countBadge")
        header.addWidget(self.count_badge, 0, Qt.AlignVCenter)
        header.addStretch()
        self.history_btn = QPushButton("기록")
        self.history_btn.setObjectName("historyBtn")
        self.history_btn.setToolTip("다운로드 기록 열기")
        self.history_btn.clicked.connect(self.history.open)
        header.addWidget(self.history_btn)
        self.manage_btn = QPushButton("관리")
        self.manage_btn.setObjectName("manageBtn")
        self.manage_btn.setAccessibleName("작업 목록 관리")
        self.manage_menu = QMenu(self.manage_btn)
        self.manage_btn.setMenu(self.manage_menu)
        header.addWidget(self.manage_btn)
        self.select_visible_action = self.manage_menu.addAction("표시된 작업 모두 선택", self._select_visible)
        self.deselect_action = self.manage_menu.addAction("선택 해제")
        self.manage_menu.addSeparator()
        self.cancel_action = self.manage_menu.addAction("선택한 진행 작업 취소", lambda: self._manage("cancel"))
        self.retry_action = self.manage_menu.addAction("선택한 실패·취소 작업 다시 시도", lambda: self._manage("retry"))
        self.remove_action = self.manage_menu.addAction("선택한 종료 작업 목록에서 제거", lambda: self._manage("remove"))
        self.manage_menu.addSeparator()
        self.clear_action = self.manage_menu.addAction("목록 전체의 완료·건너뜀·취소 정리", lambda: self._manage("clear"))
        body.addLayout(header)

        tools = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("제목 또는 링크 검색")
        self.search_edit.setAccessibleName("작업 목록 검색")
        self.search_edit.setClearButtonEnabled(True)
        self.status_filter = Dropdown()
        self.status_filter.setAccessibleName("작업 상태 필터")
        self.status_filter.addItems([label for label, _ in QUEUE_FILTERS])
        tools.addWidget(self.search_edit, 1)
        tools.addWidget(self.status_filter)
        body.addLayout(tools)

        self.list = QListWidget()
        self.list.setAccessibleName("다운로드 작업")
        self.list.setSelectionMode(QListWidget.ExtendedSelection)
        self.list.itemSelectionChanged.connect(self._update_selection)
        self.deselect_action.triggered.connect(self.list.clearSelection)
        self.list.setSpacing(3)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.itemDoubleClicked.connect(self._open_row_folder)
        self.stack = QStackedWidget()
        empty = QWidget()
        center = QVBoxLayout(empty)
        center.setAlignment(Qt.AlignCenter)
        center.setSpacing(9)
        symbol = QLabel()
        symbol.setObjectName("emptyIcon")
        symbol.setFixedSize(48, 48)
        symbol.setAlignment(Qt.AlignCenter)
        symbol.setPixmap(glyph("inbox", ACCENT).pixmap(QSize(25, 25), self.devicePixelRatioF()))
        center.addWidget(symbol, 0, Qt.AlignHCenter)
        self.empty_title = _label("", "emptyTitle")
        self.empty_title.setAlignment(Qt.AlignCenter)
        center.addWidget(self.empty_title)
        self.empty_hint = _label("", "hint", wrap=True)
        self.empty_hint.setAlignment(Qt.AlignCenter)
        center.addWidget(self.empty_hint)
        self.reset_btn = QPushButton("검색·필터 초기화")
        self.reset_btn.clicked.connect(self._reset_queue_filter)
        center.addWidget(self.reset_btn, 0, Qt.AlignHCenter)
        self.stack.addWidget(empty)
        self.stack.addWidget(self.list)
        body.addWidget(self.stack, 1)
        rule = QFrame()
        rule.setObjectName("divider")
        rule.setFixedHeight(1)
        body.addWidget(rule)
        self.summary_lbl = ElidedLabel()
        self.summary_lbl.setObjectName("quiet")
        footer = QHBoxLayout()
        footer.addWidget(self.summary_lbl, 1)
        self.selection_lbl = _label("", "quiet")
        footer.addWidget(self.selection_lbl)
        body.addLayout(footer)
        self.search_edit.textChanged.connect(self._filter_queue)
        self.status_filter.currentIndexChanged.connect(self._filter_queue)
        return panel

    def _layout_workspace(self) -> None:
        compact = self.width() < 820
        self.view_tabs.setVisible(compact)
        self.compose_panel.setVisible(not compact or self.view_tabs.currentIndex() == 0)
        self.queue_panel.setVisible(not compact or self.view_tabs.currentIndex() == 1)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "queue_panel"):
            self._layout_workspace()

    def _focus_links(self) -> None:
        self.view_tabs.setCurrentIndex(0)
        self.url_edit.setFocus()
        self.url_edit.selectAll()

    def _focus_search(self) -> None:
        self.view_tabs.setCurrentIndex(1)
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def _build_settings(self) -> None:
        self.adv = QDialog(self)
        self.adv.setWindowTitle("Dawn 설정")
        self.adv.resize(510, 540)
        self.adv.setMinimumSize(420, 400)
        layout = QVBoxLayout(self.adv)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)
        layout.addWidget(_label("설정", "panelTitle"))
        tabs = QTabWidget()
        layout.addWidget(tabs)

        def page(title):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            inner = QWidget()
            inner.setObjectName("settingsPage")
            column = QVBoxLayout(inner)
            column.setContentsMargins(20, 20, 20, 20)
            column.setSpacing(12)
            scroll.setWidget(inner)
            tabs.addTab(scroll, title)
            return column

        download = page("다운로드")
        download.addWidget(_label("자동 시작", "fieldLabel"))
        self.auto_chk = OptionCheckBox("붙여넣거나 끌어온 링크 자동 다운로드")
        self.auto_chk.setToolTip("켜면 링크를 추가한 뒤 0.7초 후 시작합니다. 직접 입력할 때는 시작하지 않습니다.")
        self.auto_chk.toggled.connect(lambda _: self._auto_timer.stop())
        self.playlist_chk = OptionCheckBox("재생목록 링크는 항상 전체 다운로드")
        self.subs_chk = OptionCheckBox("자막도 저장 (한국어 / 영어 .srt)")
        self.dedup_chk = OptionCheckBox("같은 형식으로 이미 받은 항목 건너뛰기")
        self.clip_chk = OptionCheckBox("클립보드 감시 · 링크 복사 시 바로 다운로드")
        download.addWidget(self.auto_chk)
        download.addWidget(self.clip_chk)
        download.addWidget(_label("저장 옵션", "fieldLabel"))
        for control in (self.dedup_chk, self.playlist_chk, self.subs_chk):
            download.addWidget(control)
        section_lbl = QLabel("저장 구간 · 비워두면 처음부터 끝까지")
        section_lbl.setObjectName("hint")
        download.addWidget(section_lbl)
        section_row = QHBoxLayout()
        self.sec_start = QLineEdit()
        self.sec_start.setPlaceholderText("시작  0:30")
        self.sec_start.setAccessibleName("구간 시작 시간")
        self.sec_end = QLineEdit()
        self.sec_end.setPlaceholderText("끝  2:15")
        self.sec_end.setAccessibleName("구간 끝 시간")
        section_row.addWidget(self.sec_start)
        section_row.addWidget(QLabel("~"))
        section_row.addWidget(self.sec_end)
        download.addLayout(section_row)
        parallel_row = QHBoxLayout()
        parallel_row.addWidget(QLabel("동시 다운로드"))
        self.parallel_combo = Dropdown()
        for count in range(1, 5):
            self.parallel_combo.addItem(f"{count}개", count)
        self.parallel_combo.setMinimumWidth(100)
        self.parallel_combo.setAccessibleName("동시 다운로드 수")
        self.parallel_combo.currentIndexChanged.connect(
            lambda _: setattr(self.worker, "max_parallel", self.parallel_combo.currentData())
        )
        parallel_row.addWidget(self.parallel_combo)
        parallel_row.addStretch()
        download.addLayout(parallel_row)
        download.addStretch()

        login = page("로그인")
        cookie_lbl = QLabel("로그인·성인 인증이 필요한 콘텐츠에만 설정하세요.\n로그인한 브라우저를 선택하고, 다운로드 중에는 종료해 주세요.")
        cookie_lbl.setWordWrap(True)
        cookie_lbl.setObjectName("hint")
        login.addWidget(cookie_lbl)
        login.addWidget(QLabel("쿠키를 가져올 브라우저"))
        self.browser_combo = Dropdown()
        self.browser_combo.setAccessibleName("로그인된 브라우저")
        for label, browser in BROWSERS:
            self.browser_combo.addItem(label, browser)
        login.addWidget(self.browser_combo)
        login.addWidget(QLabel("또는 cookies.txt 파일"))
        cookie_row = QHBoxLayout()
        self.cookie_file_edit = QLineEdit()
        self.cookie_file_edit.setPlaceholderText("선택 안 함")
        self.cookie_file_edit.setAccessibleName("쿠키 파일 경로")
        self.cookie_file_edit.setClearButtonEnabled(True)
        cookie_btn = QPushButton("찾기")
        cookie_btn.clicked.connect(self._pick_cookie_file)
        cookie_row.addWidget(self.cookie_file_edit, 1)
        cookie_row.addWidget(cookie_btn)
        login.addLayout(cookie_row)
        login.addStretch()

        network = page("네트워크")
        self.dpi_chk = None
        if bypass_supported():
            self.dpi_chk = OptionCheckBox("DPI 우회 사용")
            network.addWidget(self.dpi_chk)
            self.bypass_status = _label("", "hint", wrap=True)
            network.addWidget(self.bypass_status)
            self.dpi_chk.toggled.connect(self._update_bypass_controls)
        network.addWidget(_label("프록시 주소", "fieldLabel"))
        network.addWidget(_label("직접 입력한 주소가 자동 감지보다 우선합니다.", "hint", wrap=True))
        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("예: socks5://127.0.0.1:1080")
        self.proxy_edit.setAccessibleName("프록시 주소")
        self.proxy_edit.setClearButtonEnabled(True)
        network.addWidget(self.proxy_edit)
        self.geo_chk = OptionCheckBox("지역 제한 우회 (geo-bypass)")
        self.autoproxy_chk = OptionCheckBox("실행 중인 HTTP 프록시 자동 감지")
        network.addWidget(self.geo_chk)
        network.addWidget(self.autoproxy_chk)
        network.addStretch()
        footer = QHBoxLayout()
        note = QLabel("변경한 설정은 다음 다운로드부터 적용됩니다.")
        note.setObjectName("hint")
        note.setWordWrap(True)
        footer.addWidget(note, 1)
        close_btn = QPushButton("닫기")
        close_btn.setObjectName("accentBtn")
        close_btn.setDefault(True)
        close_btn.clicked.connect(self.adv.accept)
        footer.addWidget(close_btn)
        layout.addLayout(footer)
        self.adv.finished.connect(self._settings_finished)

    # ----- settings -----

    def _load_settings(self) -> None:
        default_dir = os.path.join(
            QStandardPaths.writableLocation(QStandardPaths.DownloadLocation), "Dawn"
        )
        self.folder_edit.setText(self.settings.value("outdir", "") or default_dir)
        self.parallel_combo.setCurrentIndex(max(0, min(3, int(self.settings.value("parallel", 2)) - 1)))
        self.worker.max_parallel = self.parallel_combo.currentData()
        bi = self.settings.value("cookie_browser", "")
        for i in range(self.browser_combo.count()):
            if (self.browser_combo.itemData(i) or "") == bi:
                self.browser_combo.setCurrentIndex(i)
        self.cookie_file_edit.setText(self.settings.value("cookie_file", ""))
        self.playlist_chk.setChecked(self.settings.value("playlist", False, type=bool))
        self.proxy_edit.setText(self.settings.value("proxy", ""))
        self.geo_chk.setChecked(self.settings.value("geo_bypass", False, type=bool))
        self.autoproxy_chk.setChecked(
            self.settings.value("autoproxy", True, type=bool)
        )
        self.auto_chk.setChecked(self.settings.value("auto_start", False, type=bool))
        self.sec_start.setText(self.settings.value("sec_start", ""))
        self.sec_end.setText(self.settings.value("sec_end", ""))
        self.subs_chk.setChecked(self.settings.value("subtitles", False, type=bool))
        self.dedup_chk.setChecked(self.settings.value("dedup", True, type=bool))
        self.clip_chk.setChecked(self.settings.value("clip_watch", False, type=bool))
        if self.dpi_chk is not None:
            self.dpi_chk.setChecked(self.settings.value("dpi_bypass", False, type=bool))
            self._update_bypass_controls()

    def _save_settings(self) -> None:
        self.settings.setValue("outdir", self.folder_edit.text())
        self.settings.setValue("mode", self._mode)
        key = "vquality" if self._mode == "video" else "aquality"
        self.settings.setValue(key, self.quality_combo.currentData())
        self.settings.setValue("cookie_browser", self.browser_combo.currentData() or "")
        self.settings.setValue("cookie_file", self.cookie_file_edit.text())
        self.settings.setValue("playlist", self.playlist_chk.isChecked())
        self.settings.setValue("auto_start", self.auto_chk.isChecked())
        self.settings.setValue("proxy", self.proxy_edit.text())
        self.settings.setValue("geo_bypass", self.geo_chk.isChecked())
        self.settings.setValue("autoproxy", self.autoproxy_chk.isChecked())
        if self.dpi_chk is None:
            self.settings.remove("dpi_bypass")
        else:
            self.settings.setValue("dpi_bypass", self.dpi_chk.isChecked())
        self.settings.setValue("sec_start", self.sec_start.text())
        self.settings.setValue("sec_end", self.sec_end.text())
        self.settings.setValue("subtitles", self.subs_chk.isChecked())
        self.settings.setValue("dedup", self.dedup_chk.isChecked())
        self.settings.setValue("clip_watch", self.clip_chk.isChecked())
        self.settings.setValue("parallel", self.parallel_combo.currentData())

    # ----- actions -----

    def _set_mode(self, mode: str) -> None:
        if self.quality_combo.count():
            if mode == self._mode:
                return
            old_key = "vquality" if self._mode == "video" else "aquality"
            self.settings.setValue(old_key, self.quality_combo.currentData())
        self._mode = mode
        self.btn_video.setChecked(mode == "video")
        self.btn_audio.setChecked(mode == "audio")
        self.quality_lbl.setText("화질" if mode == "video" else "음질")
        items = VIDEO_QUALITIES if mode == "video" else AUDIO_QUALITIES
        self.quality_combo.clear()
        for label, q in items:
            self.quality_combo.addItem(label, q)
        key = "vquality" if mode == "video" else "aquality"
        index = self.quality_combo.findData(self.settings.value(key, items[0][1]))
        self.quality_combo.setCurrentIndex(max(0, index))

    def _show_settings(self) -> None:
        self._auto_timer.stop()
        if self.dpi_chk is not None:
            self._update_bypass_controls()
        self.adv.open()

    def _settings_finished(self) -> None:
        self._save_settings()
        self._update_options_hint()
        self._on_url_changed()
        if self.compose_panel.isVisible():
            self.url_edit.setFocus()

    def _update_bypass_controls(self) -> None:
        enabled = self.dpi_chk.isChecked()
        self.proxy_edit.setEnabled(not enabled)
        self.autoproxy_chk.setEnabled(not enabled)
        self.bypass_status.setText(
            "SpoofDPI는 Dawn의 다운로드에만 적용되며 시스템 프록시는 변경하지 않습니다."
            if find_bypass_engine() else
            "우회 엔진을 찾지 못했습니다. 배포 앱을 다시 설치하거나 소스 환경의 엔진을 준비하세요."
        )

    def _update_options_hint(self) -> None:
        options = []
        if self.auto_chk.isChecked():
            options.append("붙여넣기 자동 시작")
        if self.clip_chk.isChecked():
            options.append("클립보드 감시 켜짐")
        if self.playlist_chk.isChecked():
            options.append("재생목록 전체")
        if self.subs_chk.isChecked():
            options.append("자막 저장")
        if self.sec_start.text() or self.sec_end.text():
            options.append(f"구간 {self.sec_start.text() or '0:00'} ~ {self.sec_end.text() or '끝'}")
        if self.browser_combo.currentData() or self.cookie_file_edit.text():
            options.append("로그인 쿠키 사용")
        if self.dpi_chk is not None and self.dpi_chk.isChecked():
            options.append("SpoofDPI 사용")
        elif self.proxy_edit.text():
            options.append("프록시 사용")
        self.options_hint.setText(" · ".join(options))
        self.options_hint.setVisible(bool(options))

    def _paste(self) -> None:
        self.view_tabs.setCurrentIndex(0)
        if not self.url_edit.append_links(_mime_text(QApplication.clipboard().mimeData())):
            self.feedback_lbl.setText("복사한 링크가 없어요. http:// 또는 https:// 링크를 복사하세요.")
            self.url_edit.setFocus()

    def _on_url_changed(self) -> None:
        self._auto_timer.stop()
        text = self.url_edit.toPlainText()
        self._input_urls = tuple(dict.fromkeys(_links_in(text)))
        count = len(self._input_urls)
        self.clear_input_btn.setVisible(bool(text))
        self.start_btn.setEnabled(count > 0)
        self.start_btn.setText(f"{count}개 다운로드" if count > 1 else "다운로드")
        if count:
            message = "Enter로 시작 · Shift+Enter로 줄바꿈"
        elif text.strip():
            message = "http:// 또는 https://로 시작하는 링크를 입력하세요."
        else:
            message = "여러 링크는 공백이나 줄바꿈으로 구분하세요."
        self.feedback_lbl.setText(message)

    def _schedule_auto_start(self) -> None:
        if self.auto_chk.isChecked() and self._input_urls:
            self._auto_timer.start()
            self.feedback_lbl.setText("잠시 후 다운로드를 시작합니다…")

    def _pick_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "저장 폴더 선택", self.folder_edit.text())
        if d:
            self.folder_edit.setText(d)

    def _pick_cookie_file(self) -> None:
        f, _ = QFileDialog.getOpenFileName(
            self, "cookies.txt 선택", "", "Cookie 파일 (*.txt);;모든 파일 (*)"
        )
        if f:
            self.cookie_file_edit.setText(f)

    def enqueue(self) -> None:
        self._auto_timer.stop()
        if not self._input_urls:
            self.feedback_lbl.setText("다운로드할 링크를 먼저 입력해 주세요.")
            self.url_edit.setFocus()
            return
        self._queue_links(self._input_urls, from_editor=True)
        self._save_settings()
        if self.compose_panel.isVisible():
            self.url_edit.setFocus()

    def _queue_links(self, urls: tuple[str, ...], *, from_editor: bool = False) -> None:
        active = []
        added = 0
        outdir = self.folder_edit.text().strip()
        output = _output_key(self._mode, self._job_quality()[1], outdir)
        for url in urls:
            if self._url_active((url, *output), reveal=from_editor):
                active.append(url)
                continue
            if not added:
                try:
                    os.makedirs(outdir, exist_ok=True)
                except OSError:
                    self.feedback_lbl.setText("저장 폴더를 만들 수 없어요. 저장 위치를 변경한 뒤 다시 시작하세요.")
                    return
            self._add_row(self._make_job(url, outdir))
            added += 1
        if added:
            if from_editor:
                self.url_edit.setPlainText("\n".join(active))
            self._update_summary()
            if from_editor and not active:
                latest = self.list.item(self.list.count() - 1)
                if latest.isHidden():
                    self._reset_queue_filter()
                self.list.scrollToItem(latest)
        if from_editor and self.view_tabs.isVisible():
            self.view_tabs.setCurrentIndex(1)
            self.list.setFocus()
        parts = [f"{added}개를 목록에 추가했어요."] if added else []
        if active:
            parts.append(f"이미 진행 중인 링크 {len(active)}개는 추가하지 않았어요.")
        self.feedback_lbl.setText(" ".join(parts))

    def _make_job(self, url: str, outdir: str) -> DownloadJob:
        codec_q = self._job_quality()
        bypass = self.dpi_chk is not None and self.dpi_chk.isChecked()
        return DownloadJob(
            url=url,
            mode=self._mode,
            outdir=outdir,
            quality=codec_q[0],
            audio_codec=codec_q[1],
            cookies=CookieConfig(
                browser=self.browser_combo.currentData(),
                cookie_file=self.cookie_file_edit.text().strip() or None,
            ),
            playlist=self._resolve_playlist(url),
            proxy=None if bypass else self.proxy_edit.text().strip() or None,
            dpi_bypass=bypass,
            auto_proxy=self.autoproxy_chk.isChecked() and not bypass,
            geo_bypass=self.geo_chk.isChecked(),
            section=self._parse_section(),
            subtitles=self.subs_chk.isChecked(),
            dedup=self.dedup_chk.isChecked(),
        )

    def _job_quality(self):
        """Combo data 'codec:q' for audio → (q, codec); video → (q, 'mp3')."""
        data = str(self.quality_combo.currentData() or "0")
        if self._mode == "audio" and ":" in data:
            codec, q = data.split(":", 1)
            return q, codec
        return data, "mp3"

    def _parse_section(self) -> "tuple | None":
        """Parse 'H:MM:SS'/'MM:SS'/'SS' fields into (start, end) seconds."""
        def to_sec(s: str):
            s = s.strip()
            if not s:
                return None
            parts = s.split(":")
            try:
                nums = [float(p) for p in parts]
            except ValueError:
                return None
            if len(nums) == 1:
                return nums[0]
            if len(nums) == 2:
                return nums[0] * 60 + nums[1]
            if len(nums) == 3:
                return nums[0] * 3600 + nums[1] * 60 + nums[2]
            return None

        start = to_sec(self.sec_start.text())
        end = to_sec(self.sec_end.text())
        if start is None and end is None:
            return None
        return (start or 0, end)  # end None = 영상 끝까지 (yt-dlp는 None 지원)

    def _clipboard_tick(self) -> None:
        if not self.clip_chk.isChecked():
            return
        text = QApplication.clipboard().text().strip()
        if text == self._last_clip or not text:
            return
        self._last_clip = text
        if next(_links_in(text), None) == text:
            self._queue_links((text,))

    def _notify_done(self, title: str) -> None:
        """OS toast when a job finishes; falls back to taskbar flash."""
        if self._tray.isSystemTrayAvailable():
            self._tray.showMessage(
                "Dawn — 다운로드 완료", title, QSystemTrayIcon.Information, 4000
            )
        else:
            QApplication.alert(self, 0)

    def _resolve_playlist(self, url: str) -> bool:
        if not is_playlist_url(url):
            return False
        if self.playlist_chk.isChecked():
            return True
        box = QMessageBox(self)
        box.setWindowTitle("재생목록 감지")
        box.setText("이 링크는 재생목록을 포함하고 있습니다.")
        box.setInformativeText("재생목록 전체를 받을까요, 이 영상만 받을까요?")
        all_btn = box.addButton("재생목록 전체", QMessageBox.AcceptRole)
        box.addButton("이 영상만", QMessageBox.RejectRole)
        box.setDefaultButton(all_btn)
        box.exec()
        return box.clickedButton() is all_btn

    def _url_active(self, key: tuple, *, reveal: bool = True) -> bool:
        for item, row in self._rows.values():
            if row.job.url == key[0] and row.status in ACTIVE_STATES and _job_key(row.job) == key:
                if reveal:
                    if item.isHidden():
                        self._reset_queue_filter()
                    self.list.setCurrentItem(item)
                    self.list.scrollToItem(item)
                return True
        return False

    def _select_visible(self) -> None:
        selection = QItemSelection()
        start = None
        count = self.list.count()
        for i in range(count + 1):
            if i < count and not self.list.item(i).isHidden():
                if start is None:
                    start = i
            elif start is not None:
                selection.select(self.list.model().index(start, 0), self.list.model().index(i - 1, 0))
                start = None
        self.list.selectionModel().select(selection, QItemSelectionModel.ClearAndSelect)

    @staticmethod
    def _count_action(action, count: int) -> None:
        # Keep the verb available separately from the dynamic menu count.
        if action.data() is None:
            action.setData(action.text())
        action.setText(f"{action.data()} ({count}개)")
        action.setEnabled(count > 0)

    def _update_selection(self) -> None:
        selected = 0
        counts = Counter()
        cancellable = 0
        for item in self.list.selectedItems():
            if item.isHidden():
                continue
            selected += 1
            row = self.list.itemWidget(item)
            counts[row.status] += 1
            cancellable += row.status in ACTIVE_STATES and row.cancel_btn.isEnabled()
        self.selection_lbl.setText(f"선택 {selected}개")
        self._count_action(self.deselect_action, selected)
        self._count_action(self.cancel_action, cancellable)
        self._count_action(self.retry_action, sum(counts[s] for s in RETRYABLE_STATES))
        self._count_action(self.remove_action, sum(counts[s] for s in TERMINAL_STATES))

    def _manage(self, operation: str) -> None:
        states = {"cancel": ACTIVE_STATES, "retry": RETRYABLE_STATES,
                  "remove": TERMINAL_STATES, "clear": CLEARABLE_STATES}[operation]

        def eligible(item, row):
            return (row.status in states
                    and (operation == "clear" or (not item.isHidden() and item.isSelected()))
                    and (operation != "cancel" or row.cancel_btn.isEnabled()))

        ids = [jid for jid, pair in self._rows.items() if eligible(*pair)]
        if not ids:
            return
        if operation == "retry":
            active = {_job_key(row.job) for _, row in self._rows.values() if row.status in ACTIVE_STATES}
            for jid in ids:
                row = self._rows[jid][1]
                key = _job_key(row.job)
                if key not in active:
                    active.add(key)
                    self._start_retry(jid, row)
            self._update_summary()
            return

        if operation == "cancel":
            title, prompt = "선택한 작업 취소", f"선택한 진행 작업 {len(ids)}개를 취소할까요?"
        elif operation == "remove":
            title, prompt = "선택한 작업 제거", f"선택한 종료 작업 {len(ids)}개를 목록에서 제거할까요?"
        else:
            title = "목록 전체 정리"
            prompt = f"숨겨진 항목을 포함해 전체 목록에서 완료·건너뜀·취소 작업 {len(ids)}개를 제거할까요?"
        if QMessageBox.question(self, title, f"{prompt}\n저장된 파일은 삭제하지 않습니다.",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        # A worker can finish while the confirmation is open. Never widen the
        # confirmed set or act on a job that is no longer selected/eligible.
        with QSignalBlocker(self.list):
            for jid in ids:
                pair = self._rows.get(jid)
                if pair and eligible(*pair):
                    item, row = pair
                    if operation == "cancel":
                        self._request_cancel(jid, row)
                    else:
                        self.list.takeItem(self.list.row(item))
                        del self._rows[jid]
        if operation == "cancel":
            self._update_selection()
        else:
            self._update_summary()

    def _update_summary(self) -> None:
        counts = Counter(row.status for _, row in self._rows.values())
        groups = (("진행", sum(counts[state] for state in ACTIVE_STATES)), ("완료", counts["done"]),
                  ("실패", counts["error"]), ("취소", counts["cancelled"]), ("건너뜀", counts["skipped"]))
        total = len(self._rows)
        self.count_badge.setText(str(total))
        self.view_tabs.setTabText(1, f"작업 목록 ({total})" if total else "작업 목록")
        self.summary_lbl.setText(" · ".join(f"{label} {n}" for label, n in groups if n) or "진행 중인 작업 없음")
        self._count_action(self.clear_action, sum(counts[state] for state in CLEARABLE_STATES))
        self._filter_queue()

    def _filter_queue(self) -> None:
        query = self.search_edit.text().strip().casefold()
        states = QUEUE_FILTERS[self.status_filter.currentIndex()][1]
        visible = 0
        with QSignalBlocker(self.list):
            for item, row in self._rows.values():
                match = (not states or row.status in states) and (
                    not query or query in row.title.text().casefold() or query in row.job.url.casefold()
                )
                if (not match or item.isHidden()) and item.isSelected():
                    item.setSelected(False)
                item.setHidden(not match)
                visible += match
        self._count_action(self.select_visible_action, visible)
        self._update_selection()
        self.stack.setCurrentIndex(1 if visible else 0)
        if not visible:
            filtered = bool(query or states)
            self.empty_title.setText("일치하는 작업이 없습니다" if filtered else "아직 다운로드가 없습니다")
            self.empty_hint.setText("검색어나 상태를 바꿔 보세요." if filtered else "링크를 추가하면 이곳에서 진행 상태를 확인할 수 있어요.")
            self.reset_btn.setVisible(filtered)

    def _reset_queue_filter(self) -> None:
        self.search_edit.clear()
        self.status_filter.setCurrentIndex(0)

    def _add_row(self, job: DownloadJob) -> None:
        job_id = self._next_id
        self._next_id += 1
        row = JobRow(job)
        item = QListWidgetItem()
        self.list.addItem(item)
        self.list.setItemWidget(item, row)
        row.ensurePolished()
        item.setSizeHint(QSize(0, row.sizeHint().height()))
        row.cancelRequested.connect(lambda jid=job_id: self._cancel(jid))
        row.retryRequested.connect(lambda jid=job_id: self._retry(jid))
        self._rows[job_id] = (item, row)
        self.worker.add(job_id, job)

    def _retry(self, job_id: int) -> None:
        pair = self._rows.get(job_id)
        if not pair or pair[0].isHidden() or pair[1].status not in (*RETRYABLE_STATES, "skipped"):
            return
        _item, row = pair
        if self._url_active(_job_key(row.job)):
            self.feedback_lbl.setText("같은 링크·형식의 작업이 이미 진행 중이에요.")
            return
        self._start_retry(job_id, row)
        self._update_summary()

    def _start_retry(self, job_id: int, row: JobRow) -> None:
        if row.status == "skipped":
            row.job = replace(row.job, dedup=False)
        row.set_state("wait")
        self.worker.add(job_id, row.job)

    def _cancel(self, job_id: int) -> None:
        item, row = self._rows[job_id]
        if not item.isHidden() and row.status in ACTIVE_STATES and row.cancel_btn.isEnabled():
            self._request_cancel(job_id, row)
            self._update_selection()

    def _request_cancel(self, job_id: int, row: JobRow) -> None:
        self.worker.cancel(job_id)
        row.cancel_btn.setEnabled(False)
        row.cancel_btn.setText("취소 중")

    def _open_row_folder(self, item: QListWidgetItem) -> None:
        row = self.list.itemWidget(item)
        if isinstance(row, JobRow):
            row._open_folder()

    # ----- drag & drop -----

    def dragEnterEvent(self, e) -> None:
        if next(_links_in(_mime_text(e.mimeData())), None):
            self._highlight_drop(True)
            e.acceptProposedAction()

    def _highlight_drop(self, active: bool) -> None:
        self.url_edit.setProperty("dropActive", active)
        self.url_edit.style().unpolish(self.url_edit)
        self.url_edit.style().polish(self.url_edit)
        self.url_edit.update()

    def dragLeaveEvent(self, e) -> None:
        self._highlight_drop(False)
        super().dragLeaveEvent(e)

    def dropEvent(self, e) -> None:
        self._highlight_drop(False)
        if self.url_edit.append_links(_mime_text(e.mimeData())):
            self.view_tabs.setCurrentIndex(0)
            self.url_edit.setFocus()
            e.acceptProposedAction()

    @Slot(int, dict)
    def _on_progress(self, job_id: int, d: dict) -> None:
        pair = self._rows.get(job_id)
        if not pair or pair[1].status in TERMINAL_STATES:
            return
        _, row = pair
        ev = d.get("event")
        title = d.get("title")
        if title and title != row.title.text():
            row.title.setText(title)
            if ev not in TERMINAL_STATES and self.search_edit.text().strip():
                self._filter_queue()
        if ev == "info":
            row.set_state("extract", d.get("message") or "")
        elif ev == "progress":
            if d.get("phase") == "postprocess":
                row.set_state("postprocess")
            else:
                row.set_progress(d.get("fraction"), d.get("speed"), d.get("eta"))
        elif ev == "title":
            thumb = d.get("thumb_data")
            if thumb:
                self._set_thumb(row, thumb)
        elif ev == "pp":
            row.set_state("postprocess")
        elif ev in TERMINAL_STATES:
            detail = d.get("message") or ""
            if ev == "error":
                detail = detail or "다운로드하지 못했어요. 다시 시도해 주세요."
                row.setToolTip(detail)
            row.set_state(ev, detail)
            self.history.record(row.job, row.title.text(), ev)
            if ev == "done":
                self._notify_done(row.title.text())
            self._update_summary()
        elif ev == "warn":
            row.setToolTip(d.get("message") or "")

    def _set_thumb(self, row: JobRow, data: bytes) -> None:
        """Decode artwork already fetched through the job's network route."""
        pm = QPixmap()
        pm.loadFromData(data)
        if pm.isNull():
            return
        side = min(pm.width(), pm.height())
        pm = pm.copy((pm.width() - side) // 2, (pm.height() - side) // 2, side, side)
        pm = pm.scaled(64, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        pm.setDevicePixelRatio(2)
        row.icon.setPixmap(pm)

    # ----- lifecycle -----

    def closeEvent(self, e) -> None:
        self._save_settings()
        self.worker.stop()
        shutdown_bypass()
        if not self.worker.wait(3000):
            self.worker.terminate()
            self.worker.wait(1000)
        super().closeEvent(e)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("Dawn")
    app.setWindowIcon(QIcon(_res("icon.png")))
    w = MainWindow()
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
