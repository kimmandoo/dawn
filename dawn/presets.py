"""Named local output preferences. Applying a preset never submits a download."""
from dataclasses import asdict, dataclass
import json
import os

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QInputDialog, QMenu, QMessageBox, QPushButton

VIDEO_QUALITIES = [("최고 화질", "best"), ("1080p", "1080"), ("720p", "720"), ("480p", "480")]
AUDIO_QUALITIES = [
    ("MP3 · 최고 음질 (VBR)", "mp3:0"), ("MP3 · 320 kbps", "mp3:320"),
    ("MP3 · 192 kbps", "mp3:192"), ("MP3 · 128 kbps", "mp3:128"),
    ("M4A/AAC · 최고 음질", "m4a:0"), ("M4A/AAC · 256 kbps", "m4a:256"),
    ("FLAC · 무손실", "flac:0"),
]
_VALID = {key: {v for _, v in items} for key, items in (("video", VIDEO_QUALITIES), ("audio", AUDIO_QUALITIES))}
_KEY = "presets/outputV1"


@dataclass(frozen=True)
class Preset:
    mode: str
    quality: str
    subtitles: bool
    outdir: str

    def valid(self):
        return (isinstance(self.mode, str) and isinstance(self.quality, str)
                and self.quality in _VALID.get(self.mode, ()) and type(self.subtitles) is bool
                and isinstance(self.outdir, str) and os.path.isabs(self.outdir) and '\0' not in self.outdir)


def _name(value):
    return ' '.join(value.split()) if isinstance(value, str) else ''


class PresetButton(QPushButton):
    applied = Signal(object)

    def __init__(self, settings, snapshot, parent=None):
        super().__init__('프리셋', parent)
        self.setAccessibleName('다운로드 프리셋')
        self.setToolTip('형식·품질·자막·저장 위치를 함께 저장하고 적용')
        self._settings, self._snapshot = settings, snapshot
        self._entries = {}
        try:
            entries = json.loads(settings.value(_KEY, '{}', type=str))
        except (ValueError, RecursionError):
            entries = None
        if isinstance(entries, dict):
            for name, values in entries.items():
                if not _name(name) or not isinstance(values, dict):
                    continue
                try:
                    preset = Preset(**values)
                except TypeError:
                    continue
                if preset.valid():
                    self._entries[name] = preset
        self.setMenu(QMenu(self))
        self.menu().aboutToShow.connect(self._populate)

    def _populate(self):
        menu = self.menu()
        menu.clear()
        for name, preset in self._entries.items():
            action = menu.addAction(name.replace('&', '&&'), lambda checked=False, p=preset: self.applied.emit(p))
            action.setToolTip(preset.outdir)
        if self._entries:
            menu.addSeparator()
        menu.addAction('현재 설정을 새 프리셋으로 저장…', self._new)
        if self._entries:
            manage = menu.addMenu('프리셋 관리')
            for name in self._entries:
                sub = manage.addMenu(name.replace('&', '&&'))
                sub.addAction('현재 설정으로 덮어쓰기…', lambda checked=False, n=name: self._overwrite(n))
                sub.addAction('이름 변경…', lambda checked=False, n=name: self._rename(n))
                sub.addAction('삭제…', lambda checked=False, n=name: self._delete(n))

    def _write(self):
        if self._entries:
            self._settings.setValue(_KEY, json.dumps({n: asdict(p) for n, p in self._entries.items()}, ensure_ascii=False))
        else:
            self._settings.remove(_KEY)

    def _ask_name(self, old=''):
        value = old
        prompt = '이름 (예: 강의, 음악)'
        while True:
            value, ok = QInputDialog.getText(self, '다운로드 프리셋', prompt, text=value)
            if not ok:
                return None
            value = _name(value)
            if not value or len(value) > 60:
                prompt = '이름을 1~60자로 입력하세요.'
            elif value != old and any(n.casefold() == value.casefold() and n != old for n in self._entries):
                prompt = '같은 이름의 프리셋이 있습니다. 다른 이름을 입력하세요.'
            else:
                return value

    def _new(self):
        name = self._ask_name()
        if name:
            self._save_current(name)

    def _save_current(self, name):
        preset = self._snapshot()
        if not preset.valid():
            QMessageBox.information(self, '프리셋', '저장 형식과 저장 폴더를 먼저 선택하세요.')
            return
        self._entries[name] = preset
        self._write()

    def _confirm(self, text):
        return QMessageBox.question(self, '프리셋 관리', text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def _overwrite(self, name):
        if self._confirm(f'«{name}» 프리셋을 현재 다운로드 설정으로 덮어쓸까요?'):
            self._save_current(name)

    def _rename(self, name):
        new = self._ask_name(name)
        if new and new != name:
            self._entries = {new if n == name else n: p for n, p in self._entries.items()}
            self._write()

    def _delete(self, name):
        if self._confirm(f'«{name}» 프리셋을 삭제할까요? 다운로드한 파일은 그대로 둡니다.'):
            del self._entries[name]
            self._write()
