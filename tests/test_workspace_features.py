"""Exercise the actual scheduler, recovery dialogs, and saved profiles through Qt."""
from contextlib import contextmanager
import functools
import http.server
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

from PySide6.QtCore import QLibraryInfo, QMimeData, QPointF, QSettings, Qt, QTimer, QUrl, QVersionNumber
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox, QTabWidget

from dawn.app import MainWindow
from dawn.recovery import RetryDialog


@contextmanager
def media_server(root, *, login=False):
    with wave.open(str(root / 'sample.wav'), 'wb') as wav:
        wav.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        wav.writeframes(bytes(16000))

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            if login and 'dawn_fixture=yes' not in (self.headers.get('Cookie') or ''):
                self.send_error(401, 'Authentication required')
            else:
                super().do_GET()

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root))) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/sample.wav'
        finally:
            server.shutdown()
            thread.join()


class WorkspaceFeaturesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(['workspace-test', '-platform', 'offscreen'])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ini = str(self.root / 'prefs.ini')
        settings = QSettings(self.ini, QSettings.IniFormat)
        settings.setValue('outdir', str(self.root / 'output'))
        settings.setValue('parallel', 1)
        settings.setValue('autoproxy', False)
        self.w = self.window(settings)

    def window(self, settings):
        with patch('dawn.app.QSettings', return_value=settings):
            w = MainWindow()
        self.addCleanup(w.close)
        w.show()
        self.app.processEvents()
        return w

    def until(self, predicate):
        end = time.monotonic() + 8
        while not predicate() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(predicate())

    def enqueue(self, *urls):
        self.w.url_edit.setPlainText('\n'.join(urls))
        self.w.start_btn.click()

    def test_drag_priority_pause_cancel_and_resume_change_real_start_order(self):
        w = self.w
        view = w.list
        started = []
        first_started, allow_finish = threading.Event(), threading.Event()
        def download(job, emit, cancel):
            name = job.url.rsplit('/', 1)[-1]
            started.append(name)
            emit({'event': 'info'})
            if name == 'A':
                first_started.set()
                allow_finish.wait(8)
            emit({'event': 'cancelled' if cancel.is_set() else 'done'})

        def drag_above(drag, action):
            # Drive the same native drop callbacks with this view's real drag MIME/source.
            class LocalDrop(QDropEvent):
                def source(self):
                    return drag.source()
            rect = view.visualItemRect(w._rows[5][0])
            drop = LocalDrop(QPointF(rect.center().x(), rect.top() + 2), action, drag.mimeData(), Qt.LeftButton, Qt.NoModifier)
            view.dropEvent(drop)
            self.assertTrue(drop.isAccepted())
            return Qt.MoveAction

        with patch('dawn.queueing.run_job', side_effect=download):
            try:
                self.enqueue('https://example.org/A')
                self.assertTrue(first_started.wait(3))
                w.pause_action.trigger()
                self.enqueue(*(f'https://example.org/{n}' for n in 'BCDEF'))
                self.assertTrue(w.resume_btn.isVisible())
                for jid in (4, 5): w._rows[jid][0].setSelected(True)
                w.next_action.trigger()  # D E B C F
                self.assertEqual(w.worker.pending_ids(), (4, 5, 2, 3, 6))
                view.clearSelection()
                w._rows[3][0].setSelected(True)
                w.search_edit.setText('example.org')
                self.assertFalse(view.allow_reorder)
                w.search_edit.clear()
                with patch('dawn.queueing.QDrag.exec', drag_above):
                    view.startDrag(Qt.MoveAction)  # D C E B F
                self.assertEqual([view.item(i).data(Qt.UserRole) for i in range(6)], [1, 4, 3, 5, 2, 6])
                self.assertTrue(w._rows[3][0].isSelected())
                self.assertIs(view.itemWidget(view.item(2)), w._rows[3][1])
                w._rows[2][1].cancel_btn.click()
                self.until(lambda: w._rows[2][1].status == 'cancelled')
                allow_finish.set()
                self.until(lambda: w._rows[1][1].status == 'done')
                self.assertEqual(started, ['A'])
                self.assertIn('대기 4', w.summary_lbl.text())
                self.assertNotIn('진행', w.summary_lbl.text())
                w.resume_btn.click()
                self.until(lambda: w._rows[6][1].status == 'done')
                self.assertEqual(started, list('ADCEF'))
            finally:
                allow_finish.set()

    def test_external_link_dropped_on_reorderable_queue_still_extends_draft(self):
        w = self.w
        w.pause_action.trigger()
        self.enqueue('https://example.org/queued')
        w.url_edit.setPlainText('https://example.org/draft')
        viewport = w.list.viewport()
        mime = QMimeData()
        mime.setUrls([QUrl('https://example.org/dropped')])
        point = viewport.rect().center()
        if QLibraryInfo.version() >= QVersionNumber(6, 12):
            point = point.toPointF()
        enter = QDragEnterEvent(point, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        self.app.sendEvent(viewport, enter)
        drop = QDropEvent(QPointF(point), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
        self.app.sendEvent(viewport, drop)
        self.assertEqual(w.url_edit.toPlainText().split(), ['https://example.org/draft', 'https://example.org/dropped'])
        self.assertEqual(w.list.count(), 1)

    def test_closing_a_paused_queue_starts_no_downloads(self):
        self.w.pause_action.trigger()
        with patch('dawn.queueing.run_job') as run:
            self.enqueue('https://example.org/never')
            self.w.close()
            self.assertTrue(self.w.worker.wait(2000))
            run.assert_not_called()

    def fix(self, row, action, tab, edit, *, cancel=False):
        timer = QTimer()
        seen, errors = [], []
        end = time.monotonic() + 3
        def drive():
            dialog = self.app.activeModalWidget()
            try:
                if isinstance(dialog, RetryDialog):
                    tabs = dialog.findChild(QTabWidget)
                    seen.append(tabs.tabText(tabs.currentIndex()))
                    edit(dialog)
                    timer.stop()
                    dialog.reject() if cancel else dialog.submit.click()
                elif isinstance(dialog, QMessageBox):
                    next(b for b in dialog.buttons() if b.text() == action + '…').click()
                elif time.monotonic() > end:
                    raise AssertionError('No active recovery dialog')
            except Exception as exc:
                errors.append(exc)
                timer.stop()
                if dialog is not None: dialog.reject()
        timer.timeout.connect(drive)
        timer.start(10)
        try:
            row.detail_btn.click()
        finally:
            timer.stop()
        self.assertEqual(errors, [])
        self.assertEqual(seen, [tab])

    def test_login_failure_retries_original_url_with_new_cookie_only_on_accept(self):
        w = self.w
        w.btn_audio.click()
        cookie = self.root / 'fixture.txt'
        cookie.write_text('# Netscape HTTP Cookie File\n127.0.0.1\tFALSE\t/\tFALSE\t4102444800\tdawn_fixture\tyes\n')
        with media_server(self.root, login=True) as url:
            self.enqueue(url)
            row = w.list.itemWidget(w.list.item(0))
            self.until(lambda: row.status == 'error')
            w.btn_video.click()
            w.url_edit.setPlainText('https://example.org/unsent')
            before = row.job
            self.fix(row, '로그인 정보 확인', '로그인', lambda d: d.login.file.setText(str(cookie)), cancel=True)
            self.assertIs(row.job, before)
            self.assertEqual(row.status, 'error')
            self.fix(row, '로그인 정보 확인', '로그인', lambda d: d.login.file.setText(str(cookie)))
            self.until(lambda: row.status == 'done')
            self.assertEqual((row.job.url, row.job.mode, row.job.cookies.cookie_file), (url, 'audio', str(cookie)))
            self.assertEqual(w.login.file.text(), '')
            self.assertEqual(w.url_edit.toPlainText(), 'https://example.org/unsent')
            self.assertTrue((self.root/'output'/'sample.mp3').is_file())
            self.assertEqual(w.list.count(), 1)

    def test_bad_destination_opens_picker_and_retries_to_chosen_folder(self):
        w = self.w
        blocked = self.root / 'not-a-directory'
        blocked.write_bytes(b'keep')
        saved = self.root / '새 폴더, results'
        saved.mkdir()
        w.folder_edit.setText(str(blocked))
        w.btn_audio.click()
        with media_server(self.root) as url:
            self.enqueue(url)
            row = w.list.itemWidget(w.list.item(0))
            self.until(lambda: row.status == 'error')
            with patch.object(QFileDialog, 'getExistingDirectory', return_value=str(saved)) as pick:
                self.fix(row, '저장 폴더 변경', '저장 위치', lambda d: self.assertEqual(d.folder.text(), str(saved)))
            pick.assert_called_once()
            self.until(lambda: row.status == 'done')
            with patch('dawn.results._select_file', return_value=True) as reveal:
                row.folder_btn.click()
                reveal.assert_called_once_with(str(saved/'sample.mp3'))
            self.assertEqual(blocked.read_bytes(), b'keep')
            self.assertEqual(w.folder_edit.text(), str(blocked))

    def menu_action(self, button, *names):
        menu = button.menu()
        menu.popup(button.mapToGlobal(button.rect().bottomLeft()))
        self.app.processEvents()
        try:
            for name in names:
                action = next(a for a in menu.actions() if a.text() == name)
                menu = action.menu()
            action.trigger()
        finally:
            button.menu().close()

    def test_presets_persist_manage_and_apply_only_output_preferences(self):
        w = self.w
        lecture, music = str(self.root/'강의'), str(self.root/'음악')
        def save(name):
            with patch.object(QInputDialog, 'getText', return_value=(name, True)):
                self.menu_action(w.presets, '현재 설정을 새 프리셋으로 저장…')
        w.quality_combo.setCurrentIndex(w.quality_combo.findData('720'))
        w.subs_chk.setChecked(True)
        w.folder_edit.setText(lecture)
        save('강의')
        w.btn_audio.click()
        w.quality_combo.setCurrentIndex(w.quality_combo.findData('flac:0'))
        w.subs_chk.setChecked(False)
        w.folder_edit.setText(music)
        save('음악')
        w.login.file.setText('/private/cookies.txt')
        w.url_edit.setPlainText('https://example.org/draft?token=private')
        self.menu_action(w.presets, '강의')
        self.assertEqual((w._mode, w.quality_combo.currentData(), w.folder_edit.text(), w.subs_chk.isChecked()), ('video','720',lecture,True))
        self.assertEqual(w.login.file.text(), '/private/cookies.txt')
        self.assertEqual(w.url_edit.toPlainText(), 'https://example.org/draft?token=private')
        self.assertEqual(w.list.count(), 0)
        with patch.object(QInputDialog, 'getText', side_effect=[('음악',True), ('수업',True)]):
            self.menu_action(w.presets, '프리셋 관리','강의','이름 변경…')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.No):
            self.menu_action(w.presets, '프리셋 관리','음악','삭제…')
        self.menu_action(w.presets, '음악')
        self.assertEqual((w._mode,w.quality_combo.currentData(),w.folder_edit.text(),w.subs_chk.isChecked()), ('audio','flac:0',music,False))
        w.quality_combo.setCurrentIndex(w.quality_combo.findData('mp3:320'))
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            self.menu_action(w.presets, '프리셋 관리','음악','현재 설정으로 덮어쓰기…')
        w.close()
        other = self.window(QSettings(self.ini, QSettings.IniFormat))
        self.menu_action(other.presets, '수업')
        self.assertEqual(other.quality_combo.currentData(),'720')
        self.menu_action(other.presets, '음악')
        self.assertEqual(other.quality_combo.currentData(),'mp3:320')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            self.menu_action(other.presets, '프리셋 관리','수업','삭제…')
        data = json.loads(other.settings.value('presets/outputV1'))
        self.assertEqual(data, {'음악': {'mode':'audio','quality':'mp3:320','subtitles':False,'outdir':music}})
