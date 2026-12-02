import sys
import unittest
import winreg as reg

import client_autostart as autostart

ROOT = r"Software\YaytsegateTest\Run"
APPROVED = r"Software\YaytsegateTest\Approved"


class ClientAutostartTest(unittest.TestCase):
    """Works on a throwaway key, never on the real Run key."""

    def tearDown(self):
        for key in (ROOT, APPROVED, r"Software\YaytsegateTest"):
            try:
                reg.DeleteKey(reg.HKEY_CURRENT_USER, key)
            except OSError:
                pass

    def test_turn_on_and_off(self):
        exe = sys.executable
        self.assertFalse(autostart.enabled(exe, ROOT, APPROVED))
        autostart.set_enabled(exe, True, ROOT, APPROVED)
        self.assertTrue(autostart.enabled(exe, ROOT, APPROVED))
        autostart.set_enabled(exe, False, ROOT, APPROVED)
        self.assertFalse(autostart.enabled(exe, ROOT, APPROVED))

    def test_clients_own_entry_counts_and_task_manager_disable_is_respected(self):
        exe = sys.executable
        with reg.CreateKey(reg.HKEY_CURRENT_USER, ROOT) as key:
            reg.SetValueEx(key, "v2rayN", 0, reg.REG_SZ, f'"{exe}" -minimized')
        self.assertTrue(autostart.enabled(exe, ROOT, APPROVED))
        with reg.CreateKey(reg.HKEY_CURRENT_USER, APPROVED) as key:
            reg.SetValueEx(key, "v2rayN", 0, reg.REG_BINARY, b"\x03" + b"\x00" * 11)
        self.assertFalse(autostart.enabled(exe, ROOT, APPROVED))
        autostart.set_enabled(exe, True, ROOT, APPROVED)
        self.assertTrue(autostart.enabled(exe, ROOT, APPROVED))
        self.assertEqual(autostart.entries(exe, ROOT), ["v2rayN"])  # no second entry


if __name__ == "__main__":
    unittest.main()
