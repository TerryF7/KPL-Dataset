"""用合成的腾讯接口响应验收一键采集和失败重试。"""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from kpl_dataset import archive, release
from kpl_dataset.__main__ import main
from kpl_dataset.build import DATABASE, check
from kpl_dataset.sources.matches import INDEX, game_url, schedule_url
from scripts import fetch_data


@pytest.fixture
def responses(monkeypatch):
    catalog = {"code": 200, "results": [{"league_id": "L", "league_name": "合成赛事"}]}
    schedule = {"code": 200, "results": [{
        "league_id": "L", "match_id": "M", "status": 2,
        "match_battle_video_list": [{"battle_id": "G", "battle_seq": 1}],
    }]}
    detail = {"code": 200, "data": {"battle_id": "G", "status": 2, "bp_list": []}}
    payloads = {INDEX: catalog, schedule_url("L"): schedule, game_url("G"): detail}
    calls = []

    def download(url):
        calls.append(url)
        if url == "https://prod.comp.smoba.qq.com/robots.txt":
            return b"User-agent: *\nAllow: /"
        return json.dumps(payloads[url]).encode()

    monkeypatch.setattr(archive, "download", download)
    monkeypatch.setattr(archive.time, "sleep", lambda _: None)
    return payloads, calls


def test_script_fetches_only_tencent_matches(tmp_path, responses):
    _, calls = responses
    data = tmp_path / "data"
    fetch_data.main(["--data-dir", str(data)])
    assert calls == ["https://prod.comp.smoba.qq.com/robots.txt", INDEX, schedule_url("L"), game_url("G")]
    assert {p.name for p in data.iterdir()} == {"raw", DATABASE}
    assert (data / "raw/kpl/responses.sqlite3").is_file()
    check(data)
    with closing(sqlite3.connect(data / DATABASE)) as db:
        assert db.execute("""
            SELECT l.source_url, m.source_url, g.source_url, g.game_id
            FROM games g JOIN matches m USING (match_id) JOIN leagues l USING (league_id)
        """).fetchone() == (INDEX, schedule_url("L"), game_url("G"), "G")


def test_restore_and_refresh_are_independent(tmp_path, responses, monkeypatch):
    monkeypatch.chdir(tmp_path)
    payloads, calls = responses
    # 用合成赛事代替发布件，去掉采集库标记。
    source = release.COMPACT
    fetch_data.main(["--data-dir", str(source.parent)])
    with closing(sqlite3.connect(source)) as db:
        db.execute("PRAGMA application_id=0")
    original = source.read_bytes()
    monkeypatch.setattr(release, "SHA256", hashlib.sha256(original).hexdigest())
    target = Path("data") / DATABASE
    main(["restore"])
    main(["check"])
    assert not target.samefile(source)
    with pytest.raises(FileExistsError):
        main(["restore"])
    with closing(sqlite3.connect(target)) as db, db:
        db.execute("UPDATE leagues SET league_name='本地校订'")
    reviewed = target.read_bytes()
    assert reviewed != original

    calls.clear()
    for cmd in ("update", "build"):
        with pytest.raises(ValueError, match="非采集库"):
            main([cmd, "--data-dir", "data"])
    with pytest.raises(ValueError, match="冲突"):
        main(["collect", "--archive", str(target)])
    with pytest.raises(ValueError, match="不是腾讯接口响应归档"):
        main(["collect", "--archive", str(source)])
    assert not calls
    payloads[INDEX]["results"][0]["league_name"] = "新赛程"
    fetch_data.main([])
    main(["build"])
    assert Path("data/raw/kpl/responses.sqlite3").is_file()
    check(Path("data/collected"))
    assert source.read_bytes() == original
    assert target.read_bytes() == reviewed
    main(["restore", "--replace"])
    assert target.read_bytes() == original


def test_bad_release_never_replaces_working_copy(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = Path("data") / DATABASE
    target.parent.mkdir()
    target.write_bytes(b"original")
    invalid = Path("wrong.sqlite3")
    invalid.write_bytes(b"not the release")
    with pytest.raises(ValueError, match="SHA-256"):
        main(["restore", "--source", str(invalid), "--replace"])
    assert target.read_bytes() == b"original"
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize("bad_url", [schedule_url("L"), game_url("G")])
def test_failed_refresh_keeps_previous_database(tmp_path, responses, bad_url):
    payloads, _ = responses
    data, raw = tmp_path / "data", tmp_path / "raw.sqlite3"
    args = ["--archive", str(raw), "--data-dir", str(data)]
    fetch_data.main(args)
    original = {p: p.read_bytes() for p in data.iterdir()}
    payloads[INDEX]["results"][0]["league_name"] = "修订赛事"
    valid = payloads[bad_url]
    payloads[bad_url] = {"code": 500}
    with pytest.raises(SystemExit, match="1 个请求失败"):
        fetch_data.main(args)
    assert {p: p.read_bytes() for p in data.iterdir()} == original
    with closing(sqlite3.connect(raw)) as db:
        assert db.execute("SELECT url FROM observations WHERE error IS NOT NULL").fetchall() == [(bad_url,)]
    payloads[bad_url] = valid
    fetch_data.main(args)
    with closing(sqlite3.connect(data / DATABASE)) as db:
        assert db.execute("SELECT league_name FROM leagues").fetchone() == ("修订赛事",)
    check(data)
