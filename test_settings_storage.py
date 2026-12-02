import tempfile
import unittest
from pathlib import Path

import automatic


class SettingsStorageTest(unittest.TestCase):
    def test_a_cut_short_write_falls_back_to_the_last_good_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "routing-rules.json"
            automatic.write_json(path, [{"id": "youtube"}])
            path.write_text("", encoding="utf-8")  # what a crash in the middle of a write leaves
            self.assertEqual(automatic.read_json(path), [{"id": "youtube"}])
            self.assertEqual(sorted(item.name for item in Path(folder).iterdir()),
                             ["routing-rules.json", "routing-rules.json.bak"])

    def test_without_a_copy_the_error_is_still_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "strict.json"
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(ValueError):
                automatic.read_json(path)


if __name__ == "__main__":
    unittest.main()
