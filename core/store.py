"""Runs and their live events in SQLite, so the UI can follow a run and list past ones."""

import json
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from core.models import Counters, Language

Status = Literal["planning", "awaiting_approval", "running", "paused", "done", "failed"]


class Run(BaseModel):
    id: str
    topic: str
    language: Language
    status: Status
    created: float
    updated: float
    counters: Counters = Field(default_factory=Counters)
    message: str = ""


class Event(BaseModel):
    seq: int
    at: float
    node: str
    kind: str
    message: str
    data: dict[str, Any]


class RunStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, topic TEXT, language TEXT, "
                "status TEXT, created REAL, updated REAL, counters TEXT, message TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                "run_id TEXT, at REAL, node TEXT, kind TEXT, message TEXT, data TEXT)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS by_run ON events (run_id, seq)")

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, topic: str, language: Language) -> Run:
        now = time.time()
        run = Run(
            id=uuid.uuid4().hex[:12],
            topic=topic,
            language=language,
            status="planning",
            created=now,
            updated=now,
        )
        with self._db() as db:
            db.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (run.id, topic, language, run.status, now, now, run.counters.model_dump_json(), ""),
            )
        return run

    def update(
        self, run_id: str, status: Status, counters: Counters | None = None, message: str = ""
    ) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE runs SET status = ?, updated = ?, message = ?, "
                "counters = COALESCE(?, counters) WHERE id = ?",
                (
                    status,
                    time.time(),
                    message,
                    counters.model_dump_json() if counters else None,
                    run_id,
                ),
            )

    @staticmethod
    def _run(row: sqlite3.Row) -> Run:
        return Run(**{**dict(row), "counters": Counters.model_validate_json(row["counters"])})

    def get(self, run_id: str) -> Run | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return self._run(row) if row else None

    def all(self) -> list[Run]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM runs ORDER BY created DESC").fetchall()
        return [self._run(r) for r in rows]

    def add_event(
        self, run_id: str, node: str, kind: str, message: str, data: dict[str, Any]
    ) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO events (run_id, at, node, kind, message, data) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, time.time(), node, kind, message, json.dumps(data, ensure_ascii=False)),
            )

    def events(self, run_id: str, after: int = 0) -> list[Event]:
        with self._db() as db:
            rows = db.execute(
                "SELECT seq, at, node, kind, message, data FROM events "
                "WHERE run_id = ? AND seq > ? ORDER BY seq",
                (run_id, after),
            ).fetchall()
        return [Event(**{**dict(r), "data": json.loads(r["data"])}) for r in rows]
