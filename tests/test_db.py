"""SQLite tests isolated from the project's persistent notes database."""

from pathlib import Path

import database.db as db


def test_initialize_create_list_and_get_note(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "notes.sqlite3")

    db.initialize_database()
    created = db.create_note("Learning MCP", "SQLite persistence works.")
    db.initialize_database()

    assert created["id"] == 1
    assert db.get_note(created["id"])["content"] == "SQLite persistence works."
    assert [note["title"] for note in db.list_notes()] == ["Learning MCP"]
    assert db.get_note(999999) is None
