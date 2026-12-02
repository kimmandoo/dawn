import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from dawn.downloader import CookieConfig, DownloadJob
from dawn.history import HistoryDialog


class HistoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["dawn-history-test", "-platform", "offscreen"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dialog = self.open_dialog()
        self.job = DownloadJob("https://sensitive:user@example.org/path?key=secret", outdir=tmp.name,
                               mode="audio", audio_codec="flac", proxy="proxy-secret",
                               cookies=CookieConfig(cookie_file="cookie-secret"))

    def open_dialog(self):
        settings = QSettings(str(self.root / "preferences.ini"), QSettings.IniFormat)
        dialog = HistoryDialog(settings, None)
        self.addCleanup(dialog.close)
        return dialog

    def answer(self, button, label):
        observed = []

        def click_answer():
            box = self.app.activeModalWidget()
            if isinstance(box, QMessageBox):
                for action in box.buttons():
                    if action.text() == label:
                        observed.append(label)
                        action.click()
                        return
                box.reject()

        QTimer.singleShot(0, click_answer)
        button.click()
        self.assertEqual(observed, [label])

    def test_default_off_and_no_retroactive_recording(self):
        d = self.dialog
        d.record(self.job, "비공개", "done")
        self.assertEqual(d.settings.allKeys(), [])
        d.toggle.click()
        self.assertEqual(d.list.count(), 0)
        d.record(self.job, "진행 중", "running")
        d.record(self.job, "새 기록", "error")
        d.settings.sync()
        restored = self.open_dialog()
        self.assertEqual(restored.list.count(), 1)
        self.assertEqual(restored.list.item(0).data(Qt.UserRole)["title"], "새 기록")

    def test_restore_retains_newest_safe_summaries_without_opening_folders(self):
        d = self.dialog
        d.toggle.click()
        for i in range(101):
            d.record(self.job, f"항목 {i}", "done")
        d.record(self.job, self.job.url, "cancelled")
        d.record(self.job, "링크 https://private.invalid/signed?key=other", "skipped")
        d.settings.sync()
        raw = d.settings.value("history/resultsV1")
        rows = json.loads(raw)
        self.assertEqual(len(rows), 100)
        self.assertEqual(set(rows[0]), {"title", "timestamp", "status", "format", "destination"})
        self.assertEqual(rows[0]["destination"], str(self.root))
        self.assertEqual(rows[0]["format"], "flac")
        for secret in ("sensitive", "example.org", "secret", "private.invalid", "key=", "cookie", "proxy"):
            self.assertNotIn(secret, raw)
        with patch("PySide6.QtGui.QDesktopServices.openUrl") as open_url:
            second = self.open_dialog()
            second.open()
            self.app.processEvents()
            open_url.assert_not_called()
        self.assertTrue(second.enabled)
        self.assertEqual(second.list.count(), 100)
        self.assertEqual([second.list.item(i).data(Qt.UserRole)["title"] for i in range(100)],
                         ["FLAC 다운로드"] * 2 + [f"항목 {i}" for i in range(100, 2, -1)])
        self.assertEqual([second.list.item(i).data(Qt.UserRole)["status"] for i in (0, 1)], ["skipped", "cancelled"])

    def test_erase_selection_then_clear_without_touching_files(self):
        saved = self.root / "노래.flac"
        saved.write_bytes(b"keep this")
        d = self.dialog
        d.toggle.click()
        for name in ("하나", "둘", "셋", "넷"):
            d.record(self.job, name, "done")
        d.list.item(0).setSelected(True)
        d.list.item(2).setSelected(True)
        self.answer(d.remove, "선택 삭제")
        self.assertEqual([r['title'] for r in json.loads(d.settings.value("history/resultsV1"))], ["셋", "하나"])
        self.answer(d.clear, "취소")
        self.assertEqual(d.list.count(), 2)
        self.answer(d.clear, "전체 삭제")
        d.settings.sync()
        restored = self.open_dialog()
        self.assertTrue(restored.enabled)
        self.assertEqual(restored.list.count(), 0)
        self.assertEqual(saved.read_bytes(), b"keep this")

    def test_disable_requires_erasure_and_can_be_cancelled(self):
        d = self.dialog
        d.toggle.click()
        d.record(self.job, "유지", "done")
        self.answer(d.toggle, "취소")
        self.assertTrue(d.enabled)
        self.assertEqual(d.list.count(), 1)
        self.answer(d.toggle, "모두 지우고 끄기")
        d.record(self.job, "비공개", "done")
        d.settings.sync()
        self.assertFalse(self.open_dialog().enabled)
        self.assertFalse(d.settings.contains("history/resultsV1"))

    def test_upgrade_does_not_expand_history_until_consented_and_restores_exact_result(self):
        self.dialog.settings.setValue("history/enabled", True)
        self.dialog.settings.sync()
        d = self.open_dialog()
        file = self.root / "강의, 1.flac"
        file.touch()
        args = {"result_path": str(file), "result_kind": "file"}
        d.record(self.job, "강의 1", "done", **args)
        self.assertNotIn("result_path", d.list.item(0).data(Qt.UserRole))
        d.consent.click()
        d.record(self.job, "강의 1", "done", **args)
        d.record(self.job, self.job.url, "done", **args)
        d.settings.sync()
        other = self.open_dialog()
        self.assertNotIn("result_path", other.list.item(0).data(Qt.UserRole))
        other.list.setCurrentRow(1)
        with patch("dawn.results._select_file", return_value=True) as reveal:
            other.folder.click()
            reveal.assert_called_once_with(str(file))
        other.list.setCurrentRow(2)
        with patch("PySide6.QtGui.QDesktopServices.openUrl", return_value=True) as open_dir:
            other.folder.click()
            self.assertEqual(Path(open_dir.call_args.args[0].toLocalFile()), self.root)

    def test_disabled_history_erases_residual_rows_and_path_consent_on_launch(self):
        settings = self.dialog.settings
        settings.setValue("history/rememberResultPath", True)
        settings.setValue("history/resultsV1", '["residual secret"]')
        settings.setValue("outdir", str(self.root))
        settings.sync()

        restored = self.open_dialog()
        self.assertFalse(restored.enabled)
        self.assertFalse(restored.settings.contains("history/resultsV1"))
        self.assertFalse(restored.settings.contains("history/rememberResultPath"))
        self.assertEqual(restored.settings.value("outdir"), str(self.root))

    def test_missing_or_corrupt_path_consent_scrubs_old_targets_without_losing_history(self):
        d = self.dialog
        d.toggle.click()
        path = str(self.root / "private-name.flac")
        d.record(self.job, "정상 기록", "done", result_path=path, result_kind="file")
        saved = d.settings.value("history/resultsV1")
        for flag in (None, False, "broken"):
            with self.subTest(flag=flag):
                if flag is None:
                    d.settings.remove("history/rememberResultPath")
                else:
                    d.settings.setValue("history/rememberResultPath", flag)
                d.settings.setValue("history/resultsV1", saved)
                d.settings.sync()
                restored = self.open_dialog()
                self.assertNotIn("private-name", restored.settings.value("history/resultsV1"))
                restored.record(self.job, "다음 기록", "done", result_path=path, result_kind="file")
                rows = json.loads(restored.settings.value("history/resultsV1"))
                self.assertEqual([r["title"] for r in rows], ["다음 기록", "정상 기록"])
                self.assertTrue(all("result_path" not in r and "result_kind" not in r for r in rows))
                self.assertEqual(rows[1]["destination"], str(self.root))

    def test_invalid_or_link_bearing_targets_keep_only_the_safe_summary(self):
        d = self.dialog
        d.toggle.click()
        path = str(self.root / "private.example")
        d.record(self.job, "목록", "done", result_path=path, result_kind="directory")
        summary = d.list.item(0).data(Qt.UserRole)
        self.assertNotIn("result_path", summary)

        rows = [dict(summary, result_path=target, result_kind=kind)
                for target, kind in ((path, "directory"), (str(self.root.parent / "secret"), "file"),
                                     (str(self.root / "secret.example" / ".." / "song.flac"), "file"),
                                     (str(self.root / "invalid\x00name"), "file"), (None, "file"))]
        rows.append(dict(summary, url=self.job.url))
        d.settings.setValue("history/resultsV1", json.dumps(rows))
        d.settings.sync()
        restored = self.open_dialog()
        self.assertEqual(restored.list.count(), 5)
        self.assertEqual(json.loads(restored.settings.value("history/resultsV1")), [summary] * 5)

    def test_malformed_or_unknown_rows_are_ignored(self):
        settings = self.dialog.settings
        settings.setValue("history/enabled", True)
        for value in ("{", '{"old":[]}', '[null,{"url":"old link"}]'):
            with self.subTest(value=value):
                settings.setValue("history/resultsV1", value)
                settings.sync()
                self.assertEqual(self.open_dialog().list.count(), 0)
