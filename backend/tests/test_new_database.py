"""A new index is made aside and put in place whole (store/new_database.py)."""

import sqlite3
import threading
from contextlib import closing

import pytest

from mediamind.store import db, global_people, unified_views
from mediamind.store.new_database import make_new


def _tables(path) -> dict[str, str]:
    with closing(sqlite3.connect(path)) as conn:
        return dict(conn.execute("SELECT type || ' ' || name, COALESCE(sql, '') FROM sqlite_master"))


def _fill(conn) -> None:
    conn.executescript("CREATE TABLE a (x); INSERT INTO a VALUES (1);")


def test_a_new_file_is_whole_and_nothing_is_left_beside_it(tmp_path):
    path = tmp_path / "sub" / "index.db"
    make_new(path, _fill)
    assert [f.name for f in path.parent.iterdir()] == ["index.db"]
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # what is saved in it from now on is safe
        assert conn.execute("SELECT x FROM a").fetchall() == [(1,)]


def test_a_file_that_is_there_is_never_replaced(tmp_path):
    path = tmp_path / "index.db"
    make_new(path, _fill)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("INSERT INTO a VALUES (2)")
        conn.commit()

        def too_late(new):  # another process made it while this one was at it
            raise AssertionError("made again")

        make_new(path, too_late)
        assert conn.execute("SELECT COUNT(*) FROM a").fetchone()[0] == 2


def test_nothing_is_put_in_place_when_making_it_fails(tmp_path):
    def broken(conn):
        conn.execute("CREATE TABLE a (x)")
        raise RuntimeError("no room")

    with pytest.raises(RuntimeError):
        make_new(tmp_path / "index.db", broken)
    assert list(tmp_path.iterdir()) == []


def test_what_a_deleted_file_left_behind_does_not_get_into_the_new_one(tmp_path):
    path = tmp_path / "index.db"
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("CREATE TABLE old (x)")
    conn.commit()
    left = (tmp_path / "index.db-wal").read_bytes()
    conn.close()
    path.unlink()
    (tmp_path / "index.db-wal").write_bytes(left)
    make_new(path, _fill)
    assert set(_tables(path)) == {"table a"}


def test_many_at_once_get_the_same_file(tmp_path):
    path, start, errors = tmp_path / "index.db", threading.Barrier(8), []

    def one():
        try:
            start.wait()
            db.open_db(path).close()
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=one) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and [f.name for f in tmp_path.iterdir()] == ["index.db"]


def test_opening_a_new_index_again_changes_nothing(tmp_path, monkeypatch):
    """Made aside or found there by a later start: the same tables."""
    folder, people = tmp_path / "folder.db", tmp_path / "people.db"
    db.open_db(folder).close()
    global_people.open_global_db(people).close()
    index = unified_views.build_index()
    before = [_tables(f) for f in (folder, people, index)]
    monkeypatch.setattr(db, "_prepared", set())
    monkeypatch.setattr(global_people, "_prepared", set())
    db.open_db(folder).close()
    global_people.open_global_db(people).close()
    global_people.open_global_db(index).close()
    assert [_tables(f) for f in (folder, people, index)] == before
