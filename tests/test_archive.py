import sqlite3
from contextlib import closing

import pytest

from kpl_dataset import archive as dataset_archive


def test_offline_revision_and_failed_refresh(tmp_path, monkeypatch):
    path = tmp_path / "raw.sqlite3"
    url = "https://prod.comp.smoba.qq.com/leaguesite/leagues/open"
    payloads = iter((b"first", b"second", b"first", b"invalid"))
    monkeypatch.setattr(dataset_archive.Archive, "_pace", lambda *args: None)
    monkeypatch.setattr(dataset_archive, "download", lambda _: next(payloads))
    with closing(dataset_archive.Archive(path)) as archive:
        assert archive.fetch(url) == archive.fetch(url) == b"first"
        assert archive.fetch(url, refresh=True) == b"second"
        assert archive.fetch(url, refresh=True) == b"first"

        def invalid(_):
            raise ValueError("bad payload")

        with pytest.raises(ValueError):
            archive.fetch(url, refresh=True, validate=invalid)
        archive.failed(url, "bad payload")
        assert list(archive.history(url)) == [b"second", b"first"]
    with closing(dataset_archive.Archive(path, offline=True, revision=2)) as snapshot:
        assert snapshot.read(url) == b"second"
        assert list(snapshot.history(url)) == [b"first", b"second"]
    with closing(dataset_archive.Archive(path, offline=True)) as snapshot:
        assert snapshot.read(url) == b"first"
        assert snapshot.db.execute("SELECT error FROM observations ORDER BY id DESC LIMIT 1").fetchone() == ("bad payload",)
        with pytest.raises(FileNotFoundError):
            snapshot.fetch(url + "?absent=1")
        with pytest.raises(ValueError):
            snapshot.fetch("https://pvp.qq.com/web201706/newsdetail.shtml?tid=123")


def test_offline_detects_changed_raw_bytes(tmp_path, monkeypatch):
    path = tmp_path / "raw.sqlite3"
    url = "https://prod.comp.smoba.qq.com/leaguesite/leagues/open"
    monkeypatch.setattr(dataset_archive.Archive, "_pace", lambda *args: None)
    monkeypatch.setattr(dataset_archive, "download", lambda _: b"source")
    with closing(dataset_archive.Archive(path)) as archive:
        archive.fetch(url)
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE bodies SET compressed = ?", (dataset_archive.zlib.compress(b"altered"),))
        db.commit()
    with closing(dataset_archive.Archive(path, offline=True)) as snapshot:
        with pytest.raises(dataset_archive.ArchiveIntegrityError, match="摘要"):
            snapshot.read(url)
