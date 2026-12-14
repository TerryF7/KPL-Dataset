"""接口增量先生成逐行差异，再将明确选中的完整系列赛合入新副本。"""

import json
import shutil
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from .build import COLLECTION_ID, DATABASE, _validate, check
from .compact import COLUMNS, FULL_COLUMNS, turn_slots, work_is_full
from .full import evidence_url
from .release import fingerprint, new_directory

KEYS = {
    "leagues": ("league_id",), "matches": ("match_key",), "games": ("game_key",),
    "schedule_slots": ("game_key",), "lineups": ("game_key", "source_order"),
    "bp_actions": ("game_key", "source_order"),
}
ORDER_FIELDS = {"turn_number", "order_min", "order_max", "order_status", "bp_status"}


def _read(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _key(table, row):
    return tuple(row[c] for c in KEYS[table])


def _series(db, match, *, raw):
    """按所属系列赛分批读取，不把旧赛程的槽位或未上场的占位符当作新局。"""
    mid = match["match_id"]
    header = dict(match)
    if raw:
        header["match_key"] = f"api:{mid}"
    yield "matches", header
    field = "match_id" if raw else "match_key"
    identity = mid if raw else header["match_key"]
    current = " AND in_latest_schedule=1" if raw else ""
    games = db.execute(f"SELECT * FROM games WHERE {field}=?{current} ORDER BY game_number,game_id", (identity,))
    for game in games:
        data = dict(game)
        if raw:
            data.update(match_key=header["match_key"], game_key="api:" + game["game_id"])
        yield "games", data
        for table in ("lineups", "bp_actions"):
            column = "game_id" if raw else "game_key"
            for row in db.execute(f"SELECT * FROM {table} WHERE {column}=? ORDER BY source_order", (data[column],)):
                yield table, dict(row, game_key=data["game_key"])
    for slot in db.execute(f"SELECT * FROM schedule_slots WHERE {field}=?{current} ORDER BY source_order", (identity,)):
        if raw and not slot["game_id"]:
            raise ValueError(f"{mid} 有未识别的赛程槽位")
        yield "schedule_slots", (dict(slot, match_key=header["match_key"], game_key="api:" + slot["game_id"])
                                 if raw else dict(slot))


def _change(table, before, after, *, full=False):
    columns = (FULL_COLUMNS if full else COLUMNS)[table]
    key = {c: after[c] for c in KEYS[table]}
    if before is None:
        row = {c: after[c] for c in columns if c in after and c not in ORDER_FIELDS}
        return dict(table=table, key=key, before=None, after=row)
    # 目录和赛程摘要由多条记录共享，单纯摘要变化不应覆盖已核验的历史。
    fields = [c for c in columns if c not in ORDER_FIELDS and c != "source_sha256"
              and c in after and before[c] != after[c]]
    if fields:
        if "source_sha256" in after and before["source_sha256"] != after["source_sha256"]:
            fields.append("source_sha256")
        return dict(table=table, key=key, before={c: before[c] for c in fields}, after={c: after[c] for c in fields})


def _review_fields(table, before, row):
    """核验字段只取自已审定的历史或实际接口记录，不从采集库读同名附加列。"""
    for field in FULL_COLUMNS[table][len(COLUMNS[table]):]:
        row.pop(field, None)
    if table == "games" and before is None:
        row.update(tencent_bp_source_status=row["bp_source_status"], tencent_bp_status=row["bp_status"])
    if table == "lineups" and before and before["player_alias"]:
        if row["player_name"] == before["player_alias"]:
            row["player_name"] = before["player_name"]
        elif row["player_name"] != before["player_name"]:
            row["player_alias"] = None
    if table == "bp_actions" and (not before or any(
        row[c] != before[c] for c in ("camp", "action", "hero_id", "hero_name", "source_hero_id")
    )):
        empty = row["action"] == "ban" and row["hero_id"] is None
        row.update(source="tencent_bp", evidence_url=None, review_status="confirmed_empty" if empty else None)


def _compare_series(base, collected, match, issues, *, full):
    key = "api:" + match["match_id"]
    previous = base.execute("SELECT * FROM matches WHERE match_key=?", (key,)).fetchone()
    old = {(table, _key(table, row)): row for table, row in _series(base, previous, raw=False)} if previous else {}
    rows, orders, seen, conflicts = [], set(), set(), list(issues)
    game_sources = {}
    if previous and previous["league_id"] != match["league_id"]:
        conflicts.append("系列赛归属赛事变化")
    if match["status"] != 2:
        conflicts.append("系列赛未完结")
    try:
        for table, row in _series(collected, match, raw=True):
            k = table, _key(table, row)
            if k in seen:
                conflicts.append(f"重复记录 {k}")
                continue
            seen.add(k)
            if table == "games":
                game_sources[row["game_key"]] = row
                if k not in old and base.execute("SELECT 1 FROM games WHERE game_key=?", (row["game_key"],)).fetchone():
                    conflicts.append(f"{row['game_key']} 已归属其他系列赛")
                if row["status"] != 2 or row["bp_source_status"] != "array":
                    conflicts.append(f"{row['game_key']} 未完结或缺少 BP")
            if full:
                _review_fields(table, old.get(k), row)
            if change := _change(table, old.get(k), row, full=full):
                rows.append(change)
                if table == "bp_actions" or (table == "games" and k not in old):
                    orders.add(row["game_key"])
    except ValueError as exc:
        conflicts.append(str(exc))
    # 详情中只有出场或 BP 变化时，games 也要指向本次复核的原始响应。
    edited = {r["key"]["game_key"] for r in rows if r["table"] in ("lineups", "bp_actions")}
    game_changes = {r["key"]["game_key"]: r for r in rows if r["table"] == "games"}
    for gid in sorted(edited):
        previous = old.get(("games", (gid,)))
        if not previous:
            continue
        game = game_sources[gid]
        fields = {"source_sha256": game["source_sha256"]}
        if full and gid in orders:
            fields.update(tencent_bp_source_status=game["bp_source_status"], tencent_bp_status=game["bp_status"])
        changed = {c: v for c, v in fields.items() if previous[c] != v}
        if changed:
            if gid not in game_changes:
                game_changes[gid] = dict(table="games", key={"game_key": gid}, before={}, after={})
                rows.append(game_changes[gid])
            game_changes[gid]["before"].update({c: previous[c] for c in changed})
            game_changes[gid]["after"].update(changed)
    missing = sorted({k[0] for table, k in old.keys() - seen if table != "matches"})
    if missing:
        conflicts.append("采集缺少已核验的记录，保留原值：" + "、".join(missing))
    if not any(t == "games" for t, _ in seen):
        conflicts.append("没有已收录的小局")
    if rows or conflicts:
        return {"league_id": match["league_id"], "rows": rows, "conflicts": conflicts, "orders": sorted(orders)}


def compare(base: Path, collected: Path, league=None):
    """提供可复核的增量，缺失的旧记录仅提示，永不生成删除操作。"""
    stamps = fingerprint(base), fingerprint(collected)
    changes, issues = {}, defaultdict(list)
    with closing(_read(base)) as work, closing(_read(collected)) as raw:
        full = work_is_full(work)
        if work.execute("SELECT 1 FROM sqlite_schema WHERE type='trigger'").fetchone():
            raise ValueError("工作库含自定义触发器，请先导出干净的发布库")
        if raw.execute("PRAGMA application_id").fetchone()[0] != COLLECTION_ID:
            raise ValueError("增量来源必须为 build 或 update 生成的采集库")
        _validate(raw)
        work.row_factory = raw.row_factory = sqlite3.Row
        absent = {r[0] for r in work.execute("SELECT match_key FROM matches WHERE ? IS NULL OR league_id=?", (league, league))}
        for issue, lid, mid in raw.execute("SELECT issue,league_id,match_id FROM match_data_issues ORDER BY rowid"):
            issues["api:" + mid if mid else "league:" + lid].append(issue)
        leagues = raw.execute("""SELECT * FROM leagues WHERE in_latest_index=1 AND (? IS NULL OR league_id=?)
                                 ORDER BY league_id""", (league, league)).fetchall()
        if not leagues:
            raise ValueError("采集库中没有指定的现行赛事")
        for item in leagues:
            lid = item["league_id"]
            key = "league:" + lid
            before = work.execute("SELECT * FROM leagues WHERE league_id=?", (lid,)).fetchone()
            delta = _change("leagues", dict(before) if before else None, dict(item))
            if delta or issues[key]:
                changes[key] = dict(league_id=lid, rows=[delta] if delta else [], conflicts=issues[key], orders=[])
            for match in raw.execute("""SELECT * FROM matches WHERE league_id=? AND in_latest_schedule=1
                                         ORDER BY match_id""", (lid,)):
                key = "api:" + match["match_id"]
                absent.discard(key)
                if diff := _compare_series(work, raw, match, issues[key] + issues["league:" + lid], full=full):
                    changes[key] = diff
    if stamps != (fingerprint(base), fingerprint(collected)):
        raise ValueError("比对过程中输入库发生变化")
    review = {key: {"approve": False, "orders": {
        gid: {"evidence": "", "mode": "", "source_orders": []} for gid in entry["orders"]
    }} for key, entry in changes.items() if not entry["conflicts"]}
    return dict(format=1, base_sha256=stamps[0], collected_sha256=stamps[1], league_id=league,
                not_observed=sorted(absent), changes=changes, review=review)


def write_plan(base, collected, output, league=None):
    plan = compare(base, collected, league)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        json.dump(plan, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    return plan


def _apply(db, row):
    # 仅使用本次从两份数据库重新生成的字段，评审文件不提供 SQL 或列名。
    table, values, key = row["table"], row["after"].copy(), row["key"]
    if row["before"] is None:
        if table == "games":
            values.update(bp_status="pending", order_status="pending")
        placeholders = ",".join("?" for _ in values)
        db.execute(f"INSERT INTO {table} ({','.join(values)}) VALUES ({placeholders})", tuple(values.values()))
        return
    assignment = ",".join(f"{c}=?" for c in values)
    condition = " AND ".join(f"{c}=?" for c in key)
    result = db.execute(f"UPDATE {table} SET {assignment} WHERE {condition}", (*values.values(), *key.values()))
    if result.rowcount != 1:
        raise ValueError(f"待修改记录不存在或不唯一：{key}")


def _apply_order(db, game, decision, *, full):
    if not isinstance(decision, dict) or set(decision) != {"evidence", "mode", "source_orders"}:
        raise ValueError(f"{game} 的 BP 核验格式无效")
    source, mode, order = decision["evidence"], decision["mode"], decision["source_orders"]
    if not isinstance(source, str) or not source.strip():
        raise ValueError(f"{game} 缺少 BP 顺序核验依据")
    bans, = db.execute("SELECT ban_count FROM games WHERE game_key=?", (game,)).fetchone()
    if mode == "blind_pick" and bans == 0 and order == []:
        status = "partial"
        db.execute("UPDATE bp_actions SET turn_number=NULL,order_min=NULL,order_max=NULL WHERE game_key=?", (game,))
    elif mode == "turn_ranges" and bans in (8, 10):
        if (not isinstance(order, list) or any(type(i) is not int for i in order)
                or sorted(order) != list(range(1, 11 + bans))):
            raise ValueError(f"{game} 须按核实的 BP 手序列出所有 source_order，不得缺漏或重复")
        status = "count_complete"
        db.executemany("""UPDATE bp_actions SET turn_number=?,order_min=?,order_max=?
                          WHERE game_key=? AND source_order=?""",
                       [(*slot[:3], game, index) for slot, index in zip(turn_slots(bans), order, strict=True)])
    else:
        raise ValueError(f"{game} 赛制与禁用位数不符")
    db.execute("UPDATE games SET bp_status=?,order_status=? WHERE game_key=?", (status, mode, game))
    if full:
        url = evidence_url(source.strip())
        db.execute("UPDATE games SET order_evidence_url=? WHERE game_key=?", (url, game))
        db.execute("UPDATE bp_actions SET order_basis=? WHERE game_key=?",
                   ("manual_annotation" if bans else None, game))
        db.execute("""UPDATE bp_actions SET evidence_url=? WHERE game_key=? AND source='tencent_bp'
                      AND review_status='confirmed_empty' AND evidence_url IS NULL""", (url, game))


def _approved(plan, expected):
    decisions = plan.pop("review", None)
    template = expected.pop("review")
    if plan != expected:
        raise ValueError("工作库、采集库或差异内容已变化，请重新生成并核对清单")
    if not isinstance(decisions, dict) or not decisions.keys() <= template.keys():
        raise ValueError("存在未知或有冲突的审批项")
    selected = {}
    for key, decision in decisions.items():
        if (not isinstance(decision, dict) or set(decision) != {"approve", "orders"}
                or type(decision["approve"]) is not bool or not isinstance(decision["orders"], dict)
                or decision["orders"].keys() != template[key]["orders"].keys()):
            raise ValueError(f"{key} 的审批或小局范围无效")
        if decision["approve"]:
            selected[key] = decision
    if not selected:
        raise ValueError("没有明确批准的变更")
    return selected


def merge(base: Path, collected: Path, plan_path: Path, output: Path):
    """只将经确认且无冲突的增量写到新目录，失败时不产生半成品。"""
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if not isinstance(plan, dict) or (plan.get("league_id") is not None and not isinstance(plan["league_id"], str)):
        raise ValueError("无效的增量清单")
    expected = compare(base, collected, plan.get("league_id"))
    selected = _approved(plan, expected)
    with new_directory(output) as staged:
        database = staged / DATABASE
        shutil.copyfile(base, database)
        if fingerprint(database) != expected["base_sha256"]:
            raise ValueError("工作库已变化")
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            full = work_is_full(db)
            for key, change in expected["changes"].items():
                if key not in selected:
                    continue
                for row in change["rows"]:
                    _apply(db, row)
                for gid, decision in selected[key]["orders"].items():
                    _apply_order(db, gid, decision, full=full)
        check(staged)
        if fingerprint(base) != expected["base_sha256"] or fingerprint(collected) != expected["collected_sha256"]:
            raise ValueError("合并过程中输入库发生变化")
        audit = dict(expected, review=selected, result_sha256=fingerprint(database))
        audit["changes"] = {k: expected["changes"][k] for k in selected}
        (staged / "review.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return list(selected)
