"""Opt-in local summaries of finished attempts; never a download queue."""
import json
import os
import re
from datetime import datetime, timezone
from pathlib import PurePath

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from .downloader import DownloadJob
from .results import inside_folder, result_label, reveal_output
from .theme import STYLESHEET

_ENABLED = "history/enabled"
_RESULTS = "history/resultsV1"
_PATHS = "history/rememberResultPath"
_LIMIT = 100
_STATUS = {"done": "완료", "skipped": "건너뜀", "cancelled": "취소", "error": "실패"}
_FORMATS = {"mp4", "mp3", "m4a", "flac"}
_FIELDS = {"title", "timestamp", "status", "format", "destination"}
_WITH_TARGET = _FIELDS | {"result_path", "result_kind"}
_LINK = re.compile(r"://|//[^\s/]|www\.|\b(?:[\w-]+\.)+[a-z]{2,}\b|\b(?:mailto|data|magnet):", re.I)
_INVALID_TEXT = re.compile(r"[\x00\ud800-\udfff]")


def _local_dir(value):
    return (isinstance(value, str) and os.path.isabs(value) and not value.startswith(("//", "\\\\"))
            and (os.name != "nt" or os.path.splitdrive(value)[0].endswith(":"))
            and not _INVALID_TEXT.search(value) and "://" not in value)


def _valid(row):
    if (not isinstance(row, dict) or not _FIELDS <= row.keys() <= _WITH_TARGET
            or not all(isinstance(row[k], str) and not _INVALID_TEXT.search(row[k]) for k in _FIELDS)):
        return False
    if row["status"] not in _STATUS or row["format"] not in _FORMATS or _LINK.search(row["title"]):
        return False
    if row["destination"] and not _local_dir(row["destination"]):
        return False
    try:
        return datetime.fromisoformat(row["timestamp"]).tzinfo is not None
    except ValueError:
        return False


def _safe_target(path, kind, destination):
    if kind not in ("file", "directory") or not destination or not _local_dir(path):
        return False
    if ".." in path and ".." in PurePath(path).parts:
        return False  # relpath would hide components of the original stored filename.
    try:
        relative = os.path.relpath(path, destination)
    except ValueError:  # Different drives on Windows.
        return False
    stem = os.path.splitext(relative)[0] if kind == "file" else relative
    return not _LINK.search(stem) and not any(c in relative for c in "?#=") and inside_folder(path, destination)


def _time(row):
    try:
        return datetime.fromisoformat(row["timestamp"]).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        return row["timestamp"]


class HistoryDialog(QDialog):
    def __init__(self, settings: QSettings, parent: QWidget):
        super().__init__(parent)
        self.settings = settings
        self.enabled = str(settings.value(_ENABLED, False)).lower() == "true"
        self.remember_paths = self.enabled and str(settings.value(_PATHS, False)).lower() == "true"
        self.setWindowTitle("다운로드 기록")
        self.setStyleSheet(STYLESHEET)
        self.resize(610, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        header = QHBoxLayout()
        layout.addLayout(header)
        header.addWidget(QLabel("다운로드 기록", objectName="panelTitle"))
        header.addStretch()
        self.consent = QPushButton("파일 경로도 기록")
        self.consent.setToolTip("앞으로 완료되는 항목의 실제 파일명을 이 기기에 보관합니다.")
        self.consent.clicked.connect(self._enable_paths)
        header.addWidget(self.consent)
        self.toggle = QPushButton(objectName="historyToggle")
        self.toggle.clicked.connect(self._toggle)
        header.addWidget(self.toggle)
        disclosure = QLabel("기록을 켜면 끝난 작업의 제목, 시각, 결과, 형식과 이 기기의 저장 경로(파일명 포함)를 최대 100개 보관합니다. 원본 주소와 오류 내용은 저장하지 않습니다.", objectName="hint")
        disclosure.setWordWrap(True)
        layout.addWidget(disclosure)
        self.summary = QLabel(objectName="fieldLabel")
        layout.addWidget(self.summary)
        self.list = QListWidget(objectName="historyList")
        self.list.setAccessibleName("최근 다운로드 기록")
        self.list.setSpacing(2)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.itemActivated.connect(self._details)
        self.list.itemSelectionChanged.connect(self._selection)
        layout.addWidget(self.list, 1)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.details = QPushButton("상세 보기", objectName="historyDetails")
        self.folder = QPushButton("폴더 열기", objectName="historyFolder")
        self.remove = QPushButton("선택 삭제", objectName="historyRemove")
        self.clear = QPushButton("전체 삭제", objectName="historyClear")
        for button, callback in ((self.details, self._details), (self.folder, self._folder),
                                 (self.remove, self._remove), (self.clear, self._clear)):
            button.clicked.connect(callback)
            actions.addWidget(button)
        actions.addStretch()
        close = QPushButton("닫기", objectName="historyClose")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        if not self.enabled:
            settings.remove(_RESULTS)
            settings.remove(_PATHS)
        elif settings.contains(_RESULTS):
            raw = settings.value(_RESULTS)
            try:
                rows = json.loads(raw) if isinstance(raw, str) else None
            except (ValueError, RecursionError):
                rows = None
            changed = not isinstance(rows, list)
            if isinstance(rows, list):
                for row in rows:
                    if _valid(row):
                        if row.keys() != _FIELDS and not (
                            self.remember_paths and row["status"] == "done"
                            and _safe_target(row.get("result_path"), row.get("result_kind"), row["destination"])
                        ):
                            row.pop("result_path", None)
                            row.pop("result_kind", None)
                            changed = True
                        self._insert(self.list.count(), row)
                        if self.list.count() == _LIMIT:
                            break
                changed |= self.list.count() != len(rows)
            if changed:
                self._save()
                return
        self._refresh()

    def _insert(self, index, row):
        item = QListWidgetItem(f'{row["title"]}\n{_time(row)}  ·  {_STATUS[row["status"]]}  ·  {row["format"].upper()}')
        item.setData(Qt.UserRole, row)
        self.list.insertItem(index, item)

    def record(self, job: DownloadJob, title: str, status: str, *, result_path="", result_kind=""):
        if not self.enabled or status not in _STATUS:
            return
        fmt = job.output_format
        if fmt not in _FORMATS:
            return
        title = title.strip()
        private_title = not title or (job.url and job.url.strip() in title) or _LINK.search(title)
        if private_title:
            title = f"{fmt.upper()} 다운로드"
        row = {"title": " ".join(title.split())[:300], "timestamp": datetime.now(timezone.utc).isoformat(),
               "status": status, "format": fmt, "destination": job.outdir if _local_dir(job.outdir) else ""}
        if self.remember_paths and not private_title and status == "done" and _safe_target(result_path, result_kind, row["destination"]):
            row.update(result_path=result_path, result_kind=result_kind)
        self._insert(0, row)
        if self.list.count() > _LIMIT:
            self.list.takeItem(_LIMIT)
        self._save()

    def _refresh(self):
        count = self.list.count()
        self.toggle.setText("기록 끄기" if self.enabled else "기록 켜기")
        self.consent.setVisible(self.enabled and not self.remember_paths)
        self.summary.setText((f"최근 기록 {count}개 · 최신순" if count else "아직 기록된 다운로드가 없습니다.")
                             if self.enabled else "기록 꺼짐 · 다운로드 결과를 보관하지 않습니다.")
        self.clear.setEnabled(bool(count))
        self._selection()

    def _selection(self):
        items = self.list.selectedItems()
        single = len(items) == 1
        self.details.setEnabled(single)
        self.folder.setEnabled(single and bool(items[0].data(Qt.UserRole)["destination"]))
        self.folder.setText(result_label(items[0].data(Qt.UserRole).get("result_kind")) if single else "저장 위치")
        self.remove.setEnabled(bool(items))

    def _save(self):
        if self.list.count():
            self.settings.setValue(_RESULTS, json.dumps([self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())], ensure_ascii=False))
        else:
            self.settings.remove(_RESULTS)
        self._refresh()

    def _confirm(self, title, message, action):
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(message)
        proceed = box.addButton(action, QMessageBox.AcceptRole)
        cancel = box.addButton("취소", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() == proceed

    def _enable_paths(self):
        self.remember_paths = True
        self.settings.setValue(_PATHS, True)
        self._refresh()

    def _toggle(self):
        if self.enabled and not self._confirm("다운로드 기록 끄기", "기록을 끄면 보관한 기록을 모두 지웁니다. 다운로드한 파일은 그대로 유지됩니다.", "모두 지우고 끄기"):
            return
        self.enabled = not self.enabled
        self.settings.setValue(_ENABLED, self.enabled)
        self.remember_paths = self.enabled
        self.settings.setValue(_PATHS, self.remember_paths)
        self.list.clear()
        self._save()

    def _details(self):
        items = self.list.selectedItems()
        if len(items) != 1:
            return
        row = items[0].data(Qt.UserRole)
        box = QMessageBox(self)
        box.setWindowTitle("다운로드 기록 상세")
        box.setTextFormat(Qt.PlainText)
        box.setText(f'{row["title"]}\n\n시각: {_time(row)}\n결과: {_STATUS[row["status"]]}\n출력 형식: {row["format"].upper()}\n저장 폴더: {row["destination"] or "확인할 수 없음"}')
        box.addButton("닫기", QMessageBox.AcceptRole)
        box.exec()

    def _folder(self):
        items = self.list.selectedItems()
        if len(items) == 1:
            row = items[0].data(Qt.UserRole)
            reveal_output(self, row.get("result_path", ""), row["destination"], row.get("result_kind", ""))

    def _remove(self):
        items = self.list.selectedItems()
        if items and self._confirm("선택한 기록 삭제", f"선택한 기록 {len(items)}개를 지울까요? 다운로드한 파일은 그대로 유지됩니다.", "선택 삭제"):
            # Attempts can finish (and evict the oldest item) during confirmation.
            for item in items:
                index = self.list.row(item)
                if index >= 0:
                    self.list.takeItem(index)
            self._save()

    def _clear(self):
        if self._confirm("전체 기록 삭제", "보관한 기록을 모두 지울까요? 다운로드한 파일은 그대로 유지됩니다.", "전체 삭제"):
            self.list.clear()
            self._save()
