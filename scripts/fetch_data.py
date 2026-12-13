"""从腾讯赛事接口采集或更新数据，生成 SQLite 数据库。"""

import argparse
import sys
from pathlib import Path

if __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kpl_dataset.__main__ import add_options, run


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_options(parser, "update")
    run(parser.parse_args(argv))


if __name__ == "__main__":
    main()
