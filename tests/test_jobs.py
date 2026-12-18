"""The GPU job queue: ordering, isolation between users, events, recovery."""

import threading
import time

import pytest

from backend.jobs import JobQueue


def make_queue(tmp_path, handler, **kwargs):
    q = JobQueue(str(tmp_path / "jobs.db"), handler=handler, **kwargs)
    q.start()
    return q


def test_job_runs_and_reports_stages(tmp_path):
    def handler(job, emit):
        emit("stage", "Thinking")
        emit("stage", "Saving")
        return {"final_output": f"echo: {job['prompt']}"}

    q = make_queue(tmp_path, handler)
    job = q.submit("alice", "s1", "hello", {})
    done = q.wait(job["job_id"], "alice", timeout=5)
    q.stop()

    assert done["status"] == "done"
    assert done["result"] == {"final_output": "echo: hello"}
    messages = [event["message"] for event in done["events"]]
    assert messages == ["Started on the GPU", "Thinking", "Saving", "Done"]


def test_one_worker_runs_jobs_one_at_a_time_in_order(tmp_path):
    running = []
    order = []
    lock = threading.Lock()

    def handler(job, emit):
        with lock:
            running.append(job["prompt"])
            assert len(running) == 1, "two jobs were on the GPU at once"
        time.sleep(0.05)
        with lock:
            order.append(job["prompt"])
            running.remove(job["prompt"])
        return {}

    q = make_queue(tmp_path, handler, workers=1)
    ids = [q.submit("alice", "s1", f"job{i}", {})["job_id"] for i in range(4)]
    for job_id in ids:
        q.wait(job_id, "alice", timeout=5)
    q.stop()
    assert order == ["job0", "job1", "job2", "job3"]


def test_users_cannot_see_each_others_jobs(tmp_path):
    q = make_queue(tmp_path, lambda job, emit: {})
    job = q.submit("alice", "s1", "private", {})
    q.wait(job["job_id"], "alice", timeout=5)
    q.stop()
    assert q.get(job["job_id"], "bob") is None
    assert q.list("bob") == []
    assert list(q.follow(job["job_id"], "bob")) == []
    assert q.cancel(job["job_id"], "bob") is False


def test_handler_error_is_recorded_and_worker_survives(tmp_path):
    def handler(job, emit):
        if job["prompt"] == "boom":
            raise RuntimeError("model crashed")
        return {"ok": True}

    q = make_queue(tmp_path, handler)
    bad = q.submit("alice", "s1", "boom", {})
    good = q.submit("alice", "s1", "fine", {})
    bad_done = q.wait(bad["job_id"], "alice", timeout=5)
    good_done = q.wait(good["job_id"], "alice", timeout=5)
    q.stop()
    assert bad_done["status"] == "error" and "model crashed" in bad_done["error"]
    assert good_done["status"] == "done"


def test_queued_job_can_be_cancelled_and_never_runs(tmp_path):
    release = threading.Event()
    ran = []

    def handler(job, emit):
        ran.append(job["prompt"])
        release.wait(5)
        return {}

    q = make_queue(tmp_path, handler)
    first = q.submit("alice", "s1", "first", {})
    second = q.submit("alice", "s1", "second", {})
    assert q.get(second["job_id"], "alice")["position"] >= 1
    assert q.cancel(second["job_id"], "alice") is True
    release.set()
    q.wait(first["job_id"], "alice", timeout=5)
    time.sleep(0.1)
    q.stop()
    assert ran == ["first"]
    assert q.get(second["job_id"], "alice")["status"] == "cancelled"


def test_reconnecting_client_resumes_from_last_event(tmp_path):
    def handler(job, emit):
        for step in range(3):
            emit("stage", f"step {step}")
        return {}

    q = make_queue(tmp_path, handler)
    job = q.submit("alice", "s1", "x", {})
    q.wait(job["job_id"], "alice", timeout=5)
    q.stop()
    resumed = [event["message"] for event in q.follow(job["job_id"], "alice", after=2)]
    assert resumed == ["step 1", "step 2", "Done"]


def test_restart_fails_running_jobs_and_requeues_waiting_ones(tmp_path):
    path = str(tmp_path / "jobs.db")
    first = JobQueue(path, handler=lambda job, emit: {})  # not started: jobs stay queued
    waiting = first.submit("alice", "s1", "waiting", {})
    interrupted = first.submit("alice", "s1", "interrupted", {})
    first._update(interrupted["job_id"], status="running")

    second = JobQueue(path, handler=lambda job, emit: {"recovered": True})
    second.start()
    done = second.wait(waiting["job_id"], "alice", timeout=5)
    second.stop()
    assert done["status"] == "done"
    lost = second.get(interrupted["job_id"], "alice")
    assert lost["status"] == "error" and "restarted" in lost["error"]


def test_per_user_queue_limit(tmp_path):
    q = JobQueue(str(tmp_path / "jobs.db"), handler=lambda job, emit: {}, max_queued_per_user=2)
    q.submit("alice", "s1", "a", {})
    q.submit("alice", "s1", "b", {})
    with pytest.raises(OverflowError):
        q.submit("alice", "s1", "c", {})
    q.submit("bob", "s2", "other user is unaffected", {})
