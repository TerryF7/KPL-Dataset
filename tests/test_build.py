"""用合成响应检查离线重建的来源边界、可重复性和失败恢复。"""

import fcntl
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from kpl_dataset import archive
from kpl_dataset.__main__ import main
from kpl_dataset.build import DATABASE, build, check, lock_data
from kpl_dataset.sources.matches import INDEX, game_url, schedule_url


def test_only_event_endpoints_are_allowed():
    for url in (INDEX, schedule_url("1"), game_url("1")):
        assert archive.allowed_host(url) == "prod.comp.smoba.qq.com"
    for url in ("https://apps.game.qq.com/wmp/v3.1/public/searchNews.php",
                "https://pvp.qq.com/web201605/js/herolist.json", INDEX.replace("https:", "http:")):
        with pytest.raises(ValueError):
            archive.allowed_host(url)


def test_rebuild_from_fixed_revision_without_existing_database(tmp_path, monkeypatch):
    data, path = tmp_path / "data", tmp_path / "raw.sqlite3"
    catalog = {"code": 200, "results": [{"league_id": "L", "league_name": "合成赛事"}]}
    schedule = {"code": 200, "results": [{"league_id": "L", "match_id": "M", "status": 2,
                "match_battle_video_list": [{"battle_id": "G", "battle_seq": 2}]}]}
    detail = {"code": 200, "data": {"battle_id": "G", "battle_seq": 3, "bp_list": [],
              "battle_player_list": [{"team_id": "", "player_name": "", "position_desc": "未知"}]}}
    responses = {INDEX: catalog, schedule_url("L"): schedule, game_url("G"): detail}
    monkeypatch.setattr(archive.Archive, "_pace", lambda *_: None)
    monkeypatch.setattr(archive, "download", lambda url: json.dumps(responses[url]).encode())
    main(["collect", "--archive", str(path)])
    detail["data"]["battle_player_list"][0]["position_desc"] = "打野"
    with closing(archive.Archive(path)) as source:
        source.fetch(game_url("G"), refresh=True)
    monkeypatch.setattr(archive, "download", lambda *_: pytest.fail("离线构建不能联网"))
    main(["build", "--archive", str(path), "--revision", "3", "--data-dir", str(data)])
    with closing(sqlite3.connect(data / DATABASE)) as db:
        assert db.execute("SELECT game_number, detail_game_number FROM games").fetchone() == (2, 3)
        assert db.execute("SELECT team_id, player_name, position_name FROM lineups").fetchone() == ("", "", "未知")
    before = (data / DATABASE).read_bytes()
    with pytest.raises(ValueError, match="缺少小局详情"):
        build(path, data, revision=2)
    assert before == (data / DATABASE).read_bytes()
    build(path, data)
    with closing(sqlite3.connect(data / DATABASE)) as db:
        assert db.execute("SELECT position_name FROM lineups").fetchone() == ("打野",)
    build(path, data, revision=3)
    assert before == (data / DATABASE).read_bytes()
    main(["check", "--data-dir", str(data)])
    assert {p.name for p in data.iterdir()} == {DATABASE}

    def interrupt(path, target):
        assert target == data / DATABASE
        raise OSError("模拟替换失败")

    monkeypatch.setattr(Path, "replace", interrupt)
    with pytest.raises(OSError, match="模拟替换失败"):
        build(path, data)
    assert (data / DATABASE).read_bytes() == before
    assert list(data.iterdir()) == [data / DATABASE]


def test_check_rejects_unrelated_database(tmp_path):
    with closing(sqlite3.connect(tmp_path / DATABASE)) as db:
        db.execute("CREATE TABLE unrelated (id INTEGER)")
    with pytest.raises(ValueError, match="数据库表结构"):
        check(tmp_path)


@pytest.mark.parametrize("command", ["build", "collect", "update"])
def test_archive_cannot_replace_database(tmp_path, command):
    db = tmp_path / DATABASE
    db.write_bytes(b"existing")
    alias = tmp_path / "alias"
    alias.symlink_to(db)
    for path in (db, alias):
        with pytest.raises(ValueError, match="冲突"):
            main([command, "--archive", str(path), "--data-dir", str(tmp_path)])
    assert db.read_bytes() == b"existing"


def test_directory_lock_releases_on_error(tmp_path):
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(RuntimeError, match="中断"):
            with lock_data(tmp_path):
                with pytest.raises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                raise RuntimeError("中断")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)
    assert not list(tmp_path.iterdir())
