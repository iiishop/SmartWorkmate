from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from filelock import FileLock, Timeout

from smartworkmate.worktree import task_key

from .models import TaskRecord


class TaskConflict(ValueError):
    pass


class TaskNotFound(LookupError):
    pass


def atomic_write(path: Path, content: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, prefix=".swm-", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            file.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class TaskStore:
    def __init__(self, root: Path):
        self.root = root
        self.locks = root / "locks"
        self.proofs = root / "proofs"
        self.database = root / "tasks.sqlite3"
        for path in (root, self.locks, self.proofs, self.database):
            if path.resolve() != path:
                raise ValueError("SmartWorkmate state must stay inside repository metadata")
        self.locks.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.proofs.mkdir(exist_ok=True, mode=0o700)
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    data TEXT NOT NULL
                );
            """)

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.database, timeout=15)) as conn, conn:
            yield conn

    @contextmanager
    def locked(self, task_id: str):
        lock = FileLock(str(self.locks / f"{task_key(task_id)}.lock"), timeout=0)
        try:
            with lock:
                yield
        except Timeout as exc:
            raise TaskConflict("Another operation is already running for this task") from exc

    def signing_key(self) -> bytes:
        path = self.root / "signing.key"
        with FileLock(str(self.locks / "signing-key.lock"), timeout=15):
            if path.is_symlink():
                raise ValueError("Invalid SmartWorkmate signing key path")
            if not path.exists():
                atomic_write(path, os.urandom(32))
            secret = path.read_bytes()
        if len(secret) != 32:
            raise ValueError("The repository signing key is invalid")
        return secret

    def read(self, task_id: str) -> TaskRecord:
        task_key(task_id)
        with self._connect() as conn:
            row = conn.execute("SELECT data FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise TaskNotFound(f"No task named {task_id}")
        return TaskRecord.model_validate_json(row[0])

    def tasks(self) -> list[TaskRecord]:
        with self._connect() as conn:
            rows = conn.execute("SELECT data FROM tasks").fetchall()
        return sorted(
            (TaskRecord.model_validate_json(data) for (data,) in rows),
            key=lambda record: (record.created_at, record.task_id), reverse=True,
        )

    def save(self, record: TaskRecord, *events: dict, create: bool = False) -> None:
        try:
            with self._connect() as conn:
                if create:
                    conn.execute("INSERT INTO tasks VALUES (?, ?)",
                                 (record.task_id, record.model_dump_json()))
                else:
                    conn.execute("UPDATE tasks SET data = ? WHERE task_id = ?",
                                 (record.model_dump_json(), record.task_id))
                for event in events:
                    conn.execute("INSERT INTO events (data) VALUES (?)",
                                 (json.dumps(event, ensure_ascii=False),))
                if events:
                    conn.execute(
                        "DELETE FROM events WHERE seq <= (SELECT MAX(seq) - 2000 FROM events)",
                    )
        except sqlite3.IntegrityError as exc:
            if create:
                raise TaskConflict(f"Task {record.task_id} already exists") from exc
            raise

    def latest_event(self) -> int:
        with self._connect() as conn:
            return conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]

    def events_after(self, after: int) -> list[tuple[int, dict]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT seq, data FROM events WHERE seq > ? ORDER BY seq LIMIT 128",
                (after,),
            ).fetchall()
        return [(seq, json.loads(data)) for seq, data in rows]
