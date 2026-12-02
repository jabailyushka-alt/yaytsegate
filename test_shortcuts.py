import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import product
import setup_launcher
import windows_shortcuts


class TestShortcuts(unittest.TestCase):
    def test_detection_and_shortcuts_leave_other_installations_alone(self):
        with TemporaryDirectory(prefix="Папка пользователя ") as folder:
            root = Path(folder)
            other = root / "OtherGate" / product.STATE_FILE
            other.parent.mkdir()
            unrelated = root / "OtherGate.exe"
            unrelated.touch()
            other.write_text(json.dumps({"ready": True, "exe": str(unrelated)}), encoding="utf-8")
            self.assertIsNone(setup_launcher.active_executable(root))
            active = root / product.APP_ID / product.STATE_FILE
            active.parent.mkdir()
            exe = root / "Custom folder" / "app-0123456789abcdef" / product.EXECUTABLE
            exe.parent.mkdir(parents=True)
            exe.touch()
            active.write_text(json.dumps({"ready": True, "exe": str(exe)}), encoding="utf-8")
            self.assertEqual(setup_launcher.active_executable(root), exe)
            programs = root / "Меню Пуск"
            other_shortcut = programs / "Other gate.lnk"
            programs.mkdir()
            windows_shortcuts.write(other_shortcut, unrelated)
            created = setup_launcher.shortcuts(exe, programs)
            self.assertEqual(created.name, product.NAME + ".lnk")
            self.assertEqual(windows_shortcuts.read(created), (exe, ""))
            self.assertEqual(windows_shortcuts.read(other_shortcut), (unrelated, ""))

    def test_rejects_automated_install_flags(self):
        with patch.object(setup_launcher.sys, "argv", [product.INSTALLER, "--silent-update", "0" * 64]):
            self.assertEqual(setup_launcher.main(), 1)

    def test_missing_start_menu_permissions_are_recorded(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(windows_shortcuts, "programs_folder", side_effect=OSError("test failure")):
                setup_launcher.refresh_shortcuts(root / "app-new" / product.EXECUTABLE)
            self.assertEqual((root / "shortcut-error.txt").read_text(encoding="utf-8"), "test failure")


if __name__ == "__main__":
    unittest.main()
