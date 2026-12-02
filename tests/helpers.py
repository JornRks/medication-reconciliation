"""Shared setup for tests: a temporary database, storage folder, and demo accounts."""

import shutil
import tempfile
import unittest
from pathlib import Path

from medrec import auth, db

STAFF = "staff_test"
PSYCHIATRIST = "psychiatrist_test"
STAFF_PASSWORD = "staff-test-password"
PSYCHIATRIST_PASSWORD = "psychiatrist-test-password"


def make_accounts():
    # Low iteration count keeps tests fast; real hashes use the default.
    return {
        STAFF: {"role": "staff", "password_hash": auth.hash_password(STAFF_PASSWORD, iterations=1000)},
        PSYCHIATRIST: {
            "role": "psychiatrist",
            "password_hash": auth.hash_password(PSYCHIATRIST_PASSWORD, iterations=1000),
        },
    }


class TempAppTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="medrec-test-"))
        self.db_path = self.temp_dir / "medrec.db"
        self.storage_dir = self.temp_dir / "uploads"
        self.accounts = make_accounts()
        self.conn = self.open_connection()

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def open_connection(self):
        conn = db.connect(self.db_path)
        db.init_db(conn)
        return conn

    def staff_token(self):
        return auth.login(self.conn, self.accounts, STAFF, STAFF_PASSWORD)

    def psychiatrist_token(self):
        return auth.login(self.conn, self.accounts, PSYCHIATRIST, PSYCHIATRIST_PASSWORD)

    def stored_files(self):
        if not self.storage_dir.exists():
            return []
        return sorted(path.name for path in self.storage_dir.iterdir())

    def document_count(self):
        return self.conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
