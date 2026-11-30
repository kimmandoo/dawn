"""Exercise the real Qt input, queue and worker without touching user settings."""
import functools
import http.server
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

from PySide6.QtCore import QLibraryInfo, QMimeData, QSettings, Qt, QUrl, QVersionNumber
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from dawn.app import MainWindow


class DownloadWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["dawn-test", "-platform", "offscreen"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        settings = QSettings(str(self.root / "settings.ini"), QSettings.IniFormat)
        settings.setValue("outdir", str(self.root / "downloads"))
        settings.setValue("parallel", 1)
        settings.setValue("autoproxy", False)
        with patch("dawn.app.QSettings", return_value=settings):
            self.window = MainWindow()
        self.addCleanup(self.window.close)
        self.window.show()
        self.app.processEvents()

    def test_paste_and_drop_extend_draft_but_count_each_url_once(self):
        w = self.window
        first, second, third = (f"https://example.org/{n}" for n in (1, 2, 3))
        editor = w.url_edit
        QTest.keyClicks(editor, first)
        QTest.keyClick(editor, Qt.Key_Return, Qt.ShiftModifier)
        QTest.keyClicks(editor, second)
        paste = w.findChild(QPushButton, "pasteBtn")
        self.app.clipboard().clear()
        paste.click()
        self.assertEqual(editor.toPlainText(), f"{first}\n{second}")
        self.app.clipboard().setText(first)
        paste.click()

        mime = QMimeData()
        mime.setUrls([QUrl(third)])
        pos = w.stack.geometry().center()
        if QLibraryInfo.version() >= QVersionNumber(6, 12):
            pos = pos.toPointF()  # Qt 6.12 replaces the integer drag position.
        for event in (QDragEnterEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier),
                      QDropEvent(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)):
            self.app.sendEvent(w, event)
            self.assertTrue(event.isAccepted())
        self.assertEqual(editor.toPlainText().splitlines(), [first, second, first, third])
        self.assertEqual(w.start_btn.text(), "3개 다운로드")
        self.assertEqual(w.list.count(), 0)
        w.clear_input_btn.click()
        self.assertEqual(editor.toPlainText(), "")
        self.assertFalse(w.start_btn.isEnabled())

    def test_equal_length_paste_auto_starts_but_typing_does_not(self):
        w = self.window
        blocked = self.root / "not-a-folder"
        blocked.touch()
        w.folder_edit.setText(str(blocked))
        w.auto_chk.setChecked(True)
        w._auto_timer.setInterval(0)
        editor = w.url_edit
        editor.setPlainText("https:///invalid.path https://partial")
        self.assertFalse(w.start_btn.isEnabled())
        first, second = "https://example.org/a", "https://example.org/b"
        editor.clear()
        QTest.keyClicks(editor, first)
        self.app.processEvents()
        self.assertNotIn("저장 폴더", w.feedback_lbl.text())
        editor.selectAll()
        self.app.clipboard().setText(second)
        QTest.keySequence(editor, QKeySequence(QKeySequence.StandardKey.Paste))
        self.app.processEvents()
        self.assertIn("저장 폴더를 만들 수 없어요", w.feedback_lbl.text())
        self.assertEqual(editor.toPlainText(), second)
        self.assertEqual(w.list.count(), 0)

    def test_mixed_batch_cancel_retry_and_clear_keep_files_and_failures(self):
        w = self.window
        for name in ("first", "second"):
            with wave.open(str(self.root / f"{name}.wav"), "wb") as audio:
                audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                audio.writeframes(bytes(16000))

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

        handler = functools.partial(Handler, directory=str(self.root))
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            base = f"http://127.0.0.1:{server.server_port}"
            first, second, missing = (f"{base}/{name}.wav" for name in ("first", "second", "missing"))
            w.btn_audio.click()
            w.url_edit.setPlainText(first)
            QTest.keyClick(w.url_edit, Qt.Key_Return)
            w.url_edit.setPlainText(f"{second}\n{first}\n{missing}\n{second}")
            w.start_btn.click()
            self.assertEqual(w.url_edit.toPlainText(), first)
            self.assertEqual(w.list.count(), 3)
            rows = [w.list.itemWidget(w.list.item(i)) for i in range(3)]
            self.assertIs(w.list.currentItem(), w.list.item(0))
            rows[1].cancel_btn.click()
            # No request completes before cancellation; the second job is queued.
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def wait_for(*states):
                    deadline = time.monotonic() + 12
                    while tuple(row.status for row in rows) != states and time.monotonic() < deadline:
                        self.app.processEvents()
                        time.sleep(0.01)
                    self.assertEqual(tuple(row.status for row in rows), states,
                                     [row.status_lbl.text() for row in rows])

                wait_for("done", "cancelled", "error")
                self.assertTrue(rows[1].retry_btn.isVisible())
                rows[1].retry_btn.click()
                wait_for("done", "done", "error")
                w.clear_btn.click()
                self.assertEqual(w.list.count(), 1)
                self.assertIs(w.list.itemWidget(w.list.item(0)), rows[2])
                self.assertTrue(rows[2].retry_btn.isVisible())
                for name in ("first", "second"):
                    self.assertTrue((self.root / "downloads" / f"{name}.mp3").is_file())
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
