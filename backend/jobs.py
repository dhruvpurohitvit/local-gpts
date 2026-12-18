"""
A job queue for the GPU.

Why it exists
-------------
The laptop has one GPU. If two requests load two different models at once,
Ollama swaps weights in and out of VRAM and both requests crawl (or the second
one runs out of memory). Requests from a phone also need to survive the phone
locking its screen or losing signal mid-answer.

So every request becomes a *job*:

* It is written to SQLite first, so it survives a closed browser tab.
* A fixed number of workers (default 1, i.e. one GPU) run jobs. The order is
  fair rather than first-come: the owner's own jobs ("host" lane) go first,
  then guests take turns, so one friend sending twenty questions cannot make
  everyone else wait behind all twenty.
* Before each job the queue asks a gate (backend/gpu_guard.py) whether the GPU
  may start now, so a hot laptop gets time to cool down.
* While a job runs, each step of the agent ("Searching your documents",
  "Running the code in the sandbox", ...) is recorded as an event that the
  phone can stream or poll and pick up again after reconnecting.
* On restart, a job that was running is marked failed with a clear reason,
  and queued jobs are put back in the queue.

The handler that actually runs a job is injected, which keeps this module free
of model code and lets the tests use a fake handler.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

TERMINAL_STATUSES = {"done", "error", "cancelled"}

# handler(job: dict, emit: Callable[[str, str], None]) -> dict (the result)
Handler = Callable[[dict, Callable[[str, str], None]], dict]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobCancelled(Exception):
    pass


@dataclass
class _Live:
    """In-memory view of a running or queued job, for fast event streaming."""

    events: list[dict]
    condition: threading.Condition


class JobQueue:
    def __init__(
        self,
        db_path: str,
        handler: Handler,
        workers: int = 1,
        max_queued_per_user: int = 20,
        gate: Callable[[], str | None] | None = None,
        blocked_lanes: Callable[[], set] | None = None,
        on_finished: Callable[[], None] | None = None,
        poll_seconds: float = 3.0,
    ):
        self.db_path = db_path
        self.handler = handler
        self.workers = max(1, workers)
        self.max_queued_per_user = max_queued_per_user
        self.gate = gate or (lambda: None)
        self.blocked_lanes = blocked_lanes or (lambda: set())
        self.on_finished = on_finished or (lambda: None)
        self.poll_seconds = poll_seconds
        self.hold_reason: str | None = None
        self._wake = threading.Condition()
        self._pick_lock = threading.Lock()
        self._stopping = False
        self._live: dict[str, _Live] = {}
        self._live_lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._init_db()

    # ------------------------------------------------------------------ storage

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def _init_db(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id       TEXT PRIMARY KEY,
                    user_id      TEXT NOT NULL,
                    session_id   TEXT NOT NULL,
                    status       TEXT NOT NULL,
                    prompt       TEXT NOT NULL,
                    params_json  TEXT NOT NULL,
                    file_name    TEXT,
                    stage        TEXT,
                    events_json  TEXT NOT NULL DEFAULT '[]',
                    result_json  TEXT,
                    error        TEXT,
                    created_at   TEXT NOT NULL,
                    started_at   TEXT,
                    finished_at  TEXT
                )
                """
            )
            connection.execute("CREATE INDEX IF NOT EXISTS jobs_user_created ON jobs(user_id, created_at)")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}
            if "lane" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN lane TEXT NOT NULL DEFAULT 'host'")
            connection.execute("CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at)")

    def _update(self, job_id: str, **fields: Any) -> None:
        columns = ", ".join(f"{name} = ?" for name in fields)
        with self._connect() as connection:
            connection.execute(f"UPDATE jobs SET {columns} WHERE job_id = ?", (*fields.values(), job_id))

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> dict:
        job = dict(row)
        job["params"] = json.loads(job.pop("params_json"))
        job["events"] = json.loads(job.pop("events_json") or "[]")
        job["result"] = json.loads(job.pop("result_json")) if job.get("result_json") else None
        return job

    # ---------------------------------------------------------------- lifecycle

    def start(self) -> None:
        """Recover after a restart, then start the workers."""
        with self._connect() as connection:
            connection.execute(
                "UPDATE jobs SET status = 'error', error = ?, finished_at = ? WHERE status = 'running'",
                ("The server restarted while this job was running. Please send it again.", _now()),
            )
            queued = [
                row["job_id"]
                for row in connection.execute("SELECT job_id FROM jobs WHERE status = 'queued' ORDER BY created_at")
            ]
        for job_id in queued:
            self._register_live(job_id)
        self._stopping = False
        for index in range(self.workers):
            thread = threading.Thread(target=self._worker, name=f"gpu-worker-{index}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self, timeout: float = 5) -> None:
        self._stopping = True
        self.notify()
        for thread in self._threads:
            thread.join(timeout)
        self._threads.clear()

    # ------------------------------------------------------------------- public

    def notify(self) -> None:
        """Wake the workers (new job, or sharing un-paused)."""
        with self._wake:
            self._wake.notify_all()

    def submit(
        self,
        user_id: str,
        session_id: str,
        prompt: str,
        params: dict,
        file_name: str | None = None,
        lane: str = "host",
    ) -> dict:
        with self._connect() as connection:
            (pending,) = connection.execute(
                "SELECT COUNT(*) FROM jobs WHERE user_id = ? AND status IN ('queued', 'running')", (user_id,)
            ).fetchone()
            if pending >= self.max_queued_per_user:
                raise OverflowError(f"You already have {pending} jobs waiting. Wait for some to finish.")
            job_id = uuid.uuid4().hex
            connection.execute(
                """
                INSERT INTO jobs (job_id, user_id, session_id, status, prompt, params_json, file_name, stage,
                                  created_at, lane)
                VALUES (?, ?, ?, 'queued', ?, ?, ?, 'Waiting for the GPU', ?, ?)
                """,
                (job_id, user_id, session_id, prompt, json.dumps(params), file_name, _now(), lane),
            )
        self._register_live(job_id)
        self.notify()
        return self.get(job_id, user_id)

    def get(self, job_id: str, user_id: str) -> dict | None:
        """Return the job only if it belongs to user_id."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM jobs WHERE job_id = ? AND user_id = ?", (job_id, user_id)
            ).fetchone()
        if not row:
            return None
        job = self._row_to_job(row)
        if job["status"] == "queued":
            job["position"] = self.position(job_id)
        return job

    def list(self, user_id: str, limit: int = 30) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM jobs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?", (user_id, limit)
            ).fetchall()
        jobs = [self._row_to_job(row) for row in rows]
        for job in jobs:
            job.pop("events", None)  # keep the list light; fetch one job for details
        return jobs

    def position(self, job_id: str) -> int:
        """1 = next to run. 0 = not waiting. Follows the same fair order as the workers."""
        order = [row["job_id"] for row in self._fair_order(include_blocked=True)]
        return order.index(job_id) + 1 if job_id in order else 0

    def overview(self) -> dict:
        """Queue state for the host dashboard (no prompts: those may be private)."""
        with self._connect() as connection:
            running = [
                {"job_id": row["job_id"], "user_id": row["user_id"], "stage": row["stage"], "started_at": row["started_at"]}
                for row in connection.execute("SELECT * FROM jobs WHERE status = 'running'")
            ]
        waiting = [
            {"job_id": row["job_id"], "user_id": row["user_id"], "lane": row["lane"], "created_at": row["created_at"]}
            for row in self._fair_order(include_blocked=True)
        ]
        return {"running": running, "waiting": waiting, "hold_reason": self.hold_reason}

    def _fair_order(self, include_blocked: bool = False) -> list[sqlite3.Row]:
        """
        Queued jobs in the order they will run:
        1. the host lane (owner and trusted members), oldest first;
        2. guests round-robin: whoever was served least recently goes next,
           and each guest's own jobs stay in the order they sent them.
        """
        blocked = set() if include_blocked else self.blocked_lanes()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT job_id, user_id, lane, created_at FROM jobs WHERE status = 'queued' ORDER BY created_at"
            ).fetchall()
            served = {
                row["user_id"]: row["last"]
                for row in connection.execute(
                    "SELECT user_id, MAX(started_at) AS last FROM jobs WHERE started_at IS NOT NULL GROUP BY user_id"
                )
            }
        rows = [row for row in rows if row["lane"] not in blocked]
        host = [row for row in rows if row["lane"] == "host"]
        per_guest: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            if row["lane"] != "host":
                per_guest.setdefault(row["user_id"], []).append(row)
        order = list(host)
        turn = 0
        # Sort key: never served first, then least recently served, then who asked first.
        last_turn = {user: (0, served.get(user) or "", jobs[0]["created_at"]) for user, jobs in per_guest.items()}
        while per_guest:
            user = min(per_guest, key=lambda name: last_turn[name])
            order.append(per_guest[user].pop(0))
            turn += 1
            last_turn[user] = (1, f"{turn:09d}", "")
            if not per_guest[user]:
                del per_guest[user]
        return order

    def cancel(self, job_id: str, user_id: str) -> bool:
        """Cancel a job that has not started. A running job cannot be interrupted safely."""
        with self._connect() as connection:
            changed = connection.execute(
                "UPDATE jobs SET status = 'cancelled', finished_at = ?, stage = 'Cancelled' "
                "WHERE job_id = ? AND user_id = ? AND status = 'queued'",
                (_now(), job_id, user_id),
            ).rowcount
        if changed:
            self._append_event(job_id, "cancelled", "Cancelled")
        return bool(changed)

    def wait(self, job_id: str, user_id: str, timeout: float | None = None) -> dict | None:
        """Block until the job finishes (used by the synchronous /chat endpoint)."""
        deadline = None if timeout is None else time.monotonic() + timeout
        for _ in self.follow(job_id, user_id, timeout=timeout):
            if deadline and time.monotonic() > deadline:
                break
        return self.get(job_id, user_id)

    def follow(self, job_id: str, user_id: str, after: int = 0, timeout: float | None = None) -> Iterator[dict]:
        """
        Yield the job's events in order, starting after index `after`, until the
        job finishes. A client that reconnects passes the last index it saw.
        """
        job = self.get(job_id, user_id)
        if job is None:
            return
        deadline = None if timeout is None else time.monotonic() + timeout
        index = after
        while True:
            with self._live_lock:
                live = self._live.get(job_id)
            if live is None:
                # Not live (finished earlier, or another process): replay from storage.
                job = self.get(job_id, user_id)
                for event in job["events"][index:]:
                    yield event
                return
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return
            with live.condition:
                if len(live.events) <= index:
                    if live.events and live.events[-1]["type"] in TERMINAL_STATUSES:
                        return
                    live.condition.wait(timeout=min(15, remaining) if remaining else 15)
                new_events = live.events[index:]
            if not new_events:
                # Heartbeat (sent outside the lock) so proxies and phones keep the connection open.
                yield {"type": "heartbeat", "index": index}
                continue
            for event in new_events:
                yield event
                index += 1
                if event["type"] in TERMINAL_STATUSES:
                    return

    # ----------------------------------------------------------------- internals

    def _register_live(self, job_id: str) -> None:
        with self._live_lock:
            if job_id not in self._live:
                self._live[job_id] = _Live(events=[], condition=threading.Condition())

    def _append_event(self, job_id: str, event_type: str, message: str, **extra: Any) -> None:
        with self._live_lock:
            live = self._live.get(job_id)
        with self._connect() as connection:
            row = connection.execute("SELECT events_json FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            events = json.loads(row["events_json"]) if row else []
            event = {"index": len(events), "type": event_type, "message": message, "at": _now(), **extra}
            events.append(event)
            connection.execute(
                "UPDATE jobs SET events_json = ?, stage = ? WHERE job_id = ?",
                (json.dumps(events), message, job_id),
            )
        if live is not None:
            with live.condition:
                live.events.append(event)
                live.condition.notify_all()
            if event_type in TERMINAL_STATUSES:
                # Keep finished jobs live briefly so followers can drain them.
                threading.Timer(60, self._drop_live, args=(job_id,)).start()

    def _drop_live(self, job_id: str) -> None:
        with self._live_lock:
            self._live.pop(job_id, None)

    def _worker(self) -> None:
        while not self._stopping:
            job_id = self._claim_next()
            if job_id is None:
                with self._wake:
                    if not self._stopping:
                        self._wake.wait(timeout=self.poll_seconds)
                continue
            try:
                self._run(job_id)
            finally:
                try:
                    self.on_finished()
                except Exception:
                    pass

    def _claim_next(self) -> str | None:
        """Pick the next job fairly and mark it running, or return None to wait."""
        with self._pick_lock:
            reason = self.gate()
            self.hold_reason = reason
            if reason:
                return None
            for row in self._fair_order():
                with self._connect() as connection:
                    claimed = connection.execute(
                        "UPDATE jobs SET status = 'running', started_at = ? WHERE job_id = ? AND status = 'queued'",
                        (_now(), row["job_id"]),
                    ).rowcount
                if claimed:
                    return row["job_id"]
            return None

    def _run(self, job_id: str) -> None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not row or row["status"] != "running":
            return
        job = self._row_to_job(row)
        self._append_event(job_id, "started", "Started on the GPU")

        def emit(event_type: str, message: str) -> None:
            self._append_event(job_id, event_type, message)

        try:
            result = self.handler(job, emit)
        except Exception as error:  # the handler failed: record it, keep the worker alive
            self._update(job_id, status="error", error=str(error)[:2000], finished_at=_now())
            self._append_event(job_id, "error", f"Failed: {str(error)[:300]}")
            return
        self._update(job_id, status="done", result_json=json.dumps(result, default=str), finished_at=_now())
        self._append_event(job_id, "done", "Done")


def default_workers() -> int:
    return int(os.getenv("SOVEREIGN_GPU_WORKERS", "1"))
