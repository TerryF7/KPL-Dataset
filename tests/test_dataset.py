"""有本地数据时，离线核对腾讯接口来源与数据库记录。"""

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


def test_api_sources_and_record_counts():
    with closing(sqlite3.connect((DATA / DATABASE).as_uri() + "?mode=ro", uri=True)) as db:
        for table in ("leagues", "matches", "games"):
            assert not db.execute(f"""
                SELECT 1 FROM {table} WHERE source_sha256 IS NULL OR length(source_sha256) <> 64
                    OR source_sha256 GLOB '*[^0-9a-f]*'
            """).fetchone()
        for lid, url, schedule in db.execute("SELECT league_id, source_url, schedule_url FROM leagues"):
            assert (url, schedule) == (INDEX, schedule_url(lid))
        for lid, url in db.execute("SELECT league_id, source_url FROM matches"):
            assert url == schedule_url(lid)
        for gid, url in db.execute("SELECT game_id, source_url FROM games"):
            assert url == game_url(gid)
        for table in ("lineups", "bp_actions"):
            assert not db.execute(f"""
                SELECT game_id FROM {table} GROUP BY game_id
                HAVING min(source_order) <> 1 OR max(source_order) <> count(*)
            """).fetchone()
        assert not db.execute("""
            SELECT game_id FROM games g WHERE
              (bp_source_status = 'array') <> EXISTS (SELECT 1 FROM bp_actions a WHERE a.game_id=g.game_id)
              OR lineup_count <> (SELECT count(*) FROM lineups l WHERE l.game_id=g.game_id)
              OR ban_count + pick_count <> (SELECT count(*) FROM bp_actions a WHERE a.game_id=g.game_id)
        """).fetchone()
        assert not db.execute("SELECT 1 FROM bp_actions WHERE source_hero_id='0' AND hero_id IS NOT NULL").fetchone()

        assert db.execute("""
            SELECT sum(total_games), sum(games_with_bp), sum(empty_bp_arrays)
            FROM coverage
        """).fetchone() == db.execute("""
            SELECT count(*), sum(bp_source_status='array'), sum(bp_source_status='empty_array')
            FROM games
        """).fetchone()
