import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QMessageBox

from dawn.results import _select_file, result_location, reveal_output


class ResultLocationTest(unittest.TestCase):
    def test_unrelated_and_missing_paths_never_become_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/'destination'
            root.mkdir()
            unrelated = Path(tmp)/'elsewhere.mp4'
            unrelated.touch()
            self.assertEqual(result_location(str(root), [(None,str(unrelated)),(None,str(root/'missing.mp4'))], False), {})
            target = root/'강의, part 1.mp4'
            target.touch()
            with patch('dawn.results._select_file', return_value=True) as select, patch('PySide6.QtGui.QDesktopServices.openUrl') as open_url:
                reveal_output(None,str(target),str(root),'file')
                select.assert_called_once_with(str(target))
                open_url.assert_not_called()
            target.unlink()
            with patch.object(QMessageBox,'question',side_effect=[QMessageBox.No,QMessageBox.Yes]), patch('PySide6.QtGui.QDesktopServices.openUrl',return_value=True) as open_url:
                reveal_output(None,str(target),str(root),'file')
                open_url.assert_not_called()
                reveal_output(None,str(target),str(root),'file')
                self.assertEqual(Path(open_url.call_args.args[0].toLocalFile()),root)
            with patch('PySide6.QtGui.QDesktopServices.openUrl',return_value=True) as open_url:
                nested = root/'playlist'; nested.mkdir()
                reveal_output(None,str(nested),str(root),'directory')
                self.assertEqual(Path(open_url.call_args.args[0].toLocalFile()),nested)

    @unittest.skipUnless(os.environ.get('GITHUB_ACTIONS') == 'true' and sys.platform in ('darwin','win32'), 'native file manager on a disposable release runner')
    def test_platform_file_manager_accepts_unicode_filename(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder)/'강의, part 1.mp4'
            file.touch()
            self.assertTrue(_select_file(str(file)))
