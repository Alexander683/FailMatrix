"""Local SQLite history, migrations, and queries."""

import os
import sqlite3
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
from typing import Any

from failmatrix.history.models import (
    FINGERPRINT_VERSION,
    AttemptRecord,
    HistoryError,
    Repository,
)

_APPLICATION_ID = 0x464D4853
_MIGRATIONS = ("001_initial.sql",)
_HISTORY_TABLES = {"repositories", "runs", "attempts", "jobs", "occurrences"}


def default_db() -> Path:
    if os.name == "nt":
        root = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return root / "failmatrix" / "history.sqlite3"


class SQLiteStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else default_db()

    @contextmanager
    def _connection(
        self,
        *,
        write: bool = False,
        initialize: bool = False,
        allow_empty: bool = False,
    ) -> Iterator[sqlite3.Connection]:
        db = None
        try:
            if initialize:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                try:
                    fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    pass
                else:
                    os.close(fd)
            uri = self.path.absolute().as_uri()
            db = sqlite3.connect(
                f"{uri}?mode={'rw' if write else 'ro'}",
                uri=True,
                timeout=5,
                isolation_level=None,
            )
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if write:
                db.execute("PRAGMA secure_delete = ON")
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("BEGIN")
            self._schema(db, initialize, allow_empty=allow_empty)
            yield db
            db.commit()
        except sqlite3.Error as error:
            if getattr(error, "sqlite_errorcode", 0) & 255 in {
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
            }:
                raise HistoryError("History database is busy. Retry shortly.") from None
            raise HistoryError("History database is unavailable or invalid.") from None
        except OSError:
            raise HistoryError(
                "History database or migration could not be opened."
            ) from None
        finally:
            if db is not None:
                db.close()

    @staticmethod
    def _schema(db: sqlite3.Connection, initialize: bool, *, allow_empty: bool) -> None:
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if app_id != _APPLICATION_ID:
            empty = (
                app_id == version == 0
                and db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
                is None
            )
            if empty and allow_empty and not initialize:
                return
            if not (initialize and empty):
                raise HistoryError("File is not a FailMatrix history database.")
            db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
        if version > len(_MIGRATIONS):
            raise HistoryError("History schema is newer than this FailMatrix version.")
        if version != len(_MIGRATIONS) and not initialize:
            raise HistoryError("Run history init to migrate the database.")
        for index in range(version, len(_MIGRATIONS)):
            sql = (
                files("failmatrix.history")
                .joinpath(_MIGRATIONS[index])
                .read_text(encoding="utf-8")
            )
            statement = ""
            for line in sql.splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if statement.strip():
                raise HistoryError(
                    "History migration contains an incomplete statement."
                )
            db.execute(f"PRAGMA user_version = {index + 1}")

    def initialize(self) -> None:
        with self._connection(write=True, initialize=True):
            pass

    def status(self) -> int | None:
        """Inspect existing history without initializing a missing or empty database."""
        if not self.path.exists():
            return None
        with self._connection(allow_empty=True) as db:
            version = int(db.execute("PRAGMA user_version").fetchone()[0])
            if version == 0:
                return None
            tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if not _HISTORY_TABLES.issubset(row[0] for row in tables):
                raise HistoryError("History database is missing required tables.")
            return version

    def save(self, repository: Repository, records: Iterable[AttemptRecord]) -> None:
        with self._connection(write=True, initialize=True) as db:
            db.execute(
                """INSERT INTO repositories(github_id, slug, visibility)
                VALUES (?, ?, ?)
                ON CONFLICT(github_id) DO UPDATE SET
                slug=excluded.slug, visibility=excluded.visibility""",
                (repository.github_id, repository.slug, repository.visibility),
            )
            repo_id = db.execute(
                "SELECT id FROM repositories WHERE github_id=?", (repository.github_id,)
            ).fetchone()[0]
            for attempt in records:
                self._save_attempt(db, repo_id, attempt)

    @staticmethod
    def _save_attempt(db: sqlite3.Connection, repo: int, record: AttemptRecord) -> None:
        db.execute(
            """INSERT INTO runs(repository_id, github_id, workflow_id, workflow_path,
                                branch, event, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(repository_id, github_id) DO UPDATE SET
            workflow_id=coalesce(runs.workflow_id, excluded.workflow_id),
            workflow_path=coalesce(runs.workflow_path, excluded.workflow_path),
            branch=coalesce(runs.branch, excluded.branch),
            event=coalesce(runs.event, excluded.event),
            created_at=coalesce(runs.created_at, excluded.created_at)""",
            (
                repo,
                record.run_id,
                record.workflow_id,
                record.workflow_path,
                record.branch,
                record.event,
                record.created_at,
            ),
        )
        run = db.execute(
            "SELECT id FROM runs WHERE repository_id=? AND github_id=?",
            (repo, record.run_id),
        ).fetchone()[0]
        db.execute(
            """INSERT INTO attempts(run_id, number, head_sha, referenced_workflows,
                                    status, conclusion, started_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, number) DO UPDATE SET
            head_sha=coalesce(attempts.head_sha, excluded.head_sha),
            referenced_workflows=coalesce(attempts.referenced_workflows,
                                          excluded.referenced_workflows),
            status=CASE WHEN attempts.status='completed' THEN attempts.status
                        ELSE coalesce(excluded.status, attempts.status) END,
            conclusion=coalesce(attempts.conclusion, excluded.conclusion),
            started_at=coalesce(attempts.started_at, excluded.started_at)""",
            (
                run,
                record.number,
                record.head_sha,
                record.referenced_workflows,
                record.status,
                record.conclusion,
                record.started_at,
            ),
        )
        attempt = db.execute(
            "SELECT id, head_sha FROM attempts WHERE run_id=? AND number=?",
            (run, record.number),
        ).fetchone()
        if record.head_sha and attempt["head_sha"] != record.head_sha:
            raise HistoryError("Conflicting commit for a stored workflow attempt.")
        for job in record.jobs:
            before = db.execute(
                "SELECT id, evidence_rank FROM jobs WHERE attempt_id=? AND github_id=?",
                (attempt["id"], job.github_id),
            ).fetchone()
            db.execute(
                """INSERT INTO jobs(attempt_id, github_id, started_at, name,
                    configuration, status, conclusion, log_status, log_scope,
                    evidence_rank) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(attempt_id, github_id) DO UPDATE SET
                started_at=coalesce(jobs.started_at, excluded.started_at),
                name=coalesce(jobs.name, excluded.name),
                configuration=coalesce(jobs.configuration, excluded.configuration),
                status=CASE WHEN jobs.status='completed' THEN jobs.status
                            ELSE coalesce(excluded.status, jobs.status) END,
                conclusion=coalesce(jobs.conclusion, excluded.conclusion),
                log_status=CASE WHEN excluded.evidence_rank > jobs.evidence_rank
                                THEN excluded.log_status ELSE jobs.log_status END,
                log_scope=CASE WHEN excluded.evidence_rank > jobs.evidence_rank
                               THEN excluded.log_scope ELSE jobs.log_scope END,
                evidence_rank=max(jobs.evidence_rank, excluded.evidence_rank)""",
                (
                    attempt["id"],
                    job.github_id,
                    job.started_at,
                    job.name,
                    job.configuration,
                    job.status,
                    job.conclusion,
                    job.log_status,
                    job.log_scope,
                    job.rank,
                ),
            )
            if not job.signatures:
                continue
            job_id = db.execute(
                "SELECT id FROM jobs WHERE attempt_id=? AND github_id=?",
                (attempt["id"], job.github_id),
            ).fetchone()[0]
            if before is not None and job.rank > before["evidence_rank"]:
                db.execute(
                    "DELETE FROM occurrences WHERE job_id=? AND fingerprint_version=?",
                    (job_id, FINGERPRINT_VERSION),
                )
            elif db.execute(
                "SELECT 1 FROM occurrences WHERE job_id=? AND fingerprint_version=?",
                (job_id, FINGERPRINT_VERSION),
            ).fetchone():
                continue
            db.executemany(
                """INSERT INTO occurrences(job_id, fingerprint_version, fingerprint,
                                           category) VALUES (?, ?, ?, ?)""",
                [
                    (job_id, FINGERPRINT_VERSION, digest, category)
                    for digest, category in job.signatures
                ],
            )

    def query(
        self,
        *,
        repo: str | None = None,
        category: str | None = None,
        since: int | None = None,
        until: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["1"]
        args: list[str | int] = []
        for column, op, value in (
            ("r.slug", "=", repo),
            ("o.category", "=", category),
            ("j.started_at", ">=", since),
            ("j.started_at", "<", until),
        ):
            if value is not None:
                clauses.append(f"{column} {op} ?")
                args.append(value)
        where = " AND ".join(clauses)
        with self._connection() as db:
            rows = db.execute(
                f"""SELECT r.github_id AS repository_id, r.slug AS repository,
                    o.fingerprint_version, o.fingerprint, o.category,
                    min(j.started_at) AS first_seen, max(j.started_at) AS last_seen,
                    count(*) AS occurrence_count, count(DISTINCT a.run_id) AS run_count
                FROM occurrences o JOIN jobs j ON j.id=o.job_id
                JOIN attempts a ON a.id=j.attempt_id JOIN runs n ON n.id=a.run_id
                JOIN repositories r ON r.id=n.repository_id
                WHERE {where}
                GROUP BY r.id, o.fingerprint_version, o.fingerprint, o.category
                ORDER BY last_seen DESC, repository, repository_id,
                         o.fingerprint_version, o.fingerprint, o.category""",
                args,
            )
            return [dict(row) for row in rows]

    def prune(self, before: int, *, dry_run: bool) -> dict[str, int]:
        # Keep undated observations and avoid deleting a parent with retained jobs.
        jobs = "started_at < ?"
        attempts = (
            "started_at < ? AND NOT EXISTS "
            "(SELECT 1 FROM jobs WHERE attempt_id=attempts.id "
            "AND (started_at IS NULL OR started_at >= ?))"
        )
        runs = (
            "created_at < ? AND NOT EXISTS (SELECT 1 FROM attempts "
            "WHERE run_id=runs.id AND (started_at IS NULL OR started_at >= ? "
            "OR EXISTS (SELECT 1 FROM jobs WHERE attempt_id=attempts.id "
            "AND (started_at IS NULL OR started_at >= ?))))"
        )
        outcomes = {}
        with self._connection(write=not dry_run) as db:
            for table, condition, params in (
                ("jobs", jobs, (before,)),
                ("attempts", attempts, (before, before)),
                ("runs", runs, (before, before, before)),
            ):
                outcomes[table] = int(
                    db.execute(
                        f"SELECT count(*) FROM {table} WHERE {condition}", params
                    ).fetchone()[0]
                )
                if not dry_run:
                    db.execute(f"DELETE FROM {table} WHERE {condition}", params)
        return outcomes

    def forget(self, repo: str) -> int:
        with self._connection(write=True) as db:
            rows = db.execute(
                "SELECT id FROM repositories WHERE slug=?", (repo,)
            ).fetchall()
            if len(rows) > 1:
                raise HistoryError("Repository name is ambiguous. Use --repo-id.")
            if not rows:
                return 0
            db.execute("DELETE FROM repositories WHERE id=?", (rows[0]["id"],))
            return 1

    def forget_id(self, github_id: int) -> int:
        with self._connection(write=True) as db:
            return db.execute(
                "DELETE FROM repositories WHERE github_id=?", (github_id,)
            ).rowcount
