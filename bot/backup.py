"""Consistent SQLite backup and bounded private daily archive (stdlib only)."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date
import os
from pathlib import Path
import sqlite3
import tempfile
import zipfile


def sync_replace(temp: Path, target: Path):
    with temp.open("rb") as f:
        os.fsync(f.fileno())
    os.replace(temp,target)
    fd=os.open(target.parent,os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


def backup_database(source: Path, target: Path):
    source=Path(source).resolve()
    target=Path(target).absolute()
    if source==target.resolve() or target.is_symlink():raise ValueError("unsafe backup target")
    fd,name=tempfile.mkstemp(prefix=".sqlite-backup-",dir=target.parent)
    os.close(fd);temp=Path(name)
    try:
        with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=30)) as src,closing(sqlite3.connect(temp)) as dst:
            src.backup(dst,pages=128,sleep=0.1)
            if dst.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
                raise RuntimeError("SQLite backup integrity check failed")
        os.chmod(temp,0o600)
        sync_replace(temp,target)
    finally:temp.unlink(missing_ok=True)
    return target


def daily_backup(source: Path,directory: Path,salt_path: Path,today: date | None=None):
    directory=Path(directory)
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise ValueError("backup directory must be private")
    salt=Path(salt_path).read_bytes()
    if len(salt)!=32:raise ValueError("invalid utility identity salt")
    # Two rotating daily slots, including the identity salt needed for meter deduplication.
    target=directory/f"daily-{(today or date.today()).toordinal()%2}.zip"
    if target.is_symlink():raise ValueError("unsafe archive target")
    fd,name=tempfile.mkstemp(prefix=".daily-backup-",dir=directory)
    os.close(fd);temp=Path(name)
    try:
        with tempfile.TemporaryDirectory(prefix=".sqlite-work-",dir=directory) as work:
            snapshot=backup_database(source,Path(work)/"finance_assistant.db")
            with zipfile.ZipFile(temp,"w",compression=zipfile.ZIP_DEFLATED) as archive:
                archive.write(snapshot,"finance_assistant.db")
                archive.writestr("utility-identity-salt",salt)
            with zipfile.ZipFile(temp) as archive:
                if set(archive.namelist())!={"finance_assistant.db","utility-identity-salt"} or archive.testzip() is not None:
                    raise RuntimeError("backup archive verification failed")
        os.chmod(temp,0o600)
        sync_replace(temp,target)
    finally:temp.unlink(missing_ok=True)
    return target


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for key in ("source","directory","salt"):
        p.add_argument("--"+key,required=True,type=Path)
    args=p.parse_args()
    os.umask(0o077)
    result=daily_backup(args.source,args.directory,args.salt)
    print("Verified daily backup:",result.name,"bytes:",result.stat().st_size)
