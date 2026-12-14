"""恢复固定发布件，或从已核验的工作库导出本地发布目录。"""

import hashlib
import re
import shutil
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from .build import DATABASE, check, lock_data
from .compact import COLUMNS, FULL_COLUMNS, FULL_SCHEMA, SCHEMA, require_schema
from .full import FULL_DATABASE
from .sources.matches import schedule_url

COMPACT = Path("dist/v0.3.0") / DATABASE
FULL = COMPACT.with_name(FULL_DATABASE)
SHA256 = "7b985dc80bd130a27c243984f97003bdbd7e364a52b3b293cd4a808a44310173"
FULL_SHA256 = "cb6fc72e98da7a98b12fcd1fdc167ce25594fa2323ebfa0fcf28bcd060d4669b"


def fingerprint(path: Path):
    """主文件与清单一一对应，不能忽略 WAL 中尚未合并的记录。"""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"请提供普通数据库文件：{path}")
    if any(Path(str(path) + suffix).exists() for suffix in ("-journal", "-wal", "-shm")):
        raise ValueError(f"请先关闭数据库并完成事务：{path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def new_directory(target: Path):
    """在同一文件系统构建，所有检查通过后才提供结果。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    with lock_data(target.parent), TemporaryDirectory(dir=target.parent) as temp:
        if target.is_symlink() or target.exists():
            raise FileExistsError(f"拒绝覆盖已有目录或文件：{target}")
        staged = Path(temp) / "staged"
        staged.mkdir()
        yield staged
        if target.is_symlink() or target.exists():
            raise FileExistsError(f"输出路径已被占用：{target}")
        staged.rename(target)


def _public_copy(source, target, *, full=False):
    """只从公开列取值，不复制工作库附加的表、字段、触发器、备注或空闲页。"""
    uri = source.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        require_schema(db, full=full)
    with closing(sqlite3.connect(target, uri=True)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.executescript(FULL_SCHEMA if full else SCHEMA)
        db.execute("ATTACH DATABASE ? AS original", (uri,))
        for table, columns in (FULL_COLUMNS if full else COLUMNS).items():
            fields = ",".join(columns)
            db.execute(f"INSERT INTO main.{table} ({fields}) SELECT {fields} FROM original.{table}")
        # 异常表的 detail 是公开字段，只允许已支持的接口核验记录。
        formats = {"duplicate_game_number": r"game_number=\d+", "score_slot_count_mismatch": r"score_sum=\d+ slots=\d+"}
        for issue, league, url, detail in db.execute("SELECT issue,league_id,source_url,detail FROM match_data_issues"):
            if issue not in formats or not re.fullmatch(formats[issue], detail or "") or url != schedule_url(league):
                raise ValueError("异常表含未经核验的备注或来源，不能导出发布库")
        db.commit()


def release(source: Path, directory: Path, version: str, *, full=False):
    """只写本地目录，不上传文件或创建 Git 标签。"""
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("版本格式应为 v主版本.次版本.修订号")
    target = directory / version
    before = fingerprint(source)
    with new_directory(target) as staged:
        editions = {DATABASE: SHA256}
        if full:
            editions[FULL_DATABASE] = FULL_SHA256
        sums = []
        for name, pinned in editions.items():
            database = staged / name
            if before == pinned:
                shutil.copyfile(source, database)
            elif version == COMPACT.parent.name and before == FULL_SHA256 and name == DATABASE:
                # 从完整库投影出的 SQLite 页布局可能不同。复现固定版本时取原附件再逐行对照。
                sibling = source.with_name(DATABASE)
                original = sibling if sibling != source and sibling.is_file() else COMPACT
                if not original.is_file() or fingerprint(original) != SHA256:
                    raise ValueError(f"复现固定发布版本还需要校验通过的 {COMPACT}")
                shutil.copyfile(original, database)
            else:
                _public_copy(source, database, full=name == FULL_DATABASE)
            digest = fingerprint(database)
            if before == pinned and digest != pinned:
                raise ValueError("发布件副本校验失败")
            if version == COMPACT.parent.name and digest != pinned:
                raise ValueError("不能用变化后的数据冒充固定发布版本")
            sums.append(f"{digest}  {name}\n")
        check(staged)
        if before != fingerprint(source):
            raise ValueError("导出过程中工作库发生变化")
        (staged / "SHA256SUMS").write_text("".join(sums), encoding="ascii")
    return target


def restore(source: Path, directory: Path, *, replace=False, full=False):
    """在目标目录校验完整副本，确认后一次替换，不修改发布件。"""
    target = directory / DATABASE
    pinned, expected = (FULL, FULL_SHA256) if full else (COMPACT, SHA256)
    if not source.is_file():
        raise FileNotFoundError(f"请下载 {pinned} 或用 --source 指定发布件")
    directory.mkdir(parents=True, exist_ok=True)
    with lock_data(directory), TemporaryDirectory(dir=directory) as temp:
        if target.is_symlink() or (target.exists() and source.samefile(target)):
            raise ValueError(f"工作库路径异常或与发布件相同：{target}")
        if target.exists() and not replace:
            raise FileExistsError(f"{target} 已存在，确认替换请指定 --replace")
        staged = Path(temp) / DATABASE
        if fingerprint(source) != expected:
            raise ValueError(f"{source} 与 {pinned} 的 SHA-256 不匹配")
        shutil.copyfile(source, staged)
        if fingerprint(staged) != expected:
            raise ValueError("工作库副本 SHA-256 不匹配")
        check(staged.parent)
        if any(directory.glob(DATABASE + "-*")):
            raise ValueError("工作库存在事务文件，请关闭数据库并确认事务已完成")
        if replace:
            staged.replace(target)
        else:
            target.hardlink_to(staged)
