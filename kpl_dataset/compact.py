"""两版公开结构和共有的业务约束。原始采集库不具备已核验的 BP 手序。"""

import re
import sqlite3
from contextlib import closing
from itertools import groupby
from pathlib import Path

from .sources.matches import INDEX, game_url, schedule_url

SCHEMA = Path(__file__).with_name("compact.sql").read_text(encoding="utf-8")
FULL_SCHEMA = SCHEMA + "\n" + Path(__file__).with_name("full.sql").read_text(encoding="utf-8")
TABLES = ("leagues", "matches", "games", "schedule_slots", "lineups", "bp_actions", "match_data_issues")


def _columns(schema):
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(schema)
        return {name: tuple(r[1] for r in db.execute(f"PRAGMA table_info({name})")) for name in TABLES}


COLUMNS = _columns(SCHEMA)
FULL_COLUMNS = _columns(FULL_SCHEMA)


def require_schema(db, *, full=False, exact=False):
    edition = "完整版" if full else "精简版"
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if not set(TABLES) <= tables or (exact and tables != set(TABLES)):
        raise ValueError(f"需要{edition}工作库的公开表")
    for name, columns in (FULL_COLUMNS if full else COLUMNS).items():
        actual = tuple(r[1] for r in db.execute(f"PRAGMA table_xinfo({name})"))
        if not set(columns) <= set(actual) or (exact and actual != columns):
            raise ValueError(f"{name} 字段不符合{edition}结构")


def work_is_full(db):
    full = any(r[1] == "player_alias" for r in db.execute("PRAGMA table_xinfo(lineups)"))
    require_schema(db, full=full, exact=True)
    return full


def turn_slots(bans):
    """按已核验的 18/20 手规则展开轮次。返回值中的双选不区分先后。"""
    if bans not in (8, 10):
        raise ValueError("常规 BP 只能有 8 或 10 个禁用位")
    phases = [("ban", "1212"), ("pick", "122112"), ("ban", "21" * ((bans - 4) // 2)), ("pick", "2112")]
    turn, start = 0, 1
    for action, camps in phases:
        for camp, group in groupby(camps):
            size = len(list(group))
            turn += 1
            yield from [(turn, start, start + size - 1, int(camp), action)] * size
            start += size


def _source(key, identifier, url, api_url, number=None):
    if identifier is not None:
        valid = (identifier and key == "api:" + identifier and url == api_url)
    else:
        suffix = "" if number is None else f":{number}"
        match = re.fullmatch(r"report:([0-9]+)" + suffix, key)
        valid = match and url == f"https://apps.game.qq.com/wmp/v3.1/public/searchNews.php?p0=18&source=web_pc&id={match[1]}"
    if not valid:
        raise ValueError(f"{key} 来源与原始编号不一致")


def validate(db):
    """保留战报键、原始赛程局号、空 Ban 和已知缺失，仅用正式局号重算比分。"""
    require_schema(db)

    def reject(reason, query):
        row = db.execute(query + " LIMIT 1").fetchone()
        if row:
            raise ValueError(f"{reason}：{row[0]}")

    for table in ("leagues", "matches", "games", "schedule_slots"):
        reject(f"{table} 来源摘要不合法", f"""SELECT source_url FROM {table}
            WHERE length(source_sha256) IS NOT 64 OR source_sha256 GLOB '*[^0-9a-f]*'""")
    for lid, index, schedule in db.execute("SELECT league_id,source_url,schedule_url FROM leagues"):
        if not lid or (index, schedule) != (INDEX, schedule_url(lid)):
            raise ValueError(f"{lid} 赛事来源不一致")
    for key, mid, lid, url in db.execute("SELECT match_key,match_id,league_id,source_url FROM matches"):
        _source(key, mid, url, schedule_url(lid))
    for key, gid, num, url in db.execute("SELECT game_key,game_id,game_number,source_url FROM games"):
        _source(key, gid, url, game_url(gid), num)
    reject("赛事没有系列赛", """SELECT league_id FROM leagues l
        WHERE NOT EXISTS (SELECT 1 FROM matches m WHERE m.league_id=l.league_id)""")
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='view' AND name='coverage'").fetchone():
        raise ValueError("缺少 coverage 统计视图")
    reject("赛事覆盖汇总不符", """
        SELECT l.league_id FROM leagues l JOIN matches m USING(league_id) JOIN games g USING(match_key)
        LEFT JOIN coverage c USING(league_id) GROUP BY l.league_id
        HAVING c.match_count IS NOT count(DISTINCT m.match_key) OR c.total_games IS NOT count(g.game_key)""")
    reject("小局、战队或赛程归属不一致", """
        SELECT g.game_key FROM games g JOIN matches m USING(match_key)
        LEFT JOIN schedule_slots s USING(game_key)
        WHERE g.status IS NOT 2 OR g.win_camp IS NULL OR g.win_camp NOT IN (1,2)
           OR g.game_number>m.bo OR (g.game_number=m.team1_score+m.team2_score AND
              ((CASE g.win_camp WHEN 1 THEN g.blue_team_id ELSE g.red_team_id END) IS m.team1_id)<>(m.winner_slot=1))
           OR g.match_id IS NOT m.match_id OR g.game_id IS NOT s.game_id OR g.match_key IS NOT s.match_key
           OR g.bp_source_status IS NOT CASE WHEN g.game_id IS NULL THEN 'report' ELSE 'array' END
           OR s.source_url IS NOT CASE WHEN g.game_id IS NULL THEN g.source_url ELSE m.source_url END
           OR m.team1_id IS m.team2_id OR coalesce(m.team1_name,'')='' OR coalesce(m.team2_name,'')=''
           OR NOT ((g.blue_team_id IS m.team1_id AND g.red_team_id IS m.team2_id
                    AND g.blue_team_name IS m.team1_name AND g.red_team_name IS m.team2_name)
               OR (g.blue_team_id IS m.team2_id AND g.red_team_id IS m.team1_id
                    AND g.blue_team_name IS m.team2_name AND g.red_team_name IS m.team1_name))""")
    reject("系列赛局次或比分不符", """
        SELECT m.match_key FROM matches m LEFT JOIN games g USING(match_key) GROUP BY m.match_key
        HAVING m.status IS NOT 2 OR m.bo IS NULL OR m.bo NOT IN (1,3,5,7,9)
           OR min(g.game_number) IS NOT 1 OR max(g.game_number) IS NOT count(g.game_key)
           OR count(g.game_key) IS NOT m.team1_score+m.team2_score
           OR max(m.team1_score,m.team2_score) IS NOT m.bo/2+1
           OR m.team1_score IS NOT sum((CASE g.win_camp WHEN 1 THEN g.blue_team_id ELSE g.red_team_id END) IS m.team1_id)
           OR m.winner_slot IS NOT CASE WHEN m.team1_score>m.team2_score THEN 1 ELSE 2 END""")
    reject("出场阵容或分路不完整", """
        SELECT g.game_key FROM games g JOIN matches m USING(match_key)
        LEFT JOIN lineups p USING(game_key) GROUP BY g.game_key
        HAVING g.lineup_count IS NOT 10 OR count(p.source_order)<>10 OR min(p.source_order)<>1 OR max(p.source_order)<>10
            OR sum(p.camp IS 1)<>5 OR sum(p.camp IS 2)<>5
            OR count(DISTINCT p.camp || ':' || nullif(trim(p.player_name),''))<>10
            OR count(DISTINCT p.camp || ':' || nullif(p.hero_id,''))<>10
            OR sum(p.team_id IS NOT CASE p.camp WHEN 1 THEN g.blue_team_id ELSE g.red_team_id END
                   OR p.game_id IS NOT g.game_id OR p.hero_id='0' OR p.source_hero_id='0')>0
            OR CASE WHEN m.league_id='20190002' THEN count(p.position)+count(p.position_name)<>0
               ELSE count(DISTINCT p.camp || ':' || p.position)<>10 OR
                   sum(p.position NOT IN (2,4,5,6,7) OR p.position_name IS NOT CASE p.position
                        WHEN 2 THEN '中路' WHEN 4 THEN '游走' WHEN 5 THEN '打野' WHEN 6 THEN '对抗路'
                        WHEN 7 THEN '发育路' END)>0 END""")
    reject("选用与出场不一致", """
        SELECT p.game_key FROM lineups p LEFT JOIN bp_actions a ON a.game_key=p.game_key AND a.camp=p.camp
          AND a.hero_id=p.hero_id AND a.hero_name=p.hero_name AND a.action='pick'
        WHERE a.game_key IS NULL OR coalesce(p.hero_name,'')=''""")
    reject("BP 数量、来源或状态不一致", """
        SELECT g.game_key FROM games g JOIN matches m USING(match_key)
        LEFT JOIN bp_actions a USING(game_key) GROUP BY g.game_key
        HAVING g.pick_count IS NOT 10 OR g.ban_count IS NULL OR g.ban_count NOT IN (0,8,10)
            OR min(a.source_order) IS NOT 1 OR max(a.source_order) IS NOT count(a.source_order)
            OR count(a.source_order) IS NOT g.ban_count+10 OR sum(a.action='pick') IS NOT 10
            OR sum(a.game_id IS NOT g.game_id OR a.hero_id IN ('','0')
                   OR (a.source_hero_id='0' AND a.hero_id IS NOT NULL)
                   OR (a.hero_id IS NULL)<>(coalesce(a.hero_name,'')=''))>0
            OR CASE WHEN g.ban_count=0 THEN
                   g.bp_status<>'partial' OR g.order_status<>'blind_pick' OR m.bo NOT IN (7,9)
                   OR g.game_number<>m.bo OR count(a.turn_number)+count(a.order_min)+count(a.order_max)<>0
               ELSE g.bp_status<>'count_complete' OR g.order_status<>'turn_ranges' OR (m.bo IN (7,9) AND g.game_number=m.bo)
                   OR count(DISTINCT a.hero_id)<>count(a.hero_id) END""")
    patterns = {n: list(turn_slots(n)) for n in (8, 10)}
    rows = db.execute("""SELECT g.game_key, g.ban_count, turn_number, order_min, order_max, camp, action
                         FROM games g JOIN bp_actions USING(game_key) WHERE ban_count>0
                         ORDER BY g.game_key,turn_number""")
    for (key, bans), actions in groupby(rows, lambda row: row[:2]):
        if [a[2:] for a in actions] != patterns[bans]:
            raise ValueError(f"BP 轮次、阵营或手次范围不符：{key}")
