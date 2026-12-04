import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "backup_hrpay.py"


class BackupUtilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name) / "data"
        self.data.mkdir()
        self.db = self.data / "hrpayroll.sqlite3"
        with sqlite3.connect(self.db) as db:
            db.executescript("""
                CREATE TABLE employees(id TEXT PRIMARY KEY);
                CREATE TABLE attendance(id INTEGER PRIMARY KEY);
                CREATE TABLE leaves(id INTEGER PRIMARY KEY);
                CREATE TABLE auth_users(username TEXT PRIMARY KEY);
                CREATE TABLE system_settings(key TEXT PRIMARY KEY, value TEXT);
                INSERT INTO employees VALUES('EMP001');
            """)

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args):
        env = os.environ.copy()
        env["HR_DATA_DIR"] = str(self.data)
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, text=True, capture_output=True)

    def test_backup_and_verified_restore_with_safety_copy(self):
        made = self.run_cli("backup", "--keep", "2")
        self.assertEqual(made.returncode, 0, made.stderr)
        backup_line = next(line for line in made.stdout.splitlines() if line.startswith("Backup created"))
        backup = Path(backup_line.split(": ", 1)[1])
        self.assertTrue(backup.is_file())
        with sqlite3.connect(self.db) as db:
            db.execute("INSERT INTO employees VALUES('EMP002')")
        restored = self.run_cli("restore", str(backup))
        self.assertEqual(restored.returncode, 0, restored.stderr)
        with sqlite3.connect(self.db) as db:
            ids = {row[0] for row in db.execute("SELECT id FROM employees")}
        self.assertEqual(ids, {"EMP001"})
        self.assertIn("Pre-restore safety backup:", restored.stdout)

    def test_rejects_non_hrpay_database(self):
        bad = self.data / "bad.sqlite3"
        with sqlite3.connect(bad) as db:
            db.execute("CREATE TABLE unrelated(value TEXT)")
        result = self.run_cli("restore", str(bad))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Not an HRPAY database", result.stderr)


if __name__ == "__main__":
    unittest.main()
