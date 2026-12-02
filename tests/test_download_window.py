"""Exercise the real Qt input, queue and worker without touching user settings."""
import functools
import http.server
from io import BytesIO
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

from mutagen.id3 import APIC
from mutagen.wave import WAVE
from PIL import Image
from PySide6.QtCore import QLibraryInfo, QMimeData, QSettings, Qt, QTimer, QUrl, QVersionNumber
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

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
        w.pause_action.trigger()
        w.auto_chk.setChecked(True)
        w._auto_timer.setInterval(0)
        editor = w.url_edit
        editor.setPlainText("https:///invalid.path https://partial")
        self.assertFalse(w.start_btn.isEnabled())
        first, second = "https://example.org/a", "https://example.org/b"
        editor.clear()
        QTest.keyClicks(editor, first)
        self.app.processEvents()
        self.assertEqual(w.list.count(), 0)
        editor.selectAll()
        self.app.clipboard().setText(second)
        QTest.keySequence(editor, QKeySequence(QKeySequence.StandardKey.Paste))
        self.app.processEvents()
        self.assertEqual(editor.toPlainText(), "")
        self.assertEqual(w.list.count(), 1)
        self.assertEqual(w.list.itemWidget(w.list.item(0)).job.url, second)

    def test_compact_navigation_keeps_draft_and_keyboard_access(self):
        w = self.window
        w.resize(460, 530)
        self.app.processEvents()
        draft = "https://example.org/draft"
        w.url_edit.setPlainText(draft)
        w.btn_audio.click()
        self.assertTrue(w.compose_panel.isVisible())
        QTest.keySequence(w, QKeySequence(QKeySequence.StandardKey.Find))
        self.assertTrue(w.search_edit.hasFocus())
        self.assertFalse(w.compose_panel.isVisible())
        QTest.keyClicks(w.search_edit, "unmatched")
        self.assertTrue(w.reset_btn.isVisible())
        QTest.keySequence(w, QKeySequence("Ctrl+L"))
        self.assertTrue(w.url_edit.hasFocus())
        self.assertEqual(w.url_edit.toPlainText(), draft)
        self.assertTrue(w.btn_audio.isChecked())
        w.resize(960, 600)
        self.app.processEvents()
        self.assertTrue(w.compose_panel.isVisible() and w.queue_panel.isVisible())
        self.assertEqual(w.search_edit.text(), "unmatched")

    def test_removed_dpi_never_resumes_unattended_downloads(self):
        settings = QSettings(str(self.root / "upgrade.ini"), QSettings.IniFormat)
        for key in ("dpi_bypass", "clip_watch", "auto_start"):
            settings.setValue(key, True)
        settings.setValue("proxy", "http://localhost:8080")
        with patch("dawn.app.QSettings", return_value=settings), patch("dawn.app.bypass_supported", return_value=False):
            upgraded = MainWindow()
        self.addCleanup(upgraded.close)
        self.assertFalse(upgraded.auto_chk.isChecked() or upgraded.clip_chk.isChecked())
        self.assertFalse(upgraded._clip_timer.isActive())
        self.assertFalse(settings.contains("dpi_bypass"))
        self.assertIn("프록시", upgraded.feedback_lbl.text())
        self.assertTrue(upgraded.proxy_edit.isEnabled())
        self.assertEqual(upgraded.proxy_edit.text(), "http://localhost:8080")

    def test_management_only_affects_visible_selected_eligible_jobs(self):
        w = self.window
        w.resize(460, 530)
        names = ("show/active", "show/finishing", "show/done", "show/skipped",
                 "show/cancelled", "show/failed", "other/active", "other/failed")
        with patch.object(w.worker, "add") as submit, patch.object(w.worker, "cancel") as cancel:
            w.url_edit.setPlainText("\n".join(f"https://example.org/{name}" for name in names))
            w.start_btn.click()
            kept = self.root / "downloads" / "kept.mp4"
            kept.parent.mkdir(exist_ok=True)
            kept.write_bytes(b"saved media")
            rows = [w.list.itemWidget(w.list.item(i)) for i in range(w.list.count())]
            for index, state in ((2, "done"), (3, "skipped"), (4, "cancelled"), (5, "error"), (7, "error")):
                w._on_progress(index + 1, {"event": state})
            submit.reset_mock()
            w.select_visible_action.trigger()
            w.search_edit.setText("show/")
            self.assertEqual(w.selection_lbl.text(), "선택 6개")
            w.deselect_action.trigger()
            self.assertFalse(any(action.isEnabled() for action in (w.cancel_action, w.retry_action, w.remove_action)))

            w.list.setCurrentRow(2)
            QTest.keyClick(w.list, Qt.Key_Down, Qt.ShiftModifier)
            self.assertEqual([w.list.row(item) for item in w.list.selectedItems()], [2, 3])
            self.assertTrue(w.remove_action.isEnabled())
            self.assertFalse(w.cancel_action.isEnabled() or w.retry_action.isEnabled())
            w.select_visible_action.trigger()

            def finish_during_confirmation(parent, title, message, *buttons):
                self.assertIn("2개", message)
                self.assertIn("파일은 삭제하지 않습니다", message)
                w._on_progress(2, {"event": "done"})
                return QMessageBox.Yes

            with patch.object(QMessageBox, "question", side_effect=finish_during_confirmation) as question:
                w.cancel_action.trigger()
            question.assert_called_once()
            cancel.assert_called_once_with(1)
            self.assertFalse(w.cancel_action.isEnabled())
            w.retry_action.trigger()
            self.assertEqual([args.args[0] for args in submit.call_args_list], [5, 6])
            self.assertTrue(rows[3].job.dedup)
            self.assertEqual(rows[3].status, "skipped")

            w._on_progress(6, {"event": "error"})
            w.list.item(2).setSelected(False)  # A visible but unselected completion must survive.
            with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
                w.remove_action.trigger()
            self.assertEqual(w.list.count(), 8)
            with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as confirm_remove:
                w.remove_action.trigger()
            confirm_remove.assert_called_once()
            self.assertIn("3개", confirm_remove.call_args.args[2])
            w.search_edit.clear()
            self.assertEqual([w.list.itemWidget(w.list.item(i)) for i in range(w.list.count())],
                             [rows[i] for i in (0, 2, 4, 6, 7)])
            self.assertEqual(kept.read_bytes(), b"saved media")

    def test_immediate_retry_remains_cancellable_after_old_attempt_exits(self):
        w = self.window
        release_first = threading.Event()

        def controlled_job(job, emit, cancel):
            if not release_first.is_set():
                emit({"event": "error"})
                release_first.wait(3)
            else:
                emit({"event": "info"})
                emit({"event": "cancelled" if cancel.wait(3) else "error"})

        def wait_for(row, state):
            deadline = time.monotonic() + 2
            while row.status != state and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
            self.assertEqual(row.status, state)

        with patch("dawn.queueing.run_job", side_effect=controlled_job):
            try:
                w.url_edit.setPlainText("https://example.org/immediate-retry")
                w.start_btn.click()
                row = w.list.itemWidget(w.list.item(0))
                wait_for(row, "error")
                row.retry_btn.click()
            finally:
                release_first.set()
            wait_for(row, "extract")
            row.cancel_btn.click()
            wait_for(row, "cancelled")

    def test_invalid_sections_keep_the_draft_and_distinct_valid_clips_queue(self):
        w = self.window
        w.pause_action.trigger()
        url = "https://example.org/song"
        w.url_edit.setPlainText(url)
        for start, end in (("bad", ""), ("", "NaN"), ("1:60", ""), ("-1", ""), ("3", "2"), ("2", "2")):
            with self.subTest(start=start, end=end):
                w.sec_start.setText(start)
                w.sec_end.setText(end)
                w.start_btn.click()
                self.assertEqual(w.list.count(), 0)
                self.assertEqual(w.url_edit.toPlainText(), url)
                self.assertIn("구간", w.feedback_lbl.text())
        for start, end in (("", ""), ("0:00.25", ""), ("0.25", "1:02.5"), ("0.250", "")):
            w.sec_start.setText(start)
            w.sec_end.setText(end)
            w.url_edit.setPlainText(url)
            w.start_btn.click()
        sections = [w.list.itemWidget(w.list.item(i)).job.section for i in range(w.list.count())]
        self.assertEqual(sections, [None, (.25, None), (.25, 62.5)])
        self.assertEqual(w.url_edit.toPlainText(), url)

    def test_dismissing_playlist_prompt_never_starts_a_download(self):
        w = self.window
        w.pause_action.trigger()
        for path in ("playlist?list=album", "watch?v=song&list=album"):
            link = "https://www.youtube.com/" + path
            w.url_edit.setPlainText(link)
            QTimer.singleShot(0, lambda: self.app.activeModalWidget().reject())
            w.start_btn.click()
            self.assertEqual(w.list.count(), 0)
            self.assertEqual(w.url_edit.toPlainText(), link)
        w.playlist_chk.setChecked(True)
        w.url_edit.setPlainText("https://example.org/collection")
        w.start_btn.click()
        row = w.list.itemWidget(w.list.item(0))
        self.assertTrue(row.job.playlist)
        w._on_progress(w.list.item(0).data(Qt.UserRole), {"event": "error", "message": "일부 항목 실패",
                       "result_kind": "directory", "result_path": str(self.root)})
        self.assertFalse(row.folder_btn.isHidden())
        with patch("dawn.app.reveal_output") as reveal:
            row.folder_btn.click()
            reveal.assert_called_once_with(row, str(self.root), row.job.outdir, "directory")

    def test_clipboard_watcher_ignores_stale_links_and_accepts_a_new_copy(self):
        w, clipboard = self.window, self.app.clipboard()
        url = "https://example.org/clipboard"
        clipboard.setText(url)
        w.pause_action.trigger()
        w.clip_chk.setChecked(True)
        w._clipboard_tick()
        self.assertEqual(w.list.count(), 0)
        clipboard.clear()
        w._clipboard_tick()
        clipboard.setText(url)
        w._clipboard_tick()
        self.assertEqual(w.list.itemWidget(w.list.item(0)).job.url, url)
        w.clip_chk.setChecked(False)
        clipboard.setText("https://example.org/while-off")
        w.clip_chk.setChecked(True)
        w._clipboard_tick()
        self.assertEqual(w.list.count(), 1)

    def test_corrupt_preferences_do_not_start_unattended_transfers(self):
        settings = QSettings(str(self.root / "invalid.ini"), QSettings.IniFormat)
        for key, value in (("parallel", "broken"), ("mode", "removed"), ("clip_watch", "broken"),
                           ("auto_start", "broken"), ("proxy", ["bad"]), ("sec_end", ["bad"])):
            settings.setValue(key, value)
        settings.setValue("outdir", str(self.root))
        with patch("dawn.app.QSettings", return_value=settings):
            restored = MainWindow()
        self.addCleanup(restored.close)
        self.assertEqual(restored.worker.max_parallel, 2)
        self.assertTrue(restored.btn_video.isChecked())
        self.assertFalse(restored.clip_chk.isChecked() or restored.auto_chk.isChecked() or restored._clip_timer.isActive())
        self.assertEqual((restored.folder_edit.text(), restored.proxy_edit.text(), restored.sec_end.text()),
                         (str(self.root), "", ""))

    def test_mixed_batch_cancel_retry_and_clear_keep_files_and_failures(self):
        w = self.window
        record_patch = patch.object(w.history, "record", wraps=w.history.record)
        record = record_patch.start()
        self.addCleanup(record_patch.stop)
        for name in ("first", "second"):
            with wave.open(str(self.root / f"{name}.wav"), "wb") as audio:
                audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                audio.writeframes(bytes(16000))
        jpeg = BytesIO()
        with Image.new("RGB", (1600, 1600), "#2470B5") as cover:
            cover.save(jpeg, "JPEG")
        second_audio = WAVE(self.root / "second.wav")
        second_audio.add_tags()
        second_audio.tags.add(APIC(mime="image/jpeg", type=3, data=jpeg.getvalue()))
        second_audio.save()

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
                self.assertIn("앨범아트", rows[0].status_lbl.text())
                w.status_filter.setCurrentText("실패·취소")
                w.search_edit.setText("MISSING")
                self.assertEqual([w.list.item(i).isHidden() for i in range(3)], [True, True, False])
                self.assertTrue(rows[2].detail_btn.isVisible())
                w.search_edit.setText("first")
                self.assertTrue(w.reset_btn.isVisible())
                w.reset_btn.click()
                self.assertFalse(any(w.list.item(i).isHidden() for i in range(3)))
                w.status_filter.setCurrentText("실패·취소")
                self.assertTrue(rows[1].retry_btn.isVisible())
                rows[1].retry_btn.click()
                self.assertTrue(w.list.item(1).isHidden())
                wait_for("done", "done", "error")
                preview = rows[1].icon.pixmap()
                self.assertFalse(preview.isNull())
                pixel = preview.toImage().pixelColor(preview.width() // 2, preview.height() // 2)
                self.assertLessEqual(max(abs(a - b) for a, b in zip(pixel.getRgb(), (36, 112, 181))), 3)
                self.assertCountEqual([(args.args[0].url, args.args[2]) for args in record.call_args_list],
                                      [(first, "done"), (second, "cancelled"), (missing, "error"), (second, "done")])
                with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                    w.clear_action.trigger()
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
