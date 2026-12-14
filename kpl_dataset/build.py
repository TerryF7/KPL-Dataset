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
COLLECTION_ID = 0x4B504C43  # KPLC，仅标记可由接口归档重新生成的采集库。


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


def validate_collection_target(directory: Path):
    """不允许采集命令覆盖工作库、发布件或来源不明的旧库。"""
    target = directory / DATABASE
    if target.is_symlink():
        raise ValueError(f"采集输出不能是符号链接：{target}")
    if not target.exists():
        return
    with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA application_id").fetchone() != (COLLECTION_ID,):
            raise ValueError(f"拒绝覆盖非采集库 {target}，请用 --data-dir 指定新的采集目录")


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


@contextmanager
def _checked(path):
    url = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(url, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        _validate(db)
        if "game_key" in {row[1] for row in db.execute("PRAGMA table_info(games)")}:
            from .compact import validate, work_is_full
            from .full import validate_full
            validate(db)
            if work_is_full(db):
                validate_full(db)
        yield db


def check(directory: Path):
    """校验采集库或工作库。发布目录有两版时同时比对全部公开记录。"""
    from .full import FULL_DATABASE, compare_editions
    with _checked(directory / DATABASE) as db:
        if (directory / FULL_DATABASE).exists():
            with _checked(directory / FULL_DATABASE) as full:
                compare_editions(db, full)


def build(archive_path: Path, directory: Path, revision=None):
    validate_archive_path(archive_path, directory)
    directory.mkdir(parents=True, exist_ok=True)
    with lock_data(directory), TemporaryDirectory(prefix=".kpl-build-", dir=directory) as temp:
        validate_collection_target(directory)
        staged = Path(temp) / DATABASE
        with (
            closing(Archive(archive_path, offline=True, revision=revision)) as archive,
            closing(sqlite3.connect(staged)) as db,
        ):
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(f"PRAGMA application_id={COLLECTION_ID}")
            matches.build(db, archive)
            db.commit()
            _validate(db)
        # 临时库和目标库在同一文件系统，校验通过并关闭后再原子替换。
        staged.replace(directory / DATABASE)
        return archive.revision
