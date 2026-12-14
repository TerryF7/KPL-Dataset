"""有本地数据时，离线核对腾讯接口、战报来源与数据库记录。"""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from kpl_dataset.build import DATABASE, check
from kpl_dataset.sources.matches import INDEX, game_url, schedule_url

ROOT = Path(__file__).resolve().parents[1]
DATA = (ROOT / os.environ.get("KPL_TEST_DATA_DIR", "data")).resolve()
pytestmark = pytest.mark.skipif(
    "KPL_TEST_DATA_DIR" not in os.environ and not (DATA / DATABASE).exists(),
    reason="本地尚未采集腾讯赛事数据",
)


def test_local_database():
    check(DATA)


def report_url(key):
    prefix, news_id, *_ = key.split(":")
    assert prefix == "report" and news_id.isdigit()
    return f"https://apps.game.qq.com/wmp/v3.1/public/searchNews.php?p0=18&source=web_pc&id={news_id}"


def check_release_keys(db):
    assert not db.execute("""
        SELECT 1 FROM games g LEFT JOIN matches m USING(match_key)
        LEFT JOIN schedule_slots s USING(game_key)
        WHERE m.match_key IS NULL OR g.match_id IS NOT m.match_id
           OR s.match_key IS NOT g.match_key OR s.game_id IS NOT g.game_id
           OR (g.game_id IS NULL) <> (g.bp_source_status='report')
    """).fetchone()
    for table in ("lineups", "bp_actions"):
        assert not db.execute(f"""
            SELECT 1 FROM {table} a LEFT JOIN games g USING(game_key)
            WHERE g.game_key IS NULL OR g.game_id IS NOT a.game_id
        """).fetchone()
    assert not db.execute("""
        SELECT 1 FROM lineups JOIN games USING(game_key) JOIN matches USING(match_key)
        WHERE league_id='20190002' AND (position IS NOT NULL OR position_name IS NOT NULL)
    """).fetchone()
    assert not db.execute("""
        SELECT 1 FROM games JOIN bp_actions USING(game_key)
        WHERE (order_status='turn_ranges' AND (turn_number IS NULL OR order_min IS NULL
               OR order_max IS NULL OR order_min > order_max))
           OR (order_status='blind_pick' AND (turn_number IS NOT NULL OR order_min IS NOT NULL
               OR order_max IS NOT NULL OR action!='pick'))
    """).fetchone()
    assert db.execute("SELECT sum(match_count) FROM coverage").fetchone() == db.execute(
        "SELECT count(*) FROM matches"
    ).fetchone()


def test_api_sources_and_record_counts():
    with closing(sqlite3.connect((DATA / DATABASE).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for table in ("leagues", "matches", "games"):
            assert not db.execute(f"""
                SELECT 1 FROM {table} WHERE source_sha256 IS NULL OR length(source_sha256) <> 64
                    OR source_sha256 GLOB '*[^0-9a-f]*'
            """).fetchone()
        for lid, url, schedule in db.execute("SELECT league_id, source_url, schedule_url FROM leagues"):
            assert (url, schedule) == (INDEX, schedule_url(lid))

        # 采集库和旧版本直接使用真实 ID。新版发布库还收录只有腾讯战报的对局。
        keyed = "game_key" in {r[1] for r in db.execute("PRAGMA table_info(games)")}
        if keyed:
            check_release_keys(db)
        mk, gk = ("match_key", "game_key") if keyed else ("match_id", "game_id")
        for lid, mid, key, url in db.execute(f"SELECT league_id, match_id, {mk}, source_url FROM matches"):
            if mid is None:
                assert keyed and url == report_url(key) and key.count(":") == 1
            else:
                assert url == schedule_url(lid)
                assert not keyed or key == f"api:{mid}"
        for gid, n, key, url in db.execute(f"SELECT game_id, game_number, {gk}, source_url FROM games"):
            if gid is None:
                assert keyed and url == report_url(key) and key.split(":")[2:] == [str(n)]
            else:
                assert url == game_url(gid)
                assert not keyed or key == f"api:{gid}"
        for table in ("lineups", "bp_actions"):
            assert not db.execute(f"""
                SELECT {gk} FROM {table} GROUP BY {gk}
                HAVING min(source_order) <> 1 OR max(source_order) <> count(*)
            """).fetchone()
        has_bp = "bp_source_status IN ('array','report')" if keyed else "bp_source_status='array'"
        assert not db.execute(f"""
            SELECT {gk} FROM games g WHERE
              ({has_bp}) <> EXISTS (SELECT 1 FROM bp_actions a WHERE a.{gk}=g.{gk})
              OR lineup_count <> (SELECT count(*) FROM lineups l WHERE l.{gk}=g.{gk})
              OR ban_count + pick_count <> (SELECT count(*) FROM bp_actions a WHERE a.{gk}=g.{gk})
        """).fetchone()
        assert not db.execute("SELECT 1 FROM bp_actions WHERE source_hero_id='0' AND hero_id IS NOT NULL").fetchone()
        assert db.execute("""
            SELECT sum(total_games), sum(games_with_bp), sum(empty_bp_arrays)
            FROM coverage
        """).fetchone() == db.execute(f"""
            SELECT count(*), sum({has_bp}), sum(bp_source_status='empty_array')
            FROM games
        """).fetchone()
