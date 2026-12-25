import sqlite3
import os
from pathlib import Path
from datetime import datetime, timezone

# Project root directory
BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("MCP_NOTES_DB_PATH", BASE_DIR / "data" / "notes.db"))


def get_connection():
    """Create and return a SQLite database connection."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(DB_PATH)


def initialize_database():
    """Create the notes table if it does not already exist."""
    connection = get_connection()

    try:
        cursor = connection.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        connection.commit()

    finally:
        connection.close()


def create_note(title, content):
    """Create a note and return the newly created record."""
    now = datetime.now(timezone.utc).isoformat()

    connection = get_connection()

    try:
        cursor = connection.cursor()

        cursor.execute("""
            INSERT INTO notes (title, content, created_at, updated_at)
            VALUES (?, ?, ?, ?)
        """, (title, content, now, now))

        note_id = cursor.lastrowid
        connection.commit()

        return get_note(note_id)

    finally:
        connection.close()


def list_notes():
    """Return all notes, newest first."""
    connection = get_connection()

    try:
        connection.row_factory = sqlite3.Row
        cursor = connection.cursor()

        cursor.execute("""
            SELECT id, title, content, created_at, updated_at
            FROM notes
            ORDER BY created_at DESC, id DESC
        """)

        rows = cursor.fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


def get_note(note_id):
    """Return a note by ID, or None if it does not exist."""
    connection = get_connection()

    try:
        connection.row_factory = sqlite3.Row
        cursor = connection.cursor()

        cursor.execute("""
            SELECT id, title, content, created_at, updated_at
            FROM notes
            WHERE id = ?
        """, (note_id,))

        row = cursor.fetchone()

        return dict(row) if row else None

    finally:
        connection.close()
