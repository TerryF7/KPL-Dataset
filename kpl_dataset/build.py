"""用只读的腾讯赛事响应从零构建 SQLite 数据库。"""

import fcntl
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from .archive import Archive
from .sources import matches

DATABASE = "kpl-data.sqlite3"


@contextmanager
def lock_data(directory: Path):
    """对数据目录加独占锁。关闭目录描述符时自动释放，无需创建锁文件。"""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def validate_archive_path(archive_path: Path, directory: Path):
    target = directory / DATABASE
    if archive_path.resolve() == target.resolve() or (
        archive_path.exists() and target.exists() and archive_path.samefile(target)
    ):
        raise ValueError(f"原始归档路径与输出文件冲突：{DATABASE}")


def _validate(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("SQLite 完整性或外键检查失败")
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if tables != {"leagues", "matches", "games", "schedule_slots", "lineups", "bp_actions", "match_data_issues"}:
        raise ValueError("数据库表结构与赛事接口数据集不一致")
    if db.execute("SELECT 1 FROM leagues WHERE schedule_status!='available'").fetchone():
        raise ValueError("归档缺少赛事赛程，请先补齐响应")
    if db.execute("SELECT 1 FROM games WHERE source_sha256 IS NULL").fetchone():
        raise ValueError("归档缺少小局详情，请先补齐响应")
    if not db.execute("SELECT 1 FROM games").fetchone():
        raise ValueError("归档中没有小局")


def check(directory: Path):
    """只读校验 SQLite 数据库及赛事数据完整性。"""
    url = (directory / DATABASE).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(url, uri=True)) as db:
        _validate(db)


def build(archive_path: Path, directory: Path, revision=None):
    validate_archive_path(archive_path, directory)
    directory.mkdir(parents=True, exist_ok=True)
    with lock_data(directory), TemporaryDirectory(prefix=".kpl-build-", dir=directory) as temp:
        staged = Path(temp) / DATABASE
        with (
            closing(Archive(archive_path, offline=True, revision=revision)) as archive,
            closing(sqlite3.connect(staged)) as db,
        ):
            db.execute("PRAGMA foreign_keys=ON")
            matches.build(db, archive)
            db.commit()
            _validate(db)
        # 临时库和目标库在同一文件系统，校验通过并关闭后再原子替换。
        staged.replace(directory / DATABASE)
        return archive.revision
