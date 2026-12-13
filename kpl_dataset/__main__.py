"""腾讯赛事接口数据集命令行。"""

import argparse
from contextlib import closing
from pathlib import Path

from .archive import Archive
from .build import build, check, validate_archive_path
from .sources.matches import collect


def add_options(sub, action):
    sub.set_defaults(command=action)
    sub.add_argument("--data-dir", type=Path, default=Path("data"), help="数据目录，默认 ./data")
    if action != "check":
        sub.add_argument("--archive", type=Path, help="本地响应归档，默认在数据目录下 raw/kpl/responses.sqlite3")
    if action == "collect":
        sub.add_argument("--refresh", action="store_true", help="刷新赛事目录、赛程和未完结或缺少 BP 的小局")
    if action == "build":
        sub.add_argument("--revision", type=int, help="只读到归档中指定的观测序号")


def run(args):
    if args.command == "check":
        check(args.data_dir)
        print("SQLite 数据库校验通过。")
        return
    path = args.archive or args.data_dir / "raw/kpl/responses.sqlite3"
    if args.command in ("collect", "update"):
        validate_archive_path(path, args.data_dir)
        with closing(Archive(path)) as archive:
            failed = collect(archive, refresh=args.command == "update" or args.refresh)
        if failed:
            raise SystemExit(f"腾讯接口采集未完成，{failed} 个请求失败。已保留成功响应，未替换数据文件。")
    if args.command != "collect":
        revision = build(path, args.data_dir, getattr(args, "revision", None))
        print(f"已从归档序号 {revision} 重建 {args.data_dir} 下的 SQLite 数据库。")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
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
