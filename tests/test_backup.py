import datetime as dt
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import zipfile

from bot.backup import backup_database, daily_backup


class BackupTests(unittest.TestCase):
    def test_sqlite_online_backup_includes_wal_and_retains_two_slots(self):
        with tempfile.TemporaryDirectory() as work:
            root=Path(work)
            src=root/"live.db";salt=root/"salt";salt.write_bytes(b"s"*32)
            target=root/"daily"
            with closing(sqlite3.connect(src)) as c:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("CREATE TABLE utility_documents(pdf BLOB)")
                c.execute("INSERT INTO utility_documents VALUES (?)",(b"%PDF-synthetic",))
                c.commit()
                for n in range(3):
                    c.execute("INSERT INTO utility_documents VALUES (?)",(bytes([n]),));c.commit()
                    p=daily_backup(src,target,salt,dt.date(2025,1,1+n))
                    self.assertEqual(p.stat().st_mode & 0o777,0o600)
                self.assertEqual(len(list(target.glob("*.zip"))),2)
                with zipfile.ZipFile(p) as z:
                    self.assertEqual(z.read("utility-identity-salt"),salt.read_bytes())
                    restored=root/"restored.db";restored.write_bytes(z.read("finance_assistant.db"))
                with closing(sqlite3.connect(restored)) as copy:
                    self.assertEqual(copy.execute("SELECT COUNT(*) FROM utility_documents").fetchone()[0],4)
                    self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0],"ok")
                direct=root/"manual.db";backup_database(src,direct)
                self.assertEqual(direct.stat().st_mode & 0o777,0o600)
                # A failed backup leaves the prior valid slot in place.
                before=p.read_bytes()
                with patch("bot.backup.backup_database",side_effect=RuntimeError("test")):
                    with self.assertRaises(RuntimeError):daily_backup(src,target,salt,dt.date(2025,1,3))
                self.assertEqual(p.read_bytes(),before)
                self.assertEqual(len(list(target.iterdir())),2)
