"""完整版公开核验数据的校验与两版对照。"""

import re
from itertools import zip_longest
from urllib.parse import urlsplit

from .compact import COLUMNS, require_schema

FULL_DATABASE = "kpl-data-full.sqlite3"
ORDER_BASES = {
    "api_recheck", "array_group", "ban_group", "ban_slot", "broadcast_ban_slot",
    "broadcast_last_remainder", "broadcast_pair", "broadcast_pair_remainder",
    "broadcast_pick_slot", "manual_annotation", "pick_group", "recovered_slot",
    "report_ban_slot", "unique_ban_gap", "unique_pick_gap",
}


def evidence_url(value):
    """核验编号和本地备注只留在 review.json。"""
    if not isinstance(value, str) or any(c.isspace() or not c.isprintable() for c in value):
        return None
    try:
        link = urlsplit(value)
        if (link.scheme in ("https", "http") and link.hostname
                and re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", link.hostname)
                and not link.hostname.endswith((".localhost", ".local", ".internal"))
                and link.username is None and link.port is None and "\\" not in value):
            return value
    except ValueError:
        pass
    return None


def validate_full(db):
    if db.execute("""
        SELECT 1 FROM games WHERE CASE WHEN game_id IS NULL THEN
             tencent_bp_source_status IS NOT NULL OR tencent_bp_status IS NOT NULL
          WHEN tencent_bp_source_status IS 'array' THEN
             tencent_bp_status IS NULL OR tencent_bp_status NOT IN ('partial','count_complete')
          WHEN tencent_bp_source_status IS 'empty_array' THEN tencent_bp_status IS NOT 'missing'
          ELSE 1 END LIMIT 1
    """).fetchone():
        raise ValueError("腾讯原始 BP 状态不符合来源")
    if db.execute("""
        SELECT 1 FROM lineups WHERE player_alias IS NOT NULL AND
          (trim(player_alias)='' OR player_alias=player_name OR player_alias GLOB '*[/:\\]*'
           OR instr(player_alias,char(10)) OR instr(player_alias,char(13))) LIMIT 1
    """).fetchone():
        raise ValueError("选手别名无效")
    if db.execute("""
        SELECT 1 FROM bp_actions WHERE
            (turn_number IS NULL)<>(order_basis IS NULL)
            OR (hero_id IS NULL)<>(review_status IS 'confirmed_empty')
            OR review_status='unresolved'
            OR (source<>'tencent_bp' AND evidence_url IS NULL)
            OR (game_id IS NULL AND source IS NOT 'tencent_report') LIMIT 1
    """).fetchone():
        raise ValueError("BP 核验状态、来源或顺序依据不完整")
    for basis, in db.execute("SELECT DISTINCT order_basis FROM bp_actions WHERE order_basis IS NOT NULL"):
        if basis not in ORDER_BASES:
            raise ValueError("未知的 BP 顺序依据")
    for url, in db.execute("""SELECT order_evidence_url FROM games WHERE order_evidence_url IS NOT NULL
                             UNION SELECT evidence_url FROM bp_actions WHERE evidence_url IS NOT NULL"""):
        if not evidence_url(url):
            raise ValueError("核验链接应为公开网页地址")


def compare_editions(compact, full):
    """按主键逐行比较，包括缺少腾讯 ID 的战报局。无主键的异常表保留重复行。"""
    require_schema(compact, exact=True)
    require_schema(full, full=True, exact=True)
    for table, fields in {**COLUMNS, "coverage": ("*",)}.items():
        keys = sorted((r[5], r[1]) for r in compact.execute(f"PRAGMA table_info({table})") if r[5])
        order = ["league_id"] if table == "coverage" else [name for _, name in keys] or fields
        sql = f"SELECT {','.join(fields)} FROM {table} ORDER BY {','.join(order)}"
        if any(a != b for a, b in zip_longest(compact.execute(sql), full.execute(sql))):
            raise ValueError(f"精简版与完整版的 {table} 记录不一致")
