"""腾讯官方赛事目录、赛程、小局与 BP 源记录。"""

import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode


BASE = "https://prod.comp.smoba.qq.com/leaguesite"
INDEX = f"{BASE}/leagues/open"


def schedule_url(league_id):
    return f"{BASE}/matches/open?" + urlencode({"league_id": league_id})


def game_url(game_id):
    return f"{BASE}/battle/open?" + urlencode({"battle_id": game_id})


def _id(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    return str(value).strip() or None


def _source_id(value):
    # 非主键 ID 也可能是空字符串或 0，保留明细中的原值。
    return str(value) if type(value) in (str, int) else None


def _objects(value):
    return value if isinstance(value, list) else []


def _payload(raw, field, key=None, expected=None):
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("code") not in (200, "200"):
        raise ValueError("腾讯接口未返回成功响应")
    value = data.get(field)
    if field == "results":
        if not isinstance(value, list) or any(not isinstance(x, dict) or not _id(x.get(key)) for x in value):
            raise ValueError(f"官方列表缺少 {key}")
        if key == "league_id" and not value:
            raise ValueError("腾讯赛事目录为空")
        if expected and any(_id(x.get("league_id")) != expected for x in value):
            raise ValueError("赛程返回的赛事 ID 不一致")
    elif not isinstance(value, dict) or _id(value.get("battle_id")) != expected:
        raise ValueError("小局详情缺失或小局 ID 不一致")
    return value


def _game_ids(matches):
    return dict.fromkeys(
        _id(slot["battle_id"])
        for m in matches
        for slot in _objects(m.get("match_battle_video_list"))
        if isinstance(slot, dict) and _id(slot.get("battle_id"))
    )


def _snapshots(archive, url, key, expected=None):
    """按接收顺序读取索引版本，当前有效响应始终排最后（含 A→B→A）。"""
    current = archive.read(url)
    history = list(archive.history(url))
    if not history or history[-1] != current:
        history.append(current)
    return [(hashlib.sha256(raw).hexdigest(), _payload(raw, "results", key, expected)) for raw in history]


def _merged(snapshots, key):
    by_id, latest, duplicates = {}, set(), set()
    for digest, records in snapshots:
        latest = set()
        for record in records:
            item_id = _id(record[key])
            if item_id in latest:
                duplicates.add(item_id)
                continue
            by_id[item_id] = record, digest
            latest.add(item_id)
    return by_id, latest, duplicates


def collect(archive, refresh: bool) -> int:
    """默认补缺，刷新时重查未结算或尚无 BP 的小局。返回赛程和小局请求失败总数。"""
    def get(url, field, key=None, expected=None, force=False):
        def validate(raw):
            _payload(raw, field, key, expected)
            return True
        return _payload(archive.fetch(url, refresh=force, validate=validate), field, key, expected)

    get(INDEX, "results", "league_id", force=refresh)
    leagues, _, _ = _merged(_snapshots(archive, INDEX, "league_id"), "league_id")
    battle_ids = {}
    failed_schedules = 0
    for league_id in leagues:
        url = schedule_url(league_id)
        try:
            get(url, "results", "match_id", league_id, force=refresh)
        except Exception as exc:
            archive.failed(url, str(exc))
            failed_schedules += 1
        try:
            for _, matches in _snapshots(archive, url, "match_id", league_id):
                battle_ids.update(_game_ids(matches))
        except FileNotFoundError:
            continue
    print(f"腾讯赛事目录 {len(leagues)} 项，赛程列出 {len(battle_ids)} 个唯一小局。", flush=True)

    def fetch_game(game_id):
        url = game_url(game_id)
        try:
            if refresh:
                try:
                    previous = _payload(archive.read(url), "data", expected=game_id)
                except (FileNotFoundError, ValueError):
                    pass
                else:
                    if _int(previous.get("status")) == 2 and _objects(previous.get("bp_list")):
                        return True
            get(url, "data", expected=game_id, force=refresh)
            return True
        except Exception as exc:
            archive.failed(url, str(exc))
            return False

    successes = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for n, ok in enumerate(pool.map(fetch_game, battle_ids), 1):
            successes += ok
            if n % 250 == 0 or n == len(battle_ids):
                print(f"腾讯小局 {n}/{len(battle_ids)}，成功读取 {successes}。", flush=True)
    return failed_schedules + len(battle_ids) - successes


_SCHEMA = """
CREATE TABLE leagues (
  league_id TEXT PRIMARY KEY, league_name TEXT, league_type TEXT, year INTEGER,
  season TEXT, start_time TEXT, end_time TEXT, status INTEGER, schedule_status TEXT NOT NULL,
  game_version TEXT, game_version_source_url TEXT, source_url TEXT NOT NULL, schedule_url TEXT NOT NULL,
  source_sha256 TEXT NOT NULL, in_latest_index INTEGER NOT NULL
);
CREATE TABLE matches (
  match_id TEXT PRIMARY KEY, league_id TEXT NOT NULL REFERENCES leagues,
  stage_name TEXT, stage_code TEXT, stage_number INTEGER, start_time TEXT, end_time TEXT,
  bo INTEGER, status INTEGER, team1_id TEXT, team1_name TEXT, team1_score INTEGER,
  team2_id TEXT, team2_name TEXT, team2_score INTEGER, winner_slot INTEGER,
  game_version TEXT, game_version_source_url TEXT, source_url TEXT NOT NULL,
  source_sha256 TEXT NOT NULL, in_latest_schedule INTEGER NOT NULL, source_winner_slot INTEGER
);
CREATE TABLE games (
  game_id TEXT PRIMARY KEY, match_id TEXT NOT NULL REFERENCES matches,
  game_number INTEGER, status INTEGER, blue_team_id TEXT, blue_team_name TEXT,
  red_team_id TEXT, red_team_name TEXT, win_camp INTEGER, duration_ms INTEGER,
  bp_status TEXT NOT NULL, order_status TEXT NOT NULL, ban_count INTEGER, pick_count INTEGER,
  lineup_count INTEGER, game_version TEXT, game_version_source_url TEXT,
  source_url TEXT NOT NULL, in_latest_schedule INTEGER NOT NULL,
  bp_source_status TEXT NOT NULL, source_win_camp INTEGER,
  detail_game_number INTEGER, source_sha256 TEXT
);
CREATE TABLE schedule_slots (
  match_id TEXT NOT NULL REFERENCES matches, source_order INTEGER NOT NULL,
  game_number INTEGER, game_id TEXT REFERENCES games, source_url TEXT NOT NULL,
  source_sha256 TEXT NOT NULL, in_latest_schedule INTEGER NOT NULL,
  PRIMARY KEY (match_id,source_order,source_sha256)
);
CREATE TABLE bp_actions (
  game_id TEXT NOT NULL REFERENCES games, source_order INTEGER NOT NULL,
  camp INTEGER, action TEXT, hero_id TEXT, hero_name TEXT, position INTEGER, source_hero_id TEXT,
  PRIMARY KEY (game_id,source_order)
);
CREATE TABLE lineups (
  game_id TEXT NOT NULL REFERENCES games, source_order INTEGER NOT NULL, camp INTEGER,
  team_id TEXT, player_name TEXT, hero_id TEXT, hero_name TEXT, position INTEGER, position_name TEXT, source_hero_id TEXT,
  PRIMARY KEY (game_id,source_order)
);
CREATE TABLE match_data_issues (
  issue TEXT NOT NULL, league_id TEXT, match_id TEXT, game_id TEXT, source_url TEXT NOT NULL, detail TEXT
);
CREATE INDEX matches_by_league ON matches(league_id,start_time);
CREATE INDEX games_by_match ON games(match_id,game_number);
CREATE INDEX bp_by_hero ON bp_actions(hero_id,action);
CREATE VIEW coverage AS
SELECT l.league_id, l.league_name, l.schedule_status,
  COUNT(DISTINCT m.match_id) AS match_count,
  COUNT(DISTINCT CASE WHEN m.status=2 THEN m.match_id END) AS finished_matches,
  COUNT(g.game_id) AS total_games,
  COUNT(CASE WHEN g.in_latest_schedule=1 THEN 1 END) AS latest_schedule_games,
  COUNT(CASE WHEN g.bp_source_status!='unavailable' THEN 1 END) AS games_with_detail,
  COUNT(CASE WHEN g.bp_source_status='array' THEN 1 END) AS games_with_bp,
  COUNT(CASE WHEN g.bp_source_status='empty_array' THEN 1 END) AS empty_bp_arrays,
  COUNT(CASE WHEN g.bp_status='count_complete' THEN 1 END) AS count_complete_games,
  COUNT(CASE WHEN g.bp_status='partial' THEN 1 END) AS partial_games,
  COUNT(CASE WHEN g.bp_status='missing' THEN 1 END) AS missing_bp_games,
  COUNT(CASE WHEN g.bp_source_status='unavailable' THEN 1 END) AS unavailable_games
FROM leagues l LEFT JOIN matches m ON m.league_id=l.league_id
LEFT JOIN games g ON g.match_id=m.match_id GROUP BY l.league_id;
"""


def _insert(db, table, row):
    placeholders = ",".join("?" for _ in row)
    db.execute(f"INSERT INTO {table} VALUES ({placeholders})", row)


def _int(value):
    text = _id(value)
    return int(text) if text and text.isascii() and text.isdecimal() else None


def _version(obj, url):
    # 只接受描述游戏版本的明确字段。season、赛事 ID 和日期均不能替代游戏版本。
    for key in ("game_version", "game_version_number", "client_game_version"):
        if version := _id(obj.get(key)):
            return version, url
    return None, None


def _dict(value):
    return value if isinstance(value, dict) else {}


def _hero_id(row):
    # 实际响应中出现 hero_id=0、hero_name="" 的空位。
    source_id = _id(row.get("hero_id"))
    return source_id if source_id != "0" else None


def _winner(status, camp):
    value = _int(camp)
    return value if _int(status) == 2 and value in (1, 2) else None


def _bp_source_status(game):
    if not game:
        return "unavailable"
    if "bp_list" not in game:
        return "absent"
    value = game["bp_list"]
    if value is None:
        return "null"
    if not isinstance(value, list):
        return "invalid_type"
    return "array" if value else "empty_array"


def _action_rows(game_id, game):
    for i, item in enumerate(_objects(game.get("bp_list")), 1):
        row = _dict(item)
        action = {0: "ban", 1: "pick"}.get(_int(row.get("is_ban_or_pick")))
        yield (game_id, i, _int(row.get("camp")), action, _hero_id(row),
               row.get("hero_name"), _int(row.get("position")), _source_id(row.get("hero_id")))


def _lineup_rows(game_id, game):
    for i, item in enumerate(_objects(game.get("battle_player_list")), 1):
        row = _dict(item)
        yield (game_id, i, _int(row.get("camp")), _source_id(row.get("team_id")), row.get("player_name"),
               _hero_id(row), row.get("hero_name"), _int(row.get("position")), row.get("position_desc"),
               _source_id(row.get("hero_id")))


def _classify(actions):
    if not actions:
        return "missing", "not_observed"
    counts = Counter((row[2], row[3]) for row in actions)
    all_known = all(row[2] in (1, 2) and row[3] and row[4] for row in actions)
    usual_counts = (counts[1, "pick"] == counts[2, "pick"] == 5
                    and counts[1, "ban"] == counts[2, "ban"] and counts[1, "ban"] in (4, 5))
    return ("count_complete" if all_known and usual_counts else "partial"), "source_array"


def _game(db, archive, league_id, match_id, game_id, seq, latest, issue):
    url = game_url(game_id)
    try:
        raw = archive.read(url)
        game = _payload(raw, "data", expected=game_id)
    except (FileNotFoundError, ValueError) as exc:
        game = {}
        issue("detail_unavailable", league_id, match_id, game_id, url, str(exc))

    detail_seq = _int(game.get("battle_seq"))
    if seq and detail_seq and seq != detail_seq:
        issue("conflicting_game_number", league_id, match_id, game_id, url, f"schedule={seq} detail={detail_seq}")
    seq = seq if seq is not None else detail_seq
    actions = list(_action_rows(game_id, game))
    lineups = list(_lineup_rows(game_id, game))
    counts = Counter(row[3] for row in actions)
    status, order_status = _classify(actions) if game else ("unavailable", "not_observed")
    blue, red = _dict(game.get("camp1")), _dict(game.get("camp2"))
    _insert(db, "games", (
        game_id, match_id, seq, _int(game.get("status")),
        _source_id(blue.get("team_id")), blue.get("team_name"), _source_id(red.get("team_id")), red.get("team_name"),
        _winner(game.get("status"), game.get("win_camp")), _int(game.get("game_duration")), status, order_status,
        counts["ban"] if game else None, counts["pick"] if game else None, len(lineups) if game else None,
        *_version(game, url), url, int(latest), _bp_source_status(game), _id(game.get("win_camp")),
        detail_seq, hashlib.sha256(raw).hexdigest() if game else None,
    ))
    db.executemany("INSERT INTO bp_actions VALUES (?,?,?,?,?,?,?,?)", actions)
    db.executemany("INSERT INTO lineups VALUES (?,?,?,?,?,?,?,?,?,?)", lineups)


def _slots(match):
    for n, item in enumerate(_objects(match.get("match_battle_video_list")), 1):
        slot = _dict(item)
        yield n, _id(slot.get("battle_id")), _int(slot.get("battle_seq"))


def _slot_history(snapshots):
    history = defaultdict(dict)
    for digest, records in snapshots:
        for match in records:
            entries = history[_id(match["match_id"])]
            for entry in _slots(match):
                entries[entry] = digest
    return history


def build(db: sqlite3.Connection, archive):
    """仅使用已归档的源字节建立可关联的数据表；调用方负责新库及事务。"""
    leagues, latest_leagues, duplicate_leagues = _merged(_snapshots(archive, INDEX, "league_id"), "league_id")
    db.executescript(_SCHEMA)
    seen_matches, seen_games = {}, {}

    def issue(*values):
        _insert(db, "match_data_issues", values)

    for lid in sorted(duplicate_leagues):
        issue("duplicate_league", lid, None, None, INDEX, None)
    for lid, (league, league_sha) in leagues.items():
        schedule = schedule_url(lid)
        try:
            snapshots = _snapshots(archive, schedule, "match_id", lid)
            schedule_status = "available"
        except (FileNotFoundError, ValueError) as exc:
            snapshots = []
            schedule_status = "unavailable"
            issue("schedule_unavailable", lid, None, None, schedule, str(exc))
        matches, latest_matches, duplicate_matches = _merged(snapshots, "match_id")
        historical_slots = _slot_history(snapshots)
        _insert(db, "leagues", (
            lid, league.get("league_name"), league.get("league_type_name"), _int(league.get("year")),
            _id(league.get("season")), league.get("start_time"), league.get("end_time"), _int(league.get("status")),
            schedule_status, *_version(league, INDEX), INDEX, schedule, league_sha, int(lid in latest_leagues),
        ))
        for mid in sorted(duplicate_matches):
            issue("duplicate_match", lid, mid, None, schedule, None)
        for mid, (match, match_sha) in matches.items():
            if mid in seen_matches:
                issue("duplicate_match", lid, mid, None, schedule, f"first_league={seen_matches[mid]}")
                continue
            seen_matches[mid] = lid
            a, b = _dict(match.get("camp1")), _dict(match.get("camp2"))
            _insert(db, "matches", (
                mid, lid, match.get("match_stage_desc"), match.get("match_stage_name"),
                _int(match.get("match_stage_seq")), match.get("start_time"), match.get("end_time"),
                _int(match.get("bo")), _int(match.get("status")),
                _id(a.get("team_id")), a.get("team_name"), _int(a.get("score")),
                _id(b.get("team_id")), b.get("team_name"), _int(b.get("score")), _winner(match.get("status"), match.get("win_camp")),
                *_version(match, schedule), schedule, match_sha, int(mid in latest_matches), _id(match.get("win_camp")),
            ))
            slots = list(_slots(match))
            if _int(match.get("status")) == 2:
                if not slots:
                    issue("ended_match_without_games", lid, mid, None, schedule, None)
                scores = (_int(a.get("score")), _int(b.get("score")))
                if None not in scores and sum(scores) != len(slots):
                    issue("score_slot_count_mismatch", lid, mid, None, schedule,
                          f"score_sum={sum(scores)} slots={len(slots)}")
            seen_numbers, observed_games = set(), set()
            for n, gid, seq in slots:
                if seq in seen_numbers:
                    issue("duplicate_game_number", lid, mid, gid, schedule, f"game_number={seq}")
                if seq is not None:
                    seen_numbers.add(seq)
                if gid in observed_games:
                    issue("duplicate_game_id", lid, mid, gid, schedule, f"source_order={n}")
                if gid:
                    observed_games.add(gid)
                else:
                    issue("slot_without_game_id", lid, mid, None, schedule, f"source_order={n}")
            current = set(slots)
            entries = dict.fromkeys([*slots, *historical_slots[mid]])
            for n, gid, seq in entries:
                entry = n, gid, seq
                latest = mid in latest_matches and entry in current
                if gid and gid not in seen_games:
                    seen_games[gid] = mid
                    _game(db, archive, lid, mid, gid, seq, latest, issue)
                elif gid and seen_games[gid] != mid:
                    issue("duplicate_game_id", lid, mid, gid, schedule, f"first_match={seen_games[gid]}")
                _insert(db, "schedule_slots", (mid, n, seq, gid, schedule, historical_slots[mid][entry], int(latest)))
