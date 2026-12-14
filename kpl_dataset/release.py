"""将固定版本的精简发布件恢复为工作库，不运行接口采集。"""

import hashlib
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from .build import DATABASE, check, lock_data

COMPACT = Path("dist/v0.3.0") / DATABASE
SHA256 = "7b985dc80bd130a27c243984f97003bdbd7e364a52b3b293cd4a808a44310173"


def restore(source: Path, directory: Path, *, replace=False):
    """在目标目录校验完整副本，确认后一次替换，不修改发布件。"""
    target = directory / DATABASE
    if not source.is_file():
        raise FileNotFoundError(f"请下载 {COMPACT} 或用 --source 指定精简版文件")
    directory.mkdir(parents=True, exist_ok=True)
    with lock_data(directory), TemporaryDirectory(dir=directory) as temp:
        if target.is_symlink() or (target.exists() and source.samefile(target)):
            raise ValueError(f"工作库路径异常或与发布件相同：{target}")
        if target.exists() and not replace:
            raise FileExistsError(f"{target} 已存在，确认替换请指定 --replace")
        staged = Path(temp) / DATABASE
        shutil.copyfile(source, staged)
        with staged.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
                raise ValueError(f"{source} 不是 {COMPACT} 对应的精简版，SHA-256 不匹配")
        check(staged.parent)
        if any(directory.glob(DATABASE + "-*")):
            raise ValueError("工作库存在事务文件，请关闭数据库并确认事务已完成")
        if replace:
            staged.replace(target)
        else:
            target.hardlink_to(staged)
