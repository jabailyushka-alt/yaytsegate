from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import product
import setup_launcher
import windows_shortcuts


class TestShortcuts(unittest.TestCase):
    def test_cyrillic_shortcut_and_existing_links(self):
        with TemporaryDirectory(prefix="Папка пользователя ") as folder:
            root = Path(folder)
            programs = root / "Меню Пуск"
            legacy = programs / product.LEGACY_NAME
            legacy.mkdir(parents=True)
            new = root / "Установки" / "app-new" / "ClaudeGate.exe"
            old = new.parent.parent / "app-old" / "ClaudeGate.exe"
            unrelated = root / "Другой файл.exe"
            for target in (new, old, unrelated):
                target.parent.mkdir(exist_ok=True, parents=True)
                target.touch()

            previous = legacy / "Claude Web.lnk"
            external = legacy / (product.LEGACY_NAME + ".lnk")
            windows_shortcuts.write(previous, old, "--open-web")
            windows_shortcuts.write(external, unrelated)
            created = setup_launcher.shortcuts(new, programs)

            self.assertEqual(windows_shortcuts.read(created), (new, ""))
            self.assertEqual(windows_shortcuts.read(previous), (new, "--open-web"))
            self.assertEqual(windows_shortcuts.read(external), (unrelated, ""))

    def test_missing_start_menu_permissions_are_recorded(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(windows_shortcuts, "programs_folder", side_effect=OSError("test failure")):
                setup_launcher.refresh_shortcuts(root / "app-new" / "ClaudeGate.exe")
            self.assertEqual((root / "shortcut-error.txt").read_text(encoding="utf-8"), "test failure")


if __name__ == "__main__":
    unittest.main()
