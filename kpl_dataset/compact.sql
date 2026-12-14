-- v0.3.0 精简版的公开表、索引与视图。重新导出时不携带工作库的附加内容。
CREATE TABLE leagues (
  league_id TEXT PRIMARY KEY, league_name TEXT, league_type TEXT, year INTEGER,
  season TEXT, start_time TEXT, end_time TEXT, status INTEGER, schedule_status TEXT NOT NULL,
  game_version TEXT, game_version_source_url TEXT, source_url TEXT NOT NULL, schedule_url TEXT NOT NULL,
  source_sha256 TEXT NOT NULL, in_latest_index INTEGER NOT NULL
);

CREATE TABLE matches (
  match_id TEXT UNIQUE, league_id TEXT NOT NULL REFERENCES leagues,
  stage_name TEXT, stage_code TEXT, stage_number INTEGER, start_time TEXT, end_time TEXT,
  bo INTEGER, status INTEGER, team1_id TEXT, team1_name TEXT, team1_score INTEGER,
  team2_id TEXT, team2_name TEXT, team2_score INTEGER, winner_slot INTEGER,
  game_version TEXT, game_version_source_url TEXT, source_url TEXT NOT NULL,
  source_sha256 TEXT NOT NULL, in_latest_schedule INTEGER NOT NULL, source_winner_slot INTEGER,
  match_key TEXT NOT NULL PRIMARY KEY,
  CHECK (CASE WHEN match_id IS NULL THEN match_key GLOB 'report:[0-9]*'
              ELSE match_id <> '' AND match_key = 'api:' || match_id END)
);

CREATE TABLE games (
  game_id TEXT UNIQUE, match_id TEXT REFERENCES matches(match_id),
  game_number INTEGER NOT NULL, status INTEGER, blue_team_id TEXT, blue_team_name TEXT,
  red_team_id TEXT, red_team_name TEXT, win_camp INTEGER, duration_ms INTEGER,
  bp_status TEXT NOT NULL, order_status TEXT NOT NULL, ban_count INTEGER, pick_count INTEGER,
  lineup_count INTEGER, game_version TEXT, game_version_source_url TEXT,
  source_url TEXT NOT NULL, in_latest_schedule INTEGER NOT NULL,
  bp_source_status TEXT NOT NULL, source_win_camp INTEGER,
  detail_game_number INTEGER, source_sha256 TEXT,
  match_key TEXT NOT NULL REFERENCES matches(match_key), game_key TEXT NOT NULL PRIMARY KEY,
  UNIQUE (match_key, game_number),
  CHECK (CASE WHEN match_id IS NULL THEN match_key GLOB 'report:[0-9]*'
              ELSE match_key = 'api:' || match_id END),
  CHECK (CASE WHEN game_id IS NULL THEN game_key GLOB 'report:[0-9]*:[0-9]*'
              ELSE game_id <> '' AND game_key = 'api:' || game_id END)
);

CREATE TABLE schedule_slots (
  match_id TEXT REFERENCES matches(match_id), source_order INTEGER NOT NULL,
  game_number INTEGER, game_id TEXT REFERENCES games(game_id), source_url TEXT NOT NULL,
  source_sha256 TEXT NOT NULL, in_latest_schedule INTEGER NOT NULL,
  match_key TEXT NOT NULL REFERENCES matches(match_key),
  game_key TEXT NOT NULL PRIMARY KEY REFERENCES games(game_key),
  CHECK (CASE WHEN game_id IS NULL THEN game_key GLOB 'report:[0-9]*:[0-9]*'
              ELSE game_key = 'api:' || game_id END)
);

CREATE TABLE lineups (
  game_id TEXT REFERENCES games(game_id), source_order INTEGER NOT NULL, camp INTEGER,
  team_id TEXT, player_name TEXT, hero_id TEXT, hero_name TEXT, position INTEGER,
  position_name TEXT, source_hero_id TEXT, game_key TEXT NOT NULL REFERENCES games(game_key),
  PRIMARY KEY (game_key,source_order),
  CHECK (CASE WHEN game_id IS NULL THEN game_key GLOB 'report:[0-9]*:[0-9]*'
              ELSE game_key = 'api:' || game_id END)
);

CREATE TABLE bp_actions (
  game_id TEXT REFERENCES games(game_id), source_order INTEGER NOT NULL, camp INTEGER,
  action TEXT, hero_id TEXT, hero_name TEXT, position INTEGER, source_hero_id TEXT,
  turn_number INTEGER, order_min INTEGER, order_max INTEGER, game_key TEXT NOT NULL REFERENCES games(game_key),
  PRIMARY KEY (game_key,source_order),
  CHECK (CASE WHEN game_id IS NULL THEN game_key GLOB 'report:[0-9]*:[0-9]*'
              ELSE game_key = 'api:' || game_id END),
  CHECK ((turn_number IS NULL AND order_min IS NULL AND order_max IS NULL)
      OR (turn_number IS NOT NULL AND order_min IS NOT NULL AND order_max IS NOT NULL
          AND turn_number > 0 AND order_min > 0 AND order_min <= order_max))
);

CREATE TABLE match_data_issues (
  issue TEXT NOT NULL, league_id TEXT, match_id TEXT, game_id TEXT, source_url TEXT NOT NULL, detail TEXT
);

CREATE INDEX matches_by_league ON matches(league_id,start_time);

CREATE INDEX games_by_match ON games(match_id,game_number);

CREATE INDEX slots_by_match ON schedule_slots(match_key,game_number);

CREATE INDEX lineups_by_game_id ON lineups(game_id,source_order) WHERE game_id IS NOT NULL;

CREATE INDEX bp_by_game_id ON bp_actions(game_id,source_order) WHERE game_id IS NOT NULL;

CREATE UNIQUE INDEX bp_by_hero ON bp_actions(hero_id,action,game_key,camp);

CREATE VIEW coverage AS
SELECT l.league_id, l.league_name, l.schedule_status,
  COUNT(DISTINCT m.match_key) AS match_count,
  COUNT(DISTINCT CASE WHEN m.status=2 THEN m.match_key END) AS finished_matches,
  COUNT(g.game_key) AS total_games,
  COUNT(CASE WHEN g.in_latest_schedule=1 THEN 1 END) AS latest_schedule_games,
  COUNT(CASE WHEN g.bp_source_status!='unavailable' THEN 1 END) AS games_with_detail,
  COUNT(CASE WHEN g.bp_source_status IN ('array','report') THEN 1 END) AS games_with_bp,
  COUNT(CASE WHEN g.bp_source_status='empty_array' THEN 1 END) AS empty_bp_arrays,
  COUNT(CASE WHEN g.bp_status='count_complete' THEN 1 END) AS count_complete_games,
  COUNT(CASE WHEN g.bp_status='partial' THEN 1 END) AS partial_games,
  COUNT(CASE WHEN g.bp_status='missing' THEN 1 END) AS missing_bp_games,
  COUNT(CASE WHEN g.bp_source_status='unavailable' THEN 1 END) AS unavailable_games
FROM leagues l LEFT JOIN matches m ON m.league_id=l.league_id
LEFT JOIN games g ON g.match_key=m.match_key GROUP BY l.league_id;
