from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import privacy_cleanup as cleanup


class CleanupTests(unittest.TestCase):
    def test_exceptions_are_empty_by_default(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(cleanup, "COOKIE_EXCEPTIONS", Path(folder) / "exceptions.json"):
            self.assertEqual(cleanup.cookie_exceptions(), ())
            cleanup.save_exceptions(["https://keep.test/path"])
            self.assertEqual(cleanup.cookie_exceptions(), ("keep.test",))

    def test_cookie_exceptions_preserve_subdomains_and_partitions(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "Cookies"
            with closing(sqlite3.connect(file)) as db:
                db.execute("CREATE TABLE cookies (host_key TEXT, top_frame_site_key TEXT)")
                db.executemany("INSERT INTO cookies VALUES (?,?)", [
                    ("example.net", ""),
                    (".auth.example.net", ""),
                    ("inside.other.test", "https://example.net"),
                    ("example.net.other.test", ""),
                    ("keep.test", ""),
                ])
                db.commit()
            exceptions = (cleanup.normalize_exception("https://EXAMPLE.net/profile"),)
            self.assertEqual(exceptions, ("example.net",))
            self.assertEqual(cleanup.cookie_rows(file, exceptions=exceptions), 2)
            with closing(sqlite3.connect(file)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM cookies").fetchone()[0], 3)
