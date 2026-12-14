"""Content-addressed archive for the public Tencent dataset endpoints."""

import hashlib
import sqlite3
import threading
import time
import zlib
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser


ENDPOINTS = {
    "prod.comp.smoba.qq.com": {
        "/leaguesite/leagues/open", "/leaguesite/matches/open", "/leaguesite/battle/open",
    },
}
AGENT = "KPL-Dataset/0.1 (local KPL research dataset)"


class ArchiveIntegrityError(RuntimeError):
    """A stored payload is corrupt; an offline build must stop."""


def unpack(url, digest, packed):
    if packed is None:
        raise ArchiveIntegrityError(f"归档缺少响应正文：{url}")
    try:
        raw = zlib.decompress(packed)
    except zlib.error as exc:
        raise ArchiveIntegrityError(f"原始响应无法解压：{url}") from exc
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ArchiveIntegrityError(f"原始响应摘要不匹配：{url}")
    return raw


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def allowed_host(url):
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.fragment
            or parts.path not in ENDPOINTS.get(parts.netloc, ())):
        raise ValueError(f"不在腾讯公开数据接口清单内：{url}")
    return parts.netloc


def download(url):
    for attempt in range(3):
        try:
            request = Request(url, headers={"User-Agent": AGENT})
            with build_opener(NoRedirect()).open(request, timeout=25) as response:
                data = response.read(32_000_001)
                if len(data) > 32_000_000:
                    raise ValueError(f"接口响应超过 32 MB：{url}")
                return data
        except HTTPError as exc:
            if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                raise
            retry = exc.headers.get("Retry-After")
            if retry:
                wait = (float(retry) if retry.isdigit() else
                        parsedate_to_datetime(retry).timestamp() - time.time())
                if wait > 60:
                    raise
                time.sleep(max(0, wait))
        except (TimeoutError, ConnectionError, URLError):
            if attempt == 2:
                raise
        time.sleep(2**attempt)


class Archive:
    def __init__(self, path: Path, *, offline=False, revision=None):
        self.offline = offline
        self.lock = threading.RLock()
        self.network_lock = threading.Lock()
        self.policies = {}
        self.next_request = {}
        if offline:
            self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            self.db.execute("BEGIN")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
            # 检查必须早于切换 WAL，防止误把比赛库作为 --archive 写入。
            tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            if tables and tables != {"bodies", "observations"}:
                self.db.close()
                raise ValueError(f"不是腾讯接口响应归档：{path}")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS bodies (
                    sha256 TEXT PRIMARY KEY, compressed BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS observations (
                    id INTEGER PRIMARY KEY, url TEXT NOT NULL, fetched_at TEXT NOT NULL,
                    sha256 TEXT REFERENCES bodies, error TEXT
                );
                CREATE INDEX IF NOT EXISTS response_history ON observations(url, id);
            """)
        current = self.db.execute("SELECT coalesce(max(id),0) FROM observations").fetchone()[0]
        if revision is not None and (not offline or not 0 < revision <= current):
            raise ValueError(f"未知归档序号：{revision}")
        self.revision = (current if revision is None else revision) if offline else None

    def close(self):
        self.db.close()

    def read(self, url):
        allowed_host(url)
        with self.lock:
            row = self.db.execute("""
                SELECT observations.sha256, compressed FROM observations LEFT JOIN bodies USING(sha256)
                WHERE url=? AND id<=? AND observations.sha256 IS NOT NULL ORDER BY id DESC LIMIT 1
            """, (url, self.revision if self.offline else 2**63-1)).fetchone()
        if row is None:
            raise FileNotFoundError(url)
        return unpack(url, *row)

    def history(self, url):
        allowed_host(url)
        limit = self.revision if self.offline else 2**63-1
        with self.lock:
            rows = self.db.execute("""
                SELECT sha256,compressed FROM (
                    SELECT sha256,max(id) AS last_seen FROM observations
                    WHERE url=? AND id<=? AND sha256 IS NOT NULL GROUP BY sha256
                ) LEFT JOIN bodies USING(sha256) ORDER BY last_seen
            """, (url, limit)).fetchall()
        for digest, packed in rows:
            yield unpack(url, digest, packed)

    def failed(self, url, error):
        if self.offline:
            raise RuntimeError("离线归档为只读")
        allowed_host(url)
        with self.lock, self.db:
            self.db.execute("INSERT INTO observations(url,fetched_at,error) VALUES(?,?,?)",
                            (url, datetime.now(UTC).isoformat(), str(error)))

    def _pace(self, url, host):
        with self.network_lock:
            if host not in self.policies:
                policy = RobotFileParser(f"https://{host}/robots.txt")
                try:
                    body = download(policy.url)
                except HTTPError as exc:
                    if exc.code not in (404, 410):
                        raise
                    body = b""
                policy.parse(body.decode("utf-8-sig").splitlines())
                self.policies[host] = policy
            policy = self.policies[host]
            if not policy.can_fetch(AGENT, url):
                raise PermissionError(f"站点访问规则限制：{url}")
            spacing = max(0.10, policy.crawl_delay(AGENT) or 0)
            rate = policy.request_rate(AGENT)
            if rate and rate.requests > 0:
                spacing = max(spacing, rate.seconds / rate.requests)
            deadline = max(time.monotonic(), self.next_request.get(host, 0))
            self.next_request[host] = deadline + spacing
        time.sleep(max(0, deadline - time.monotonic()))

    def fetch(self, url, *, refresh=False, validate=None):
        host = allowed_host(url)
        if not refresh or self.offline:
            try:
                cached = self.read(url)
            except FileNotFoundError:
                if self.offline:
                    raise
            else:
                if validate is not None:
                    validate(cached)
                return cached
        self._pace(url, host)
        data = download(url)
        if validate is not None:
            validate(data)
        digest = hashlib.sha256(data).hexdigest()
        packed = zlib.compress(data)
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO bodies VALUES(?,?)", (digest, packed))
            self.db.execute("INSERT INTO observations(url,fetched_at,sha256) VALUES(?,?,?)",
                            (url, datetime.now(UTC).isoformat(), digest))
        return data
