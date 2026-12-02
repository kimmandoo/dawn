"""Explain a failed attempt and edit only that job before explicitly retrying."""
from dataclasses import replace
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from .downloader import CookieConfig
from .theme import Dropdown

_BROWSERS = ('Chrome', 'Edge', 'Firefox', 'Safari', 'Brave', 'Opera', 'Vivaldi', 'Whale')
_LOGIN = re.compile(r'sign[ -]?in|log[ -]?in|\bcookies?\b|cookiesfrombrowser|cookiejar|authentication|age.restricted|private video|http error 401|로그인|쿠키', re.I)
_STORAGE = re.compile(r'permission denied|access is denied|no space left|disk (?:is )?full|read-only file system|not a directory|errno (?:13|20|28|30)\b|winerror (?:5|112|267)\b|권한|디스크 공간', re.I)
_NETWORK = re.compile(r'timed? ?out|connection (?:refused|reset)|proxy|network is unreachable|name resolution|dns', re.I)


def recovery_advice(message, known=None):
    if not known and _LOGIN.search(message):
        return 'login', '로그인 정보 확인', '로그인이 필요하거나 쿠키를 읽지 못했습니다. 접근 권한이 있는 계정의 브라우저 또는 쿠키 파일을 선택하세요.'
    if known == 'folder' or _STORAGE.search(message):
        return 'folder', '저장 폴더 변경', '파일을 쓰지 못했습니다. 남은 공간을 확인하거나 쓸 수 있는 다른 폴더를 선택하세요.'
    if _NETWORK.search(message):
        return 'network', '연결 설정 확인', '서버에 연결하지 못했습니다. 인터넷 연결과 이 작업의 프록시 설정을 확인하세요.'
    return 'folder-tab', '설정 바꿔 다시 시도', '링크와 원본의 이용 가능 여부를 확인하세요. 필요한 경우 이 작업의 저장 위치나 로그인 정보를 바꿀 수 있습니다.'


class LoginFields(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        note = QLabel('접근 권한이 있는 콘텐츠에만 사용하세요. 브라우저를 선택하면 쿠키 파일보다 우선합니다.', objectName='hint')
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addWidget(QLabel('쿠키를 가져올 브라우저'))
        self.browser = Dropdown()
        self.browser.setAccessibleName('로그인된 브라우저')
        self.browser.addItem('사용 안 함', None)
        for name in _BROWSERS:
            self.browser.addItem(name, name.lower())
        layout.addWidget(self.browser)
        layout.addWidget(QLabel('또는 cookies.txt 파일'))
        row = QHBoxLayout()
        self.file = QLineEdit()
        self.file.setPlaceholderText('선택 안 함')
        self.file.setAccessibleName('쿠키 파일 경로')
        self.file.setClearButtonEnabled(True)
        pick = QPushButton('찾기…')
        pick.clicked.connect(self._pick)
        row.addWidget(self.file, 1)
        row.addWidget(pick)
        layout.addLayout(row)

    def _pick(self):
        path, _ = QFileDialog.getOpenFileName(self, 'cookies.txt 선택', '', 'Cookie 파일 (*.txt);;모든 파일 (*)')
        if path:
            self.file.setText(path)
            self.browser.setCurrentIndex(0)

    def set_config(self, config):
        self.browser.setCurrentIndex(max(0, self.browser.findData(config.browser)))
        path = config.cookie_file
        self.file.setText(path if isinstance(path, str) and "\x00" not in path else "")

    def config(self):
        path = self.file.text()
        return CookieConfig(self.browser.currentData(), path if path.strip() else None)


class RetryDialog(QDialog):
    def __init__(self, job, kind, parent):
        super().__init__(parent)
        self.job = job
        self.setWindowTitle('이 작업의 재시도 설정')
        self.resize(450, 340)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('재시도 설정', objectName='panelTitle'))
        note = QLabel(f'{job.output_format.upper()} · 이 작업에만 적용합니다. 링크와 저장 형식, 다른 작업의 설정은 그대로입니다.', objectName='hint')
        note.setWordWrap(True)
        layout.addWidget(note)
        tabs = QTabWidget()
        layout.addWidget(tabs, 1)

        def page(title):
            widget = QWidget()
            tabs.addTab(widget, title)
            return QVBoxLayout(widget)

        dest = page('저장 위치')
        dest.addWidget(QLabel('결과를 저장할 폴더'))
        self.folder = QLineEdit(job.outdir)
        self.folder.setReadOnly(True)
        self.folder.setAccessibleName('재시도 저장 폴더')
        dest.addWidget(self.folder)
        self.pick = QPushButton('다른 폴더 선택…')
        self.pick.clicked.connect(self.pick_folder)
        dest.addWidget(self.pick, 0, Qt.AlignLeft)
        dest.addStretch()
        login = page('로그인')
        self.login = LoginFields()
        self.login.set_config(job.cookies)
        login.addWidget(self.login)
        login.addStretch()
        network = page('연결')
        network.addWidget(QLabel('이 작업의 프록시 주소'))
        self.proxy = QLineEdit(job.proxy or '')
        self.proxy.setAccessibleName('재시도 프록시 주소')
        self.proxy.setEnabled(not job.dpi_bypass)
        network.addWidget(self.proxy)
        hint = '이 작업은 내장 우회를 사용합니다.' if job.dpi_bypass else ('비워 두면 기존 자동 감지 설정을 사용합니다.' if job.auto_proxy else '비워 두면 직접 연결합니다.')
        network.addWidget(QLabel(hint, objectName='hint'))
        network.addStretch()
        tabs.setCurrentIndex({'login': 1, 'network': 2}.get(kind, 0))
        actions = QHBoxLayout()
        actions.addStretch()
        back = QPushButton('취소')
        back.clicked.connect(self.reject)
        self.submit = QPushButton('이 설정으로 다시 시도', objectName='accentBtn')
        self.submit.clicked.connect(self.accept)
        self.submit.setDefault(True)
        actions.addWidget(back)
        actions.addWidget(self.submit)
        layout.addLayout(actions)
        if kind == 'folder':
            QTimer.singleShot(0, self, self.pick_folder)
        elif kind == 'login':
            self.login.browser.setFocus()

    def pick_folder(self):
        folder = QFileDialog.getExistingDirectory(self, '재시도할 저장 폴더 선택', self.folder.text())
        if folder:
            self.folder.setText(folder)

    def updated_job(self):
        return replace(self.job, outdir=self.folder.text(), cookies=self.login.config(), proxy=self.proxy.text().strip() or None)
