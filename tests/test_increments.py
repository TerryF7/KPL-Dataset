"""完全离线的合成增量。采集数组倒序存放，不能用 source_order 充当手次。"""

import json
import sqlite3
from contextlib import closing

import pytest

from kpl_dataset.__main__ import main
from kpl_dataset.build import COLLECTION_ID, DATABASE, check
from kpl_dataset.compact import SCHEMA, turn_slots
from kpl_dataset.increments import compare, merge, write_plan
from kpl_dataset.release import fingerprint, release
from kpl_dataset.sources import matches


class Responses:
    def __init__(self, lid, mid, bans):
        team1 = dict(team_id="11", team_name="甲队", score=1)
        team2 = dict(team_id="22", team_name="乙队", score=0)
        gid = "G" + mid
        picks = []
        actions = []
        roles = [(2, "中路"), (4, "游走"), (5, "打野"), (6, "对抗路"), (7, "发育路")]
        for n, (_, _, _, camp, kind) in enumerate(turn_slots(bans), 1):
            hero = dict(camp=camp, hero_id=str(n) if n > 1 else "0", hero_name=f"英雄{n}" if n > 1 else "")
            actions.append(dict(hero, is_ban_or_pick=int(kind == "pick")))
            if kind == "pick":
                pos, name = roles[sum(p["camp"] == camp for p in picks)]
                picks.append(dict(hero, team_id=str(11 * camp), player_name=f"选手{n}", position=pos, position_desc=name))
        info = dict(league_id=lid, league_name="合成联赛", status=2, year=2026)
        series = dict(league_id=lid, match_id=mid, status=2, bo=1, win_camp=1, camp1=team1, camp2=team2,
                      match_battle_video_list=[dict(battle_id=gid, battle_seq=1)])
        game = dict(battle_id=gid, status=2, win_camp=1, battle_seq=1, camp1=team1, camp2=team2,
                    battle_player_list=picks, bp_list=actions[::-1])
        self.payload = {matches.INDEX: {"results": [info]}, matches.schedule_url(lid): {"results": [series]},
                        matches.game_url(gid): {"data": game}}

    def read(self, url):
        return json.dumps({"code": 200, **self.payload[url]}).encode()

    def history(self, url):
        return [self.read(url)]


def collect(path, lid="L", mid="2", bans=10):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"PRAGMA application_id={COLLECTION_ID}")
        matches.build(db, Responses(lid, mid, bans))


def approve(path, bans=10):
    plan = json.loads(path.read_text())
    for item in plan["review"].values():
        item["approve"] = True
        for order in item["orders"].values():
            order.update(evidence="合成逐手记录", mode="turn_ranges", source_orders=list(range(bans + 10, 0, -1)))
    path.write_text(json.dumps(plan))
    return plan


@pytest.fixture
def pair(tmp_path):
    empty = tmp_path / "empty.sqlite3"
    with closing(sqlite3.connect(empty)) as db:
        db.executescript(SCHEMA)
    initial = tmp_path / "initial.sqlite3"
    collect(initial, mid="1", bans=8)
    plan = tmp_path / "initial.json"
    write_plan(empty, initial, plan)
    approve(plan, 8)
    merge(empty, initial, plan, tmp_path / "work")
    raw = tmp_path / "collected.sqlite3"
    collect(raw)
    return tmp_path / "work" / DATABASE, raw


def test_review_merge_and_clean_release(pair, tmp_path):
    base, raw = pair
    before = fingerprint(base), fingerprint(raw)
    plan, out, dist = tmp_path / "plan.json", tmp_path / "merged", tmp_path / "dist"
    args = ["--base", str(base), "--collected", str(raw)]
    main(["diff", *args, "--league", "L", "--output", str(plan)])
    with pytest.raises(FileExistsError):
        write_plan(base, raw, plan)
    with pytest.raises(ValueError, match="没有明确批准"):
        merge(base, raw, plan, out)
    assert not out.exists()
    requested = approve(plan)
    assert list(requested["changes"]) == ["api:2"]
    assert requested["not_observed"] == ["api:1"]
    main(["merge", *args, "--plan", str(plan), "--output", str(out)])
    with pytest.raises(FileExistsError):
        merge(base, raw, plan, out)
    assert (fingerprint(base), fingerprint(raw)) == before
    assert json.loads((out / "review.json").read_text())["result_sha256"] == fingerprint(out / DATABASE)
    with closing(sqlite3.connect(out / DATABASE)) as db, db:
        assert db.execute("SELECT count(*) FROM matches").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM bp_actions WHERE hero_id IS NULL").fetchone() == (2,)
        assert db.execute("""SELECT turn_number,order_min,order_max FROM bp_actions WHERE game_id='G2'
                             AND source_order IN (14,15)""").fetchall() == [(6, 6, 7), (6, 6, 7)]
        db.execute("CREATE TABLE local_notes (text)")
        db.execute("INSERT INTO local_notes VALUES ('private-note')")
        db.execute("ALTER TABLE games ADD COLUMN internal TEXT")
        db.execute("UPDATE games SET internal='private-field'")
    main(["release", "--source", str(out / DATABASE), "--output-dir", str(dist), "--version", "v0.3.1"])
    version = dist / "v0.3.1"
    assert {p.name for p in version.iterdir()} == {DATABASE, "SHA256SUMS"}
    assert (version / "SHA256SUMS").read_text() == f"{fingerprint(version / DATABASE)}  {DATABASE}\n"
    assert b"private-" not in (version / DATABASE).read_bytes()
    check(version)
    with pytest.raises(FileExistsError):
        release(out / DATABASE, dist, "v0.3.1")


@pytest.mark.parametrize("case", ["changed-input", "changed-plan", "missing-order", "no-evidence", "wrong-camp", "duplicate"])
def test_refuse_stale_or_unverified_increment(pair, tmp_path, case):
    base, raw = pair
    stamp = fingerprint(base)
    path, out = tmp_path / "p.json", tmp_path / "out"
    write_plan(base, raw, path)
    plan = approve(path)
    item = plan["review"]["api:2"]["orders"]
    order = item["api:G2"]
    if case == "changed-input":
        with closing(sqlite3.connect(raw)) as db, db:
            db.execute("UPDATE matches SET stage_name='改后'")
    elif case == "changed-plan":
        plan["changes"]["api:2"]["rows"][0]["after"]["team1_name"] = "未经复核的修改"
    elif case == "missing-order":
        item.clear()
    elif case == "no-evidence":
        order["evidence"] = " "
    elif case == "wrong-camp":
        order["source_orders"][:2] = [19, 20]
    else:
        order["source_orders"][1] = 20
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError):
        merge(base, raw, path, out)
    assert not out.exists() and fingerprint(base) == stamp


def test_existing_change_preserves_reviewed_actions(pair, tmp_path):
    base, _ = pair
    path, updated = tmp_path / "plan.json", tmp_path / "changed.sqlite3"
    collect(updated, mid="1", bans=8)
    assert not compare(base, updated)["changes"]
    with closing(sqlite3.connect(updated)) as db, db:
        db.execute("UPDATE matches SET stage_name='合成修正'")
    change = write_plan(base, updated, path)["changes"]["api:1"]
    assert change["rows"] == [{"table": "matches", "key": {"match_key": "api:1"},
                               "before": {"stage_name": None}, "after": {"stage_name": "合成修正"}}]
    approve(path)
    merge(base, updated, path, tmp_path / "out")
    with closing(sqlite3.connect(tmp_path / "out" / DATABASE)) as db:
        assert db.execute("SELECT stage_name FROM matches").fetchone() == ("合成修正",)
        assert db.execute("SELECT count(turn_number) FROM bp_actions").fetchone() == (18,)


def test_lineup_only_update_carries_its_source_and_leaves_the_base_untouched(pair, tmp_path):
    base, _ = pair
    raw = tmp_path / "updated.sqlite3"
    collect(raw, mid="1", bans=8)
    with closing(sqlite3.connect(raw)) as db, db:
        db.execute("UPDATE games SET source_sha256=?", ("a" * 64,))
        db.execute("UPDATE lineups SET player_name='合成选手' WHERE source_order=1")
    plan = compare(base, raw)
    rows = plan["changes"]["api:1"]["rows"]
    assert [r["table"] for r in rows] == ["lineups", "games"]
    assert rows[1]["after"]["source_sha256"] == "a" * 64
    assert not plan["review"]["api:1"]["approve"]


def test_conflicting_game_already_belongs_to_a_different_series(pair):
    base, raw = pair
    with closing(sqlite3.connect(raw)) as db, db:
        for table in ("games", "schedule_slots", "lineups", "bp_actions"):
            db.execute(f"UPDATE {table} SET game_id='G1'")
    plan = compare(base, raw)
    assert "api:G1 已归属其他系列赛" in plan["changes"]["api:2"]["conflicts"]
    assert not plan["review"]


def test_missing_latest_slot_does_not_remove_a_reviewed_game(pair, tmp_path):
    base, _ = pair
    raw = tmp_path / "missing.sqlite3"
    collect(raw, mid="1", bans=8)
    with closing(sqlite3.connect(raw)) as db, db:
        db.execute("UPDATE schedule_slots SET in_latest_schedule=0")
    plan = compare(base, raw)
    assert plan["changes"]["api:1"]["conflicts"] and not plan["review"]
    check(base.parent)


@pytest.mark.parametrize("sql", [
    "UPDATE matches SET team2_score=1", "UPDATE games SET game_number=2", "UPDATE games SET red_team_name='错队'",
    "DELETE FROM schedule_slots", "UPDATE lineups SET position=5", "UPDATE lineups SET player_name=''",
    "UPDATE bp_actions SET order_min=1", "UPDATE bp_actions SET hero_name='不一致' WHERE action='pick'",
    "UPDATE bp_actions SET hero_id='0' WHERE hero_id IS NULL", "UPDATE games SET source_sha256='短'",
    "INSERT INTO match_data_issues VALUES ('备注','L',NULL,NULL,'https://example.com','私有文字')",
])
def test_reject_incomplete_or_private_release(pair, tmp_path, sql):
    base, _ = pair
    with closing(sqlite3.connect(base)) as db, db:
        db.execute(sql)
    with pytest.raises(ValueError):
        release(base, tmp_path, "v1.0.0")
    assert not (tmp_path / "v1.0.0").exists()


def test_conflict_cannot_be_approved_and_paths_do_not_escape(pair, tmp_path):
    base, raw = pair
    with closing(sqlite3.connect(raw)) as db, db:
        db.execute("INSERT INTO match_data_issues VALUES ('duplicate_game_id','L','2','G2','url',NULL)")
    plan = compare(base, raw)
    assert plan["changes"]["api:2"]["conflicts"] == ["duplicate_game_id"] and not plan["review"]
    with pytest.raises(ValueError, match="采集库"):
        compare(base, base)
    with pytest.raises(ValueError, match="版本格式"):
        release(base, tmp_path, "../escape")
    with pytest.raises(ValueError, match="固定发布版本"):
        release(base, tmp_path, "v0.3.0")
    with pytest.raises(ValueError, match="精简版"):
        release(raw, tmp_path, "v1.0.0")
