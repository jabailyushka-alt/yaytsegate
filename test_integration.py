from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import automatic
import integration
import product


class InstallationTests(unittest.TestCase):
    def test_setup_owns_only_its_background_task_and_settings(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / product.STATE_FILE
            preferences = root / "preferences.json"
            exe = root / product.EXECUTABLE
            exe.touch()
            with (patch.object(integration, "STATE", state), patch.object(automatic, "PREFS", preferences),
                  patch.object(integration, "inspect_task", return_value=None),
                  patch.object(integration, "valid_v2ray", return_value=True),
                  patch.object(integration, "install_task") as install,
                  patch.object(integration, "verify_worker") as verify,
                  patch.object(integration, "replace_task") as restore):
                self.assertTrue(integration.prepare_global(root, exe)["ready"])
                install.assert_called_once_with(exe.resolve())
                verify.assert_called_once_with(exe.resolve())
                self.assertEqual(automatic.preferences(), (set(), None))
                self.assertFalse(preferences.exists())
                integration.rollback()
                restore.assert_called_once_with(None, str(exe.resolve()))
                self.assertFalse(state.exists())

    def test_fresh_setup_refuses_to_replace_an_unowned_task(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            exe = root / product.EXECUTABLE
            exe.touch()
            registered = {"count": 1, "args": "--background", "exe": str(root / "OtherGate.exe")}
            with (patch.object(integration, "STATE", root / product.STATE_FILE),
                  patch.object(integration, "inspect_task", return_value=registered),
                  patch.object(integration, "valid_v2ray", return_value=True),
                  patch.object(integration, "install_task") as install):
                with self.assertRaises(RuntimeError):
                    integration.prepare_global(root, exe)
                install.assert_not_called()
                self.assertIsNone(integration.state())

    def test_failed_upgrade_restores_previous_task_and_state(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            exe = root / "new" / product.EXECUTABLE
            exe.parent.mkdir()
            exe.touch()
            previous = root / "old" / product.EXECUTABLE
            registered = {"count": 1, "args": "--background", "exe": str(previous), "running": True}
            record = {"ready": True, "exe": str(previous), "version": product.VERSION}
            with (patch.object(integration, "STATE", root / product.STATE_FILE),
                  patch.object(integration, "inspect_task", return_value=registered),
                  patch.object(integration, "valid_v2ray", return_value=True),
                  patch.object(integration, "install_task"),
                  patch.object(integration, "verify_worker", side_effect=RuntimeError("failure")),
                  patch.object(integration, "replace_task") as restore):
                integration.write_state(record)
                with self.assertRaisesRegex(RuntimeError, "failure"):
                    integration.prepare_global(root, exe)
                restore.assert_called_once_with(registered, exe.resolve())
                self.assertEqual(integration.state(), record)
