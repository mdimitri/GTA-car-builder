"""SQLite storage. One short-lived connection per operation, so threads never share one."""
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS vehicle (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at REAL NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS photo (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicle(id),
    sha256 TEXT NOT NULL,           -- original bytes, never modified
    ext TEXT NOT NULL,
    work_sha256 TEXT NOT NULL,      -- rotated and colour-normalised PNG
    thumb_sha256 TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    filename TEXT,
    source_kind TEXT NOT NULL,      -- upload, folder, commons, openverse
    source_url TEXT,
    file_url TEXT,
    title TEXT,
    author TEXT,                    -- NULL means unknown and is shown as such
    licence TEXT,
    licence_url TEXT,
    warnings TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS cutout (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    photo_id INTEGER NOT NULL REFERENCES photo(id),
    sha256 TEXT NOT NULL,
    base_sha256 TEXT NOT NULL,      -- automatic result before manual edits
    rembg_model TEXT NOT NULL,
    fill_holes INTEGER NOT NULL,
    ops TEXT NOT NULL,              -- erase / restore strokes, in order
    warnings TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS job (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicle(id),
    photo_id INTEGER NOT NULL REFERENCES photo(id),
    cutout_id INTEGER NOT NULL REFERENCES cutout(id),
    params TEXT NOT NULL,
    state TEXT NOT NULL,            -- queued, running, succeeded, failed, cancelled
    attempts INTEGER NOT NULL DEFAULT 0,
    stage TEXT,
    progress INTEGER,
    error TEXT,
    error_class TEXT,               -- oom, crash, timeout, error, environment
    pid INTEGER,
    output_sha256 TEXT,
    manifest TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS model (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL REFERENCES vehicle(id),
    job_id INTEGER NOT NULL REFERENCES job(id),
    align TEXT NOT NULL,            -- sizes, orientation, which half was photographed
    wheels TEXT,
    info TEXT,                      -- what preparation measured, and the drawing view bounds
    created_at REAL NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS spec (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id INTEGER NOT NULL REFERENCES model(id),
    data TEXT NOT NULL,             -- one saved version of the drawn outlines; never changed
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS build (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id INTEGER NOT NULL REFERENCES model(id),
    spec_id INTEGER REFERENCES spec(id),
    options TEXT NOT NULL,
    report TEXT NOT NULL,
    output_sha256 TEXT NOT NULL,
    preview_sha256 TEXT NOT NULL,
    manifest TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""

# columns added after the first release; existing databases get them on start
ADDED_COLUMNS = (("job", "camera", "TEXT"), ("job", "score", "TEXT"), ("model", "settings", "TEXT"),
                 ("build", "heat_sha256", "TEXT"), ("cutout", "deleted", "INTEGER NOT NULL DEFAULT 0"))

JSON_COLUMNS = {"warnings", "ops", "params", "manifest", "align", "wheels", "info", "data", "options", "report",
                "camera", "score", "settings"}


class Database:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)
            for table, column, kind in ADDED_COLUMNS:
                if column not in {row["name"] for row in con.execute(f"PRAGMA table_info({table})")}:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            con.execute("PRAGMA user_version=3")

    @contextmanager
    def connect(self):
        con = sqlite3.connect(self.path, timeout=15)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    @staticmethod
    def _decode(row):
        item = dict(row)
        for key in JSON_COLUMNS & item.keys():
            if item[key] is not None:
                item[key] = json.loads(item[key])
        return item

    @staticmethod
    def _encode(values):
        return {k: json.dumps(v) if k in JSON_COLUMNS and v is not None else v for k, v in values.items()}

    def query(self, sql, args=()):
        with self.connect() as con:
            return [self._decode(r) for r in con.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        rows = self.query(sql, args)
        return rows[0] if rows else None

    def get(self, table, row_id):
        return self.one(f"SELECT * FROM {table} WHERE id=?", (row_id,))

    # table and column names below always come from this code base, never from a request
    def insert(self, table, **values):
        values.setdefault("created_at", time.time())
        values = self._encode(values)
        sql = f"INSERT INTO {table} ({','.join(values)}) VALUES ({','.join('?' * len(values))})"
        with self.connect() as con:
            return con.execute(sql, list(values.values())).lastrowid

    def update(self, table, row_id, where_state=None, **values):
        """Update one row; with where_state, only if the row is still in that state."""
        values = self._encode(values)
        sql = f"UPDATE {table} SET {','.join(k + '=?' for k in values)} WHERE id=?"
        args = [*values.values(), row_id]
        if where_state is not None:
            sql += " AND state=?"
            args.append(where_state)
        with self.connect() as con:
            return con.execute(sql, args).rowcount
