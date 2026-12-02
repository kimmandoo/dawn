"""Locate actual postprocessed output; reveal local files without opening the media."""
import os
import sys


def inside_folder(path, folder):
    if not path or not folder or not os.path.isabs(path):
        return False
    try:
        root = os.path.normcase(os.path.realpath(folder))
        return os.path.commonpath((root, os.path.normcase(os.path.realpath(path)))) == root
    except (OSError, ValueError):  # Malformed paths or different drives on Windows.
        return False


def result_location(folder, files, playlist):
    directory = None
    for path in files:
        path = os.path.abspath(path)
        if not inside_folder(path, folder) or not os.path.isfile(path):
            continue
        if not playlist:
            return {'result_path': path, 'result_kind': 'file'}
        parent = os.path.dirname(path)
        directory = parent if directory is None else os.path.commonpath((directory, parent))
    return {'result_path': directory, 'result_kind': 'directory'} if directory else {}


def result_label(kind):
    return {'file': '파일 위치 보기', 'directory': '재생목록 폴더'}.get(kind, '저장 폴더')


def _select_file(path):
    if sys.platform == 'win32':
        # Explorer's command-line /select switch can misparse commas and quotes.
        # A single fully qualified PIDL selects that item in its parent folder.
        import ctypes as c
        shell, ole = c.windll.shell32, c.windll.ole32
        initialized = ole.CoInitialize(None) >= 0
        item = c.c_void_p()
        try:
            if shell.SHParseDisplayName(c.c_wchar_p(path), None, c.byref(item), 0, None) < 0:
                return False
            return shell.SHOpenFolderAndSelectItems(item, 0, None, 0) >= 0
        finally:
            if item:
                ole.CoTaskMemFree(item)
            if initialized:
                ole.CoUninitialize()
    if sys.platform == 'darwin':
        from PySide6.QtCore import QProcess
        return QProcess.startDetached('/usr/bin/open', ['-R', path])[0]
    return False


def reveal_output(parent, target, folder, kind=''):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QMessageBox
    if target and inside_folder(target, folder):
        if kind == 'directory' and os.path.isdir(target):
            folder = target
        elif kind == 'file' and os.path.isfile(target):
            if _select_file(os.path.normpath(target)):
                return
            folder = os.path.dirname(target)
        else:
            if QMessageBox.question(parent, '저장 위치', '결과를 찾을 수 없습니다. 원래 저장 폴더를 열까요?',
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            if os.path.isdir(os.path.dirname(target)) and inside_folder(os.path.dirname(target), folder):
                folder = os.path.dirname(target)
    if not os.path.isdir(folder) or not QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(folder))):
        QMessageBox.information(parent, '저장 위치', '저장 폴더를 찾거나 열 수 없습니다.')
