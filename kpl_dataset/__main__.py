"""腾讯赛事接口数据集命令行。"""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from .archive import Archive
from .build import DATABASE, build, check, validate_archive_path, validate_collection_target
from .increments import merge, write_plan
from .release import COMPACT, FULL, release, restore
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
    if args.command == "diff":
        plan = write_plan(args.base, args.collected, args.output, args.league)
        print(f"共 {len(plan['changes'])} 组差异，其中 {len(plan['review'])} 组可复核。"
              f"采集未覆盖 {len(plan['not_observed'])} 场，原记录保留。清单已写入 {args.output}。")
        return
    if args.command == "merge":
        selected = merge(args.base, args.collected, args.plan, args.output)
        print(f"已将 {len(selected)} 组已核验变更合入 {args.output / DATABASE}，原库未修改。")
        return
    if args.command == "release":
        target = release(args.source, args.output_dir, args.version, full=args.full)
        editions = "精简版、完整版" if args.full else "精简版"
        print(f"已生成本地{editions}和 SHA256SUMS：{target}。未发布到远端。")
        return
    if args.command == "restore":
        source = args.source or (FULL if args.full else COMPACT)
        restore(source, args.data_dir, replace=args.replace, full=args.full)
        print(f"已从 {source} 核验并恢复工作库到 {args.data_dir / DATABASE}。")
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
    for command, help_text in [("diff", "生成采集库和工作库的逐行复核清单"),
                               ("merge", "将已批准的完整增量合入新副本")]:
        sub = commands.add_parser(command, help=help_text)
        sub.add_argument("--base", type=Path, default=WORK / DATABASE, help="精简版或完整版工作库")
        sub.add_argument("--collected", type=Path, default=COLLECTED / DATABASE, help="接口采集库")
        if command == "diff":
            sub.add_argument("--league", help="只比对指定赛事 ID")
            sub.add_argument("--output", type=Path, required=True, help="新的 JSON 复核清单文件")
        else:
            sub.add_argument("--plan", type=Path, required=True, help="填写了 review 的 JSON 清单")
            sub.add_argument("--output", type=Path, required=True, help="存放合并副本和审计清单的新目录")
    export = commands.add_parser("release", help="生成本地发布库和 SHA256SUMS，不上传")
    export.add_argument("--full", action="store_true", help="从完整版工作库同时导出精简版和完整版")
    export.add_argument("--source", type=Path, default=WORK / DATABASE, help="已核验工作库")
    export.add_argument("--output-dir", type=Path, default=Path("dist"), help="版本目录的父目录")
    export.add_argument("--version", required=True, help="版本号，如 v0.3.1")
    restore_parser = commands.add_parser("restore", help="从已校验的发布件恢复工作库")
    restore_parser.add_argument("--full", action="store_true", help="按完整版校验并恢复")
    restore_parser.add_argument("--source", type=Path, help=f"发布件，默认 {COMPACT}，完整版默认 {FULL}")
    restore_parser.add_argument("--data-dir", type=Path, default=WORK, help="工作库目录，默认 data")
    restore_parser.add_argument("--replace", action="store_true", help="允许替换目标目录内已有的工作库")
    for action, help_text in [
        ("collect", "采集腾讯赛事目录、赛程及小局详情到本地归档"),
        ("build", "从归档离线重建 SQLite 数据库"),
        ("update", "刷新赛事归档后重建数据集"),
        ("check", "离线核对 SQLite 数据库"),
    ]:
        sub = commands.add_parser(action, help=help_text)
        add_options(sub, action)
    try:
        run(parser.parse_args(argv))
    except (OSError, ValueError, sqlite3.Error) as error:
        if argv is not None:
            raise
        parser.error(str(error))


if __name__ == "__main__":
    main()
