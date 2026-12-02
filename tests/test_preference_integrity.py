import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFileDialog

from dawn.downloader import CookieConfig
from dawn.recovery import LoginFields


class LoginPreferencesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["dawn-login-test", "-platform", "offscreen"])

    def setUp(self):
        self.login = LoginFields()
        self.addCleanup(self.login.close)

    def test_corrupt_cookie_file_does_not_discard_the_selected_browser(self):
        for bad_path in (["cookie.txt"], "invalid\x00name"):
            with self.subTest(path=bad_path):
                self.login.set_config(CookieConfig("firefox", bad_path))
                self.assertEqual(self.login.config(), CookieConfig(browser="firefox"))

    def test_picker_keeps_exact_cookie_filename_and_deselects_browser(self):
        self.login.set_config(CookieConfig(browser="firefox"))
        path = "/downloads/cookies.txt "
        with patch.object(QFileDialog, "getOpenFileName", return_value=(path, "")):
            self.login._pick()
        self.assertEqual(self.login.config().ydl_opts(), {"cookiefile": path})
