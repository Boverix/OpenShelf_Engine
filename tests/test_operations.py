import contextlib
import io
import json
import subprocess
import unittest

from openshelf import engine, jobs, maintenance
from openshelf.catalog import inspector
from openshelf.cli import main

from .support import EngineCase, works


class MaintenanceTests(EngineCase):
    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return main(["--config", str(self.dir / "config.yaml"), *argv]), out.getvalue()

    def test_backup_is_restorable_and_rotated(self):
        self.load("crossref", self.write("w.jsonl", works(20)))
        directory = self.dir / "data" / "backups"
        directory.mkdir(parents=True, exist_ok=True)
        for day in (1, 2, 3):
            (directory / f"openshelf-2020010{day}-000000.dump").write_bytes(b"old")
        (directory / "keep-me.dump").write_bytes(b"mine")
        code, output = self.cli("database", "backup", "--keep", "2")
        self.assertEqual(code, 0, output)
        names = sorted(p.name for p in directory.iterdir())
        self.assertEqual(len(names), 3, names)
        self.assertIn("keep-me.dump", names)
        newest = next(p for p in directory.glob("openshelf-*.dump") if "2020" not in p.name)
        # Lose everything, then restore the dump.
        self.conn.execute(f'DROP SCHEMA "{self.conn.schema}" CASCADE')
        subprocess.run(["pg_restore", "--exit-on-error", "--no-owner", f"--dbname={self.conn.url}", str(newest)],
                       check=True, capture_output=True)
        self.assertEqual(self.count("documents"), 20)
        self.assertEqual(self.cli("database", "check")[0], 0)

    def test_only_interrupted_jobs_resume_at_boot(self):
        first = inspector.register_file(self.conn, self.config, "crossref", self.write("a.jsonl", works(5)))
        second = inspector.register_file(self.conn, self.config, "crossref", self.write("b.jsonl", works(5, 10)))
        crashed, paused = engine.create_import(self.conn, first), engine.create_import(self.conn, second)
        jobs.claim(self.conn, crashed)  # as left by a process that died
        jobs.request(self.conn, paused, "pause")
        self.assertEqual(jobs.recover_interrupted(self.conn, self.config), 1)
        self.assertEqual(jobs.interrupted(self.conn), [crashed])
        self.assertEqual(self.cli("jobs", "resume-interrupted")[0], 0)
        self.assertEqual(jobs.get(self.conn, crashed)["status"], jobs.COMPLETED)
        self.assertEqual(jobs.get(self.conn, paused)["status"], jobs.PAUSED)

    def test_status_check_warns_below_reserve(self):
        self.assertEqual(self.cli("status", "--check")[0], 0)
        (self.dir / "config.yaml").write_text("storage:\n  reserve_gb: 100000000\n" + self.database_settings)
        self.assertEqual(self.cli("status", "--check")[0], 1)


if __name__ == "__main__":
    unittest.main()
