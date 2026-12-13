"""合成接口响应，覆盖赛程换边、缺失与重号，不依赖网络。"""

import json
import sqlite3

from kpl_dataset.sources.matches import INDEX, build, collect, game_url, schedule_url


class ArchiveFixture:
    def __init__(self, responses):
        self.responses = responses
        self.cache = {}
        self.requests = []
        self.errors = []
        self.versions = {}

    def read(self, url):
        if url not in self.cache:
            raise FileNotFoundError(url)
        return self.cache[url]

    def fetch(self, url, *, refresh=False, validate=None):
        if url not in self.cache or refresh:
            self.requests.append(url)
            if url not in self.responses:
                raise FileNotFoundError(url)
            raw = json.dumps(self.responses[url]).encode()
            validate(raw)
            self.cache[url] = raw
            self.versions.setdefault(url, []).append(raw)
        return self.cache[url]

    def history(self, url):
        return self.versions.get(url, [])

    def failed(self, url, reason):
        self.errors.append((url, reason))


def listing(items):
    return {"code": 200, "results": items}


def detail(gid, bp, **kwargs):
    return {"code": 200, "data": {"battle_id": gid, "bp_list": bp, "status": 2, **kwargs}}


def slot(gid, seq):
    return {"battle_id": gid, "battle_seq": seq}


def items(camp):
    return [{"camp": camp, "is_ban_or_pick": act, "hero_id": 100 * camp + n}
            for n, act in enumerate([0] * 4 + [1] * 5)]


def match(slots):
    return {"match_id": "M", "league_id": "L", "status": 2, "match_stage_desc": "季后赛",
            "camp1": {"team_id": 11, "score": 3}, "camp2": {"team_id": 22, "score": 0},
            "match_battle_video_list": slots}


def test_offline_dataset_preserves_source_order_sides_missing_and_duplicates():
    combined = items(1) + items(2)
    responses = {
        INDEX: listing([{"league_id": "L", "season": 42}, {"league_id": "V"}]),
        schedule_url("L"): listing([match([slot("a", 1), slot("b", 1), slot("c", 7),
                                          slot("d", 4), slot("d", 4), slot(None, 6)]),
                                    {"match_id": "future", "league_id": "L", "status": 0}]),
        game_url("a"): detail("a", combined, camp1={"team_id": 22}, camp2={"team_id": 11}),
        game_url("b"): detail("b", [], battle_player_list=[{"hero_id":123, "camp":2}]),
        game_url("c"): detail("c", [{"camp":2,"is_ban_or_pick":5,"hero_id":22},
                                    {"camp":1,"is_ban_or_pick":1,"hero_id":21}], game_version="9.1"),
    }
    archive = ArchiveFixture(responses)
    collect(archive, refresh=False)
    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA foreign_keys=ON")
    build(db, archive)
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute("SELECT blue_team_id,red_team_id,bp_status,game_version FROM games WHERE game_id='a'").fetchone() == (
        "22","11","count_complete",None)
    assert db.execute("SELECT source_order,action FROM bp_actions WHERE game_id='c' ORDER BY source_order").fetchall() == [
        (1,None),(2,"pick")]
    assert db.execute("SELECT game_version,game_version_source_url FROM games WHERE game_id='c'").fetchone() == (
        "9.1", game_url("c"))
    assert db.execute("SELECT bp_status,lineup_count FROM games WHERE game_id='b'").fetchone() == ("missing",1)
    assert db.execute("SELECT bp_status,pick_count FROM games WHERE game_id='d'").fetchone() == ("unavailable",None)
    assert db.execute("SELECT COUNT(*) FROM schedule_slots").fetchone() == (6,)
    assert db.execute("SELECT DISTINCT issue FROM match_data_issues ORDER BY issue").fetchall() == [
        ("detail_unavailable",), ("duplicate_game_id",), ("duplicate_game_number",), ("schedule_unavailable",),
        ("score_slot_count_mismatch",), ("slot_without_game_id",)]
    assert db.execute("SELECT match_count,total_games FROM coverage WHERE league_id='L'").fetchone() == (2,4)
    assert db.execute("SELECT schedule_status FROM leagues WHERE league_id='V'").fetchone() == ("unavailable",)


def test_incremental_collection_rechecks_only_changing_and_missing_games():
    urls = [game_url(str(i)) for i in range(5)]
    responses = {
        INDEX: listing([{"league_id":"L"}]),
        schedule_url("L"): listing([match([slot(str(i),i+1) for i in range(4)])]),
        urls[0]: detail("0", [{"camp":1}]), urls[1]: detail("1", []),
        urls[2]: detail("2", [{"camp":1}], status=1),
        urls[3]: {"code":200, "data":{"battle_id":"3", "status":2}},
    }
    archive = ArchiveFixture(responses)
    collect(archive, refresh=False)
    archive.requests.clear()
    responses[schedule_url("L")]["results"][0]["match_battle_video_list"].append(slot("4",5))
    responses[urls[4]] = detail("4", [])
    collect(archive, refresh=True)
    assert set(archive.requests) == {INDEX,schedule_url("L"),*urls[1:]}
    archive.requests.clear()
    collect(archive, refresh=False)
    assert archive.requests == []


def test_removed_league_match_and_game_survive_revision_change():
    archive = ArchiveFixture({
        INDEX: listing([{"league_id":"L", "league_name":"old"}, {"league_id":"V"}]),
        schedule_url("L"): listing([match([slot("a",1),slot("b",2)]),
                                    {"match_id":"M2","league_id":"L","match_battle_video_list":[slot("c",1)]}]),
        schedule_url("V"): listing([]),
        **{game_url(g):detail(g,[{"camp":1}]) for g in "abcd"},
    })
    collect(archive, refresh=False)
    archive.responses[INDEX] = listing([{"league_id":"L","league_name":"new"}])
    archive.responses[schedule_url("L")] = listing([match([slot("d",1),slot("b",2)])])
    collect(archive, refresh=True)
    db = sqlite3.connect(":memory:")
    build(db, archive)
    assert db.execute("SELECT league_name,in_latest_index FROM leagues ORDER BY league_id").fetchall() == [
        ("new",1),(None,0)]
    assert db.execute("SELECT game_id,in_latest_schedule FROM games ORDER BY game_id").fetchall() == [
        ("a",0),("b",1),("c",0),("d",1)]
    assert db.execute("SELECT total_games,latest_schedule_games FROM coverage WHERE league_id='L'").fetchone() == (4,2)


def test_source_null_fields_and_empty_hero_slot_do_not_become_known_values():
    responses = {
        INDEX: listing([{"league_id": "L"}]),
        schedule_url("L"): listing([match([slot(str(n), n) for n in range(1, 5)])]),
        game_url("1"): {"code": 200, "data": {"battle_id": "1", "status": 2, "win_camp": 0}},
        game_url("2"): detail("2", None, win_camp=1, status=1),
        game_url("3"): detail("3", [], win_camp=2),
        game_url("4"): detail("4", [{"camp": 1, "is_ban_or_pick": 0, "hero_id": 0, "hero_name": ""}]),
    }
    archive = ArchiveFixture(responses)
    collect(archive, refresh=False)
    db = sqlite3.connect(":memory:")
    build(db, archive)
    assert db.execute("SELECT bp_source_status, win_camp, source_win_camp FROM games ORDER BY game_id").fetchall() == [
        ("absent", None, 0), ("null", None, 1), ("empty_array", 2, 2), ("array", None, None)]
    assert db.execute("SELECT action,hero_id,source_hero_id FROM bp_actions").fetchall() == [("ban", None, "0")]
