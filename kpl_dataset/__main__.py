"""腾讯赛事接口数据集命令行。"""

import argparse
from contextlib import closing
from pathlib import Path

from .archive import Archive
from .build import DATABASE, build, check, validate_archive_path, validate_collection_target
from .release import COMPACT, restore
from .sources.matches import collect

WORK = Path("data")
COLLECTED = WORK / "collected"


def add_options(sub, action):
    sub.set_defaults(command=action)
    default = WORK if action == "check" else COLLECTED
    sub.add_argument("--data-dir", type=Path, help=f"数据目录，默认 ./{default}")
    if action != "check":
        sub.add_argument("--archive", type=Path, help="本地响应归档，默认在 data 或指定的 --data-dir 下的 raw/kpl/responses.sqlite3")
    if action == "collect":
        sub.add_argument("--refresh", action="store_true", help="刷新赛事目录、赛程和未完结或缺少 BP 的小局")
    if action == "build":
        sub.add_argument("--revision", type=int, help="只读到归档中指定的观测序号")


def run(args):
    if args.command == "restore":
        restore(args.source, WORK, replace=args.replace)
        print(f"已从 {args.source} 核验并恢复精简版到 {WORK / DATABASE}。")
        return
    if args.command == "check":
        check(args.data_dir or WORK)
        print("SQLite 数据库校验通过。")
        return
    directory = args.data_dir or COLLECTED
    path = args.archive or (args.data_dir or WORK) / "raw/kpl/responses.sqlite3"
    if args.command in ("collect", "update"):
        validate_archive_path(path, WORK)
        validate_archive_path(path, directory)
        if args.command == "update":
            validate_collection_target(directory)
        with closing(Archive(path)) as archive:
            failed = collect(archive, refresh=args.command == "update" or args.refresh)
        if failed:
            raise SystemExit(f"腾讯接口采集未完成，{failed} 个请求失败。已保留成功响应，未替换数据文件。")
    if args.command != "collect":
        revision = build(path, directory, getattr(args, "revision", None))
        print(f"已从归档序号 {revision} 重建 {directory} 下的 SQLite 数据库。")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    restore_parser = commands.add_parser("restore", help="从已校验的精简版恢复工作库")
    restore_parser.add_argument("--source", type=Path, default=COMPACT, help=f"精简版文件，默认 {COMPACT}")
    restore_parser.add_argument("--replace", action="store_true", help="允许替换已有的 data/kpl-data.sqlite3")
    for action, help_text in [
        ("collect", "采集腾讯赛事目录、赛程及小局详情到本地归档"),
        ("build", "从归档离线重建 SQLite 数据库"),
        ("update", "刷新赛事归档后重建数据集"),
        ("check", "离线核对 SQLite 数据库"),
    ]:
        sub = commands.add_parser(action, help=help_text)
        add_options(sub, action)
    run(parser.parse_args(argv))


if __name__ == "__main__":
    main()
