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
    QRectF,
    QSettings,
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
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .bypass import find_bypass_engine, is_admin, shutdown_bypass
from .downloader import CookieConfig, DownloadJob, run_job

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
STATUS_COLOR = {
    "done": "#28734D",
    "error": "#B63832",
    "cancelled": "#726D66",
    "skipped": "#726D66",
}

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
        painter.setPen(QPen(QColor("#736F66"), 1.5))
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
        painter.setPen(QPen(QColor("#B84E23" if checked or self.hasFocus() else "#C8C2B7"), 1.5))
        painter.setBrush(QColor("#B84E23" if checked else "#FFFFFF"))
        painter.drawRoundedRect(QRectF(rect).adjusted(1, 1, -1, -1), 5, 5)
        if checked:
            painter.setPen(QPen(QColor("#FFFFFF"), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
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
        self._last_emit = {}
        self.max_parallel = 2
        self._running = 0
        self._cv = threading.Condition()
        from concurrent.futures import ThreadPoolExecutor

        self._pool = ThreadPoolExecutor(max_workers=8)

    def _emit(self, job_id: int, d: dict) -> None:
        """Throttle 'progress' to ~80ms/job; lifecycle events always pass."""
        import time

        if d.get("event") == "progress" and d.get("phase") != "postprocess":
            now = time.monotonic()
            if (d.get("fraction") or 0) < 1.0 and now - self._last_emit.get(job_id, 0) < 0.08:
                return
            self._last_emit[job_id] = now
        self.progressed.emit(job_id, d)

    def add(self, job_id: int, job: DownloadJob) -> None:
        with self._lock:
            self._cancels[job_id] = threading.Event()
        self.q.put((job_id, job))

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
            job_id, job = item
            ev = self._cancels.get(job_id)
            if ev is None or ev.is_set():
                with self._cv:
                    self._running -= 1
                    self._cv.notify()
                if ev is not None:
                    self.progressed.emit(job_id, {"event": "cancelled"})
                continue
            self._pool.submit(self._run_one, job_id, job, ev)

    def _run_one(self, job_id: int, job: DownloadJob, ev: threading.Event) -> None:
        try:
            run_job(job, lambda d, jid=job_id: self._emit(jid, d), ev)
        finally:
            with self._cv:
                self._running -= 1
                self._cv.notify()
            with self._lock:
                self._cancels.pop(job_id, None)


# ---------------------------------------------------------------------------
# One row = one download job
# ---------------------------------------------------------------------------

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
        top.addWidget(self.retry_btn)
        top.addWidget(self.folder_btn)
        top.addWidget(self.cancel_btn)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(8)
        lay.addLayout(top)
        lay.addWidget(self.bar)

        self.folder_btn.clicked.connect(self._open_folder)
        self.set_state("wait")

    def _open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.job.outdir))

    def set_state(self, status: str, detail: str = "") -> None:
        self.status = status
        text = f"{self.output_format} · {STATUS_TEXT.get(status, status)}"
        if detail:
            text = f"{text} — {detail}"
        self.status_lbl.setText(text)
        color = STATUS_COLOR.get(status)
        self.status_lbl.setStyleSheet(f"color: {color};" if color else "")
        self.bar.setStyleSheet(f"QProgressBar::chunk {{ background: {color}; }}" if color else "")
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
        if status in ("done", "error", "cancelled", "skipped"):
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
        self.resize(700, 670)
        self.setMinimumSize(480, 550)
        self.setAcceptDrops(True)
        self.settings = QSettings("Dawn", "Dawn")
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
        self._update_summary()
        self._update_options_hint()
        self._on_url_changed()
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
        lay = QVBoxLayout(root)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(12)
        brand = QLabel()
        brand.setObjectName("brandMark")
        brand.setFixedSize(46, 46)
        brand.setAlignment(Qt.AlignCenter)
        logo = QPixmap(_res("mascot.png")).scaled(92, 92, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        logo.setDevicePixelRatio(2)
        brand.setPixmap(logo)
        header.addWidget(brand)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("Dawn")
        title.setObjectName("appTitle")
        sub = QLabel("영상 · 음원 다운로더")
        sub.setObjectName("appSub")
        title_col.addWidget(title)
        title_col.addWidget(sub)
        header.addLayout(title_col)
        header.addStretch()
        self.adv_btn = QPushButton("설정")
        self.adv_btn.setToolTip("다운로드 옵션 · 로그인 · 네트워크")
        self.adv_btn.clicked.connect(self._show_settings)
        header.addWidget(self.adv_btn)
        lay.addLayout(header)

        card = QFrame()
        card.setObjectName("downloadCard")
        composer = QVBoxLayout(card)
        composer.setContentsMargins(18, 14, 18, 16)
        composer.setSpacing(10)
        input_header = QHBoxLayout()
        heading = QLabel("다운로드 링크")
        heading.setObjectName("sectionTitle")
        input_header.addWidget(heading)
        input_header.addStretch()
        self.clear_input_btn = QPushButton("비우기")
        self.clear_input_btn.setObjectName("textBtn")
        self.clear_input_btn.setAccessibleName("입력한 링크 비우기")
        self.clear_input_btn.setToolTip("입력만 비웁니다. 다운로드 목록은 그대로 유지됩니다.")
        input_header.addWidget(self.clear_input_btn)
        paste_btn = QPushButton("붙여넣기")
        paste_btn.setObjectName("pasteBtn")
        paste_key = QKeySequence(QKeySequence.StandardKey.Paste).toString(QKeySequence.NativeText)
        paste_btn.setToolTip(f"복사한 링크를 입력 끝에 추가 ({paste_key})")
        paste_btn.clicked.connect(self._paste)
        input_header.addWidget(paste_btn)
        composer.addLayout(input_header)

        self.url_edit = LinkInput()
        self.url_edit.setObjectName("urlInput")
        self.url_edit.setPlaceholderText("https:// 링크를 붙여넣거나 이 창으로 끌어오세요.")
        self.url_edit.setAccessibleName("다운로드할 링크")
        self.url_edit.setAccessibleDescription("Enter로 다운로드, Shift+Enter로 줄바꿈")
        self.url_edit.setTabChangesFocus(True)
        self.url_edit.setAcceptDrops(False)
        self.url_edit.setFixedHeight(68)
        self.url_edit.textChanged.connect(self._on_url_changed)
        self.url_edit.submitted.connect(self.enqueue)
        self.url_edit.linksInserted.connect(self._schedule_auto_start)
        self.clear_input_btn.clicked.connect(self.url_edit.clear)
        self.clear_input_btn.clicked.connect(self.url_edit.setFocus)
        heading.setBuddy(self.url_edit)
        composer.addWidget(self.url_edit)

        formats = QGridLayout()
        formats.setHorizontalSpacing(16)
        formats.setVerticalSpacing(4)
        formats.setColumnStretch(0, 1)
        formats.setColumnStretch(1, 1)
        mode_lbl = QLabel("저장 형식")
        mode_lbl.setObjectName("fieldLabel")
        formats.addWidget(mode_lbl, 0, 0)
        segments = QFrame()
        segments.setObjectName("modeSwitch")
        segment_layout = QHBoxLayout(segments)
        segment_layout.setContentsMargins(3, 3, 3, 3)
        segment_layout.setSpacing(2)
        self.btn_video = QPushButton("영상 · MP4")
        self.btn_audio = QPushButton("음원")
        self.btn_video.setToolTip("소리가 포함된 MP4 영상")
        self.btn_audio.setToolTip("MP3 · M4A · FLAC 음원")
        for button in (self.btn_video, self.btn_audio):
            button.setObjectName("modeBtn")
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setMinimumHeight(32)
            segment_layout.addWidget(button, 1)
        self.btn_video.clicked.connect(lambda: self._set_mode("video"))
        self.btn_audio.clicked.connect(lambda: self._set_mode("audio"))
        mode_lbl.setBuddy(self.btn_video)
        formats.addWidget(segments, 1, 0)
        self.quality_lbl = QLabel("화질")
        self.quality_lbl.setObjectName("fieldLabel")
        self.quality_combo = Dropdown()
        self.quality_combo.setAccessibleName("저장 화질 또는 음질")
        self.quality_combo.setMinimumHeight(38)
        self.quality_lbl.setBuddy(self.quality_combo)
        formats.addWidget(self.quality_lbl, 0, 1)
        formats.addWidget(self.quality_combo, 1, 1)
        composer.addLayout(formats)

        folder_row = QHBoxLayout()
        folder_lbl = QLabel("저장 위치")
        folder_lbl.setObjectName("fieldLabel")
        self.folder_edit = QLineEdit()
        self.folder_edit.setObjectName("folderPath")
        self.folder_edit.setReadOnly(True)
        self.folder_edit.setAccessibleName("저장 폴더 경로")
        self.folder_edit.textChanged.connect(self.folder_edit.setToolTip)
        folder_lbl.setBuddy(self.folder_edit)
        folder_btn = QPushButton("변경…")
        folder_btn.setObjectName("textBtn")
        folder_btn.setAccessibleName("저장 위치 변경")
        folder_btn.clicked.connect(self._pick_folder)
        folder_row.addWidget(folder_lbl)
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(folder_btn)
        composer.addLayout(folder_row)
        self.options_hint = ElidedLabel()
        self.options_hint.setObjectName("hint")
        composer.addWidget(self.options_hint)

        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFixedHeight(1)
        composer.addWidget(divider)
        actions = QHBoxLayout()
        actions.setSpacing(12)
        self.feedback_lbl = QLabel()
        self.feedback_lbl.setObjectName("hint")
        self.feedback_lbl.setWordWrap(True)
        actions.addWidget(self.feedback_lbl, 1)
        self.start_btn = QPushButton("다운로드")
        self.start_btn.setObjectName("accentBtn")
        self.start_btn.setMinimumSize(120, 40)
        self.start_btn.clicked.connect(self.enqueue)
        actions.addWidget(self.start_btn)
        composer.addLayout(actions)
        lay.addWidget(card)

        q_row = QHBoxLayout()
        queue_title = QLabel("다운로드 목록")
        queue_title.setObjectName("sectionTitle")
        queue_title.setMinimumHeight(30)
        self.summary_lbl = ElidedLabel()
        self.summary_lbl.setObjectName("appSub")
        self.clear_btn = QPushButton("완료 항목 정리")
        self.clear_btn.setObjectName("textBtn")
        self.clear_btn.setToolTip("완료·건너뜀·취소 항목만 목록에서 제거합니다. 파일은 삭제하지 않습니다.")
        self.clear_btn.clicked.connect(self._clear_finished)
        q_row.addWidget(queue_title)
        q_row.addWidget(self.summary_lbl, 1)
        q_row.addWidget(self.clear_btn)
        queue_layout = QVBoxLayout()
        queue_layout.setSpacing(6)
        queue_layout.addLayout(q_row)

        self.list = QListWidget()
        self.list.setSpacing(3)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.itemDoubleClicked.connect(self._open_row_folder)
        self.stack = QStackedWidget()
        empty_page = QFrame()
        empty_page.setObjectName("emptyPage")
        ep = QVBoxLayout(empty_page)
        ep.setContentsMargins(16, 16, 16, 16)
        ep.setSpacing(8)
        ep.addStretch()
        empty_title = QLabel("아직 다운로드가 없어요")
        empty_title.setObjectName("emptyTitle")
        empty_title.setAlignment(Qt.AlignCenter)
        empty_txt = QLabel("다운로드를 시작하면 진행 상태와 저장 결과가 여기에 표시됩니다.")
        empty_txt.setObjectName("hint")
        empty_txt.setAlignment(Qt.AlignCenter)
        empty_txt.setWordWrap(True)
        ep.addWidget(empty_title)
        ep.addWidget(empty_txt)
        ep.addStretch()
        self.stack.addWidget(empty_page)
        self.stack.addWidget(self.list)
        queue_layout.addWidget(self.stack, 1)
        lay.addLayout(queue_layout, 1)

        focus_shortcut = QShortcut(QKeySequence("Ctrl+L"), self)
        focus_shortcut.activated.connect(self.url_edit.setFocus)
        focus_shortcut.activated.connect(self.url_edit.selectAll)
        paste_shortcut = QShortcut(QKeySequence.StandardKey.Paste, self)
        paste_shortcut.activated.connect(self._paste)
        self.setCentralWidget(root)
        self._build_settings()
        self.setStyleSheet(
            """
            QWidget { color: #302D29; font-size: 13px; }
            QMainWindow, #window, QDialog { background: #F8F6F2; }
            QLabel { background: transparent; }
            #appTitle { color: #3E3026; font-size: 25px; font-weight: 700; }
            #brandMark { background: #F8E8C9; border-radius: 14px; }
            #sectionTitle { font-size: 16px; font-weight: 700; }
            #fieldLabel { color: #5E554B; font-size: 12px; font-weight: 600; }
            #appSub, #hint, #statusLbl { color: #6B655E; font-size: 12px; }
            #downloadCard, #jobRow {
                background: #FFFFFF; border: 1px solid #E1DCD4; border-radius: 14px;
            }
            #divider { background: #ECE7E0; }
            QLineEdit, QComboBox, QPlainTextEdit {
                background: #FFFFFF; border: 1px solid #D7D0C6; border-radius: 8px;
                padding: 7px 10px; selection-background-color: #F6D7C0;
                selection-color: #282620; placeholder-text-color: #756F68;
            }
            QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus { border-color: #A94720; }
            #urlInput { background: #FFFEFC; font-size: 14px; }
            #folderPath { background: transparent; border: 1px solid transparent; color: #5E554B; padding: 4px; }
            #folderPath:focus { border-color: #A94720; }
            QComboBox { padding-right: 26px; }
            QComboBox::drop-down { border: none; width: 24px; }
            QComboBox::down-arrow { image: none; }
            QComboBox QAbstractItemView {
                background: #FFFFFF; color: #282620;
                selection-background-color: #F6E9DD; selection-color: #282620;
            }
            QPushButton {
                background: #FFFFFF; border: 1px solid #D7D0C6; border-radius: 8px;
                padding: 6px 12px; font-weight: 500;
            }
            QPushButton:hover { background: #F1F0EB; border-color: #AAA59B; }
            QPushButton:pressed { background: #E8E5DE; }
            QPushButton:focus { border: 1px solid #B84E23; }
            QPushButton:disabled { color: #938E84; border-color: #E4E2DC; background: #F1F0EC; }
            #pasteBtn { color: #874320; background: #FAEFE4; border-color: #EDDBC9; }
            #pasteBtn:hover { background: #F4E4D3; border-color: #CCAF92; }
            #pasteBtn:focus { border-color: #B84E23; }
            #modeSwitch { background: #F1EEE9; border-radius: 10px; }
            #modeBtn { background: transparent; border-color: transparent; color: #625B54; padding: 4px 8px; }
            #modeBtn:checked { color: #813718; background: #FFFFFF; border-color: #D9C8B8; font-weight: 600; }
            #modeBtn:focus { border-color: #B84E23; }
            #accentBtn { background: #A94720; color: #FFFFFF; border-color: #A94720; font-weight: 600; }
            #accentBtn:hover { background: #9E401C; border-color: #9E401C; }
            #accentBtn:pressed { background: #833316; }
            #accentBtn:focus { border: 2px solid #713015; }
            #accentBtn:disabled { background: #F4E7DD; border-color: #F4E7DD; color: #9B735B; }
            #textBtn { background: transparent; border-color: transparent; color: #715038; }
            #textBtn:hover, #textBtn:focus { background: #F4ECE2; border-color: #DBC7B3; }
            #textBtn:disabled { color: #8C867F; }
            QListWidget { background: transparent; border: none; outline: none; }
            QListWidget::item { border: none; }
            QListWidget::item:selected { background: #F6E9DD; border-radius: 14px; }
            #emptyPage { background: #F3F0EA; border: 1px dashed #CEC5B9; border-radius: 14px; }
            #emptyTitle { color: #574B3F; font-size: 15px; font-weight: 600; }
            #jobTitle { font-weight: 600; }
            #mediaBadge { color: #775035; background: #F8EDDF; border-radius: 9px; font-size: 11px; font-weight: 700; }
            QProgressBar { border: none; border-radius: 2px; background: #EEEAE4; }
            QProgressBar::chunk { border-radius: 2px; background: #A94720; }
            QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }
            QScrollBar:vertical { background: transparent; width: 10px; margin: 4px 1px; }
            QScrollBar::handle:vertical { background: #C9C3B9; border-radius: 4px; min-height: 32px; }
            QScrollBar::handle:vertical:hover { background: #A69C8E; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; border: none; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
            QTabWidget::pane { background: #FFFFFF; border: 1px solid #E4E2DC; border-radius: 10px; }
            QTabBar::tab {
                background: transparent; border: none; border-bottom: 2px solid transparent;
                padding: 12px 18px; color: #736F66;
            }
            QTabBar::tab:selected { color: #983F1C; border-bottom-color: #B84E23; font-weight: 600; }
            QTabBar::tab:hover { background: #F6EDE2; }
            QCheckBox { spacing: 12px; padding: 6px 0; }
            QCheckBox::indicator { width: 20px; height: 20px; border: none; background: transparent; image: none; }
            QToolTip { background: #282620; color: #FFFFFF; border: none; padding: 8px; }
            """
        )
        self._set_mode(self.settings.value("mode", "video"))

    def _build_settings(self) -> None:
        self.adv = QDialog(self)
        self.adv.setWindowTitle("Dawn 설정")
        self.adv.resize(560, 520)
        self.adv.setMinimumSize(500, 440)
        layout = QVBoxLayout(self.adv)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)
        settings_title = QLabel("내게 맞게 설정")
        settings_title.setObjectName("sectionTitle")
        layout.addWidget(settings_title)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        def page(title):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            inner = QWidget()
            column = QVBoxLayout(inner)
            column.setContentsMargins(20, 20, 20, 20)
            column.setSpacing(12)
            scroll.setWidget(inner)
            tabs.addTab(scroll, title)
            return column

        download = page("다운로드")
        self.auto_chk = OptionCheckBox("붙여넣거나 끌어온 링크 자동 다운로드")
        self.auto_chk.setToolTip("켜면 링크를 추가한 뒤 0.7초 후 시작합니다. 직접 입력할 때는 시작하지 않습니다.")
        self.auto_chk.toggled.connect(lambda _: self._auto_timer.stop())
        self.playlist_chk = OptionCheckBox("재생목록 링크는 항상 전체 다운로드")
        self.subs_chk = OptionCheckBox("자막도 저장 (한국어 / 영어 .srt)")
        self.dedup_chk = OptionCheckBox("같은 형식으로 이미 받은 항목 건너뛰기")
        self.clip_chk = OptionCheckBox("클립보드 감시 · 링크 복사 시 바로 다운로드")
        for control in (self.auto_chk, self.playlist_chk, self.subs_chk, self.dedup_chk, self.clip_chk):
            download.addWidget(control)
        section_lbl = QLabel("일부만 받기 · 비워두면 전체 저장")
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
        self.dpi_chk = OptionCheckBox("DPI 검열 우회 사용")
        network.addWidget(self.dpi_chk)
        if sys.platform == "win32":
            explanation = (
                "GoodbyeDPI로 패킷을 분할하고 DNS 요청을 1.1.1.1로 보냅니다.\n"
                "관리자 권한 필요 · 실행 중 다른 앱의 네트워크에도 영향을 줄 수 있어요."
            )
        else:
            explanation = (
                "SpoofDPI로 TLS 패킷 분할 + 암호화 DNS(1.1.1.1)를 사용합니다.\n"
                "Dawn의 다운로드에만 적용되며 시스템 프록시 설정은 바꾸지 않습니다."
            )
        dpi_description = QLabel(explanation + "\nIP 차단·로그인 제한은 해결하지 못할 수 있습니다.")
        dpi_description.setObjectName("hint")
        dpi_description.setWordWrap(True)
        network.addWidget(dpi_description)
        self.bypass_status = QLabel()
        self.bypass_status.setObjectName("hint")
        self.bypass_status.setWordWrap(True)
        network.addWidget(self.bypass_status)
        self.admin_btn = QPushButton("관리자 권한으로 다시 열기")
        self.admin_btn.clicked.connect(self._restart_admin)
        network.addWidget(self.admin_btn)
        proxy_lbl = QLabel("우회를 끄면 아래 프록시 설정을 사용합니다.\n직접 입력한 프록시가 자동 감지보다 우선합니다.")
        proxy_lbl.setWordWrap(True)
        proxy_lbl.setObjectName("hint")
        network.addWidget(proxy_lbl)
        network.addWidget(QLabel("프록시 주소"))
        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("예: socks5://127.0.0.1:1080")
        self.proxy_edit.setAccessibleName("프록시 주소")
        self.proxy_edit.setClearButtonEnabled(True)
        network.addWidget(self.proxy_edit)
        self.geo_chk = OptionCheckBox("지역 제한 우회 (geo-bypass)")
        self.autoproxy_chk = OptionCheckBox("실행 중인 HTTP 프록시 자동 감지")
        network.addWidget(self.geo_chk)
        network.addWidget(self.autoproxy_chk)
        self.dpi_chk.toggled.connect(self._update_bypass_controls)
        network.addStretch()
        footer = QHBoxLayout()
        note = QLabel("변경한 설정은 다음 다운로드부터 적용됩니다.")
        note.setObjectName("hint")
        note.setWordWrap(True)
        footer.addWidget(note, 1)
        close_btn = QPushButton("확인")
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
        self._update_bypass_controls()
        self.adv.open()

    def _settings_finished(self) -> None:
        self._save_settings()
        self._update_options_hint()
        self._on_url_changed()
        self.url_edit.setFocus()

    def _update_bypass_controls(self) -> None:
        enabled = self.dpi_chk.isChecked()
        self.proxy_edit.setEnabled(not enabled)
        self.autoproxy_chk.setEnabled(not enabled)
        self.admin_btn.setVisible(sys.platform == "win32" and not is_admin())
        engine = find_bypass_engine()
        if not engine:
            text = "우회 엔진 없음 · 앱을 다시 설치하거나 개발 환경에서 scripts/fetch_bypass.py를 실행하세요."
        elif sys.platform == "win32" and not is_admin():
            text = "엔진 준비됨 · 우회 사용 전 관리자 권한으로 다시 열어 주세요."
        else:
            text = "엔진 준비됨 · 다운로드할 때 시작하고 작업이 끝나면 종료합니다."
        self.bypass_status.setText(text)

    def _restart_admin(self) -> None:
        if sys.platform != "win32" or is_admin():
            return
        if any(row.status in ACTIVE_STATES for _, row in self._rows.values()):
            QMessageBox.information(self, "작업 진행 중", "다운로드가 끝나거나 취소된 뒤 다시 열어 주세요.")
            return
        import ctypes
        import subprocess
        from ctypes import wintypes

        self._save_settings()
        self.settings.sync()
        args = [] if getattr(sys, "frozen", False) else [
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
        ]
        shell_execute = ctypes.windll.shell32.ShellExecuteW
        shell_execute.argtypes = [
            wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
            wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int,
        ]
        shell_execute.restype = ctypes.c_void_p
        # A restarted onefile app must unpack its own resources before this
        # instance exits and removes its temporary bundle (PyInstaller >= 6.9).
        previous_reset = os.environ.get("PYINSTALLER_RESET_ENVIRONMENT")
        os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        try:
            result = shell_execute(None, "runas", sys.executable, subprocess.list2cmdline(args), None, 1)
        finally:
            if previous_reset is None:
                os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT", None)
            else:
                os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = previous_reset
        if not result or result <= 32:
            QMessageBox.warning(self, "관리자 권한 요청", "권한 요청이 취소되었거나 실행하지 못했습니다. 현재 창은 유지합니다.")
            return
        self.adv.accept()
        self.close()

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
        if self.dpi_chk.isChecked():
            options.append("DPI 우회 · " + ("GoodbyeDPI" if sys.platform == "win32" else "SpoofDPI"))
        elif self.proxy_edit.text():
            options.append("프록시 사용")
        self.options_hint.setText(" · ".join(options))
        self.options_hint.setVisible(bool(options))

    def _paste(self) -> None:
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
        self.url_edit.setFocus()

    def _queue_links(self, urls: tuple[str, ...], *, from_editor: bool = False) -> None:
        active = []
        added = 0
        outdir = self.folder_edit.text().strip()
        for url in urls:
            if self._url_active(url):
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
            if not active:
                self.list.scrollToBottom()
        parts = [f"{added}개를 목록에 추가했어요."] if added else []
        if active:
            parts.append(f"이미 진행 중인 링크 {len(active)}개는 추가하지 않았어요.")
        self.feedback_lbl.setText(" ".join(parts))

    def _make_job(self, url: str, outdir: str) -> DownloadJob:
        codec_q = self._job_quality()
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
            proxy=None if self.dpi_chk.isChecked() else self.proxy_edit.text().strip() or None,
            dpi_bypass=self.dpi_chk.isChecked(),
            auto_proxy=self.autoproxy_chk.isChecked() and not self.dpi_chk.isChecked(),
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

    def _url_active(self, url: str, job: DownloadJob | None = None) -> bool:
        mode = job.mode if job else self._mode
        codec = job.audio_codec if job else self._job_quality()[1]
        outdir = os.path.normcase(os.path.realpath(job.outdir if job else self.folder_edit.text().strip()))
        for item, row in self._rows.values():
            if (
                row.job.url == url
                and row.status in ACTIVE_STATES
                and row.job.mode == mode
                and (mode == "video" or row.job.audio_codec == codec)
                and os.path.normcase(os.path.realpath(row.job.outdir)) == outdir
            ):
                self.list.setCurrentItem(item)
                self.list.scrollToItem(item)
                return True
        return False

    def _clear_finished(self) -> None:
        for job_id, (item, row) in list(self._rows.items()):
            if row.status in CLEARABLE_STATES:
                self.list.takeItem(self.list.row(item))
                del self._rows[job_id]
        self._update_summary()

    def _update_summary(self) -> None:
        counts = Counter(row.status for _, row in self._rows.values())
        groups = (("진행", sum(counts[state] for state in ACTIVE_STATES)), ("완료", counts["done"]),
                  ("실패", counts["error"]), ("취소", counts["cancelled"]), ("건너뜀", counts["skipped"]))
        self.summary_lbl.setText(" · ".join(f"{label} {n}" for label, n in groups if n))
        self.stack.setCurrentIndex(1 if counts else 0)
        self.clear_btn.setVisible(bool(counts))
        self.clear_btn.setEnabled(any(counts[state] for state in CLEARABLE_STATES))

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
        if not pair:
            return
        _item, row = pair
        if self._url_active(row.job.url, row.job):
            self.feedback_lbl.setText("같은 링크·형식의 작업이 이미 진행 중이에요.")
            return
        if row.status == "skipped":
            row.job = replace(row.job, dedup=False)
        row.set_state("wait")
        self.worker.add(job_id, row.job)
        self._update_summary()

    def _cancel(self, job_id: int) -> None:
        self.worker.cancel(job_id)
        if job_id in self._rows:
            row = self._rows[job_id][1]
            row.cancel_btn.setEnabled(False)
            row.cancel_btn.setText("취소 중")

    def _open_row_folder(self, item: QListWidgetItem) -> None:
        row = self.list.itemWidget(item)
        if isinstance(row, JobRow):
            row._open_folder()

    # ----- drag & drop -----

    def dragEnterEvent(self, e) -> None:
        if next(_links_in(_mime_text(e.mimeData())), None):
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        if self.url_edit.append_links(_mime_text(e.mimeData())):
            e.acceptProposedAction()

    @Slot(int, dict)
    def _on_progress(self, job_id: int, d: dict) -> None:
        pair = self._rows.get(job_id)
        if not pair:
            return
        _, row = pair
        ev = d.get("event")
        if ev == "info":
            row.set_state("extract", d.get("message") or "")
        elif ev == "progress":
            if d.get("title"):
                row.title.setText(d["title"])
            if d.get("phase") == "postprocess":
                row.set_state("postprocess")
            else:
                row.set_progress(d.get("fraction"), d.get("speed"), d.get("eta"))
        elif ev == "title":
            row.title.setText(d.get("title") or row.title.text())
            thumb = d.get("thumb_data")
            if thumb:
                self._set_thumb(row, thumb)
        elif ev == "pp":
            row.set_state("postprocess")
        elif ev in ("done", "skipped", "cancelled", "error"):
            detail = d.get("message") or ""
            if ev == "error":
                detail = detail or "다운로드하지 못했어요. 다시 시도해 주세요."
                row.setToolTip(detail)
            row.set_state(ev, detail)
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
