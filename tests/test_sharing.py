"""Sharing the GPU with friends: invites, guest limits, privacy, fair queue, GPU heat."""

import threading

import pytest
from fastapi.testclient import TestClient

from backend import api, auth
from backend.gpu_guard import GpuGuard
from backend.jobs import JobQueue
from backend.sharing import Sharing
from conftest import TEST_PASSWORD, TEST_USER


# --------------------------------------------------------------------- fixtures

@pytest.fixture(autouse=True)
def clean_sharing_state(monkeypatch):
    monkeypatch.setattr(auth, "_failed_logins", {})
    api.sharing.update_settings(sharing_paused=False, privacy_mode="private", guest_default_daily_limit=40)
    yield
    api.sharing.update_settings(sharing_paused=False, privacy_mode="private")


@pytest.fixture
def fake_agent(monkeypatch):
    seen = []

    def handler(job, emit):
        seen.append(job)
        emit("stage", "Thinking")
        return {"session_id": job["session_id"], "final_output": f"echo: {job['prompt']}"}

    monkeypatch.setattr(api.jobs, "handler", handler)
    return seen


@pytest.fixture
def host(fake_agent):
    with TestClient(api.app) as client:
        assert client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD}).status_code == 200
        yield client


_counter = iter(range(10_000))


def make_invite(host, **options):
    response = host.post("/admin/invites", json={"label": "Hostel friends", **options})
    assert response.status_code == 200, response.text
    return response.json()


def join(code, username=None, **extra):
    username = username or f"guest{next(_counter)}"
    client = TestClient(api.app)
    response = client.post("/auth/join", json={
        "code": code, "username": username, "name": username.title(), "password": "guest-pass-1",
        "accept_privacy": True, **extra,
    })
    return client, response, username


def send(client, prompt="hi", **files):
    return client.post("/jobs", data={"prompt": prompt}, files=files or None)


# ---------------------------------------------------------------------- invites

def test_first_account_is_the_owner(host):
    me = host.get("/auth/me").json()
    assert me["user"]["role"] == "owner"


def test_invite_link_lets_a_friend_join_as_guest(host):
    invite = make_invite(host, max_uses=2)
    assert invite["code"] and "#join=" in invite["url"] and "<svg" in invite["qr_svg"]

    preview = TestClient(api.app).get(f"/auth/invite/{invite['code']}")
    assert preview.status_code == 200
    assert preview.json()["privacy_mode"] == "private" and "cannot" not in preview.json()["privacy_text"].lower()

    guest, response, username = join(invite["code"].lower().replace("-", ""))  # forgiving about format
    assert response.status_code == 200, response.text
    assert response.json()["user"]["role"] == "guest"
    assert guest.get("/me/access").json()["role"] == "guest"


def test_invite_respects_max_uses_and_revoke(host):
    invite = make_invite(host, max_uses=1)
    _, first, _ = join(invite["code"])
    _, second, _ = join(invite["code"])
    assert first.status_code == 200 and second.status_code == 400

    other = make_invite(host)
    assert host.delete(f"/admin/invites/{other['invite_id']}").status_code == 200
    _, revoked, _ = join(other["code"])
    assert revoked.status_code == 400


def test_join_requires_privacy_acceptance(host):
    invite = make_invite(host)
    _, response, _ = join(invite["code"], accept_privacy=False)
    assert response.status_code == 422
    assert api.sharing.get_invite(invite["invite_id"])["uses"] == 0  # a refused join does not burn a use


def test_invite_codes_are_stored_hashed(host):
    invite = make_invite(host)
    listed = host.get("/admin/invites").json()["invites"]
    assert all("code" not in item and "code_hash" not in item for item in listed)
    assert any(item["code_hint"] == invite["code"][-4:] for item in listed)


def test_wrong_invite_codes_are_throttled(host):
    anonymous = TestClient(api.app)
    codes = [anonymous.get("/auth/invite/AAAA-BBBB-CCCC").status_code for _ in range(auth.MAX_FAILED_LOGINS + 1)]
    assert codes[:-1] == [404] * auth.MAX_FAILED_LOGINS and codes[-1] == 429


# ------------------------------------------------------------- guest boundaries

def test_guests_cannot_reach_host_controls(host):
    guest, _, _ = join(make_invite(host)["code"])
    for method, path in [
        ("get", "/admin/overview"), ("post", "/admin/invites"), ("patch", "/admin/settings"),
        ("post", "/models/pull"), ("get", "/system/gpu"), ("get", "/models/search?q=x"),
    ]:
        assert getattr(guest, method)(path).status_code == 403, path


def test_guest_daily_limit(host):
    guest, _, _ = join(make_invite(host, daily_limit=2)["code"])
    assert send(guest).status_code == 200
    assert send(guest).status_code == 200
    blocked = send(guest)
    assert blocked.status_code == 429 and "2 messages" in blocked.json()["detail"]


def test_guest_uploads_and_code_follow_the_invite(host, fake_agent):
    guest, _, _ = join(make_invite(host, allow_files=False, allow_code=False)["code"])
    refused = send(guest, file=("notes.txt", b"hello", "text/plain"))
    assert refused.status_code == 403
    job = send(guest, "run this python").json()
    api.jobs.wait(job["job_id"], job_user(guest), timeout=5)
    assert fake_agent[-1]["params"]["allow_code"] is False


def job_user(client):
    return client.get("/auth/me").json()["user"]["username"]


def test_disabling_a_guest_signs_them_out_everywhere(host):
    guest, _, username = join(make_invite(host)["code"])
    assert host.patch(f"/admin/members/{username}", json={"disabled": True}).status_code == 200
    assert guest.get("/me/access").status_code == 401
    login = TestClient(api.app).post("/auth/login", json={"username": username, "password": "guest-pass-1"})
    assert login.status_code == 403


def test_host_cannot_be_disabled_or_deleted(host):
    assert host.patch(f"/admin/members/{TEST_USER}", json={"disabled": True}).status_code == 400
    assert host.delete(f"/admin/members/{TEST_USER}").status_code == 400


def test_guest_can_delete_their_own_account(host):
    guest, _, username = join(make_invite(host)["code"])
    send(guest)
    assert guest.delete("/me").status_code == 200
    assert not api.db.user_exists(username)
    assert api.jobs.list(username) == []


# ---------------------------------------------------------------------- privacy

def test_private_mode_hides_guest_content_from_host(host):
    guest, _, username = join(make_invite(host)["code"])
    send(guest, "my secret question")
    assert host.get(f"/admin/members/{username}/sessions").status_code == 403
    overview = host.get("/admin/overview").json()
    assert "my secret question" not in str(overview)  # usage only, no prompts
    row = next(m for m in overview["members"] if m["username"] == username)
    assert row["used_today"] >= 1 and row["content_visible"] is False


def test_team_mode_needs_the_guests_fresh_consent(host):
    guest, _, username = join(make_invite(host)["code"])  # joined under private mode
    host.patch("/admin/settings", json={"privacy_mode": "team"})

    access = guest.get("/me/access").json()
    assert access["needs_consent"] and not access["can_send"]
    assert send(guest).status_code == 403
    assert host.get(f"/admin/members/{username}/sessions").status_code == 403  # not yet

    assert guest.post("/me/consent").json()["can_send"] is True
    assert host.get(f"/admin/members/{username}/sessions").status_code == 200


def test_pausing_sharing_stops_guests_not_the_host(host):
    guest, _, _ = join(make_invite(host)["code"])
    host.patch("/admin/settings", json={"sharing_paused": True})
    assert send(guest).status_code == 403
    assert send(host).status_code == 200


# ---------------------------------------------------------------- fair schedule

def test_fair_order_host_first_then_guests_take_turns(tmp_path):
    q = JobQueue(str(tmp_path / "jobs.db"), handler=lambda job, emit: {})
    for n in range(3):
        q.submit("greedy", "s", f"g{n}", {}, lane="guest")
    q.submit("polite", "s", "p0", {}, lane="guest")
    q.submit("owner", "s", "o0", {}, lane="host")
    order = [(row["user_id"]) for row in q._fair_order()]
    assert order == ["owner", "greedy", "polite", "greedy", "greedy"]


def test_paused_guest_lane_waits_until_resumed(tmp_path):
    paused = {"guest"}
    ran = []
    q = JobQueue(
        str(tmp_path / "jobs.db"),
        handler=lambda job, emit: ran.append(job["prompt"]) or {},
        blocked_lanes=lambda: paused,
        poll_seconds=0.05,
    )
    q.start()
    guest_job = q.submit("friend", "s", "guest", {}, lane="guest")
    host_job = q.submit("owner", "s", "host", {}, lane="host")
    q.wait(host_job["job_id"], "owner", timeout=5)
    assert ran == ["host"] and q.get(guest_job["job_id"], "friend")["status"] == "queued"
    paused.clear()
    q.notify()
    assert q.wait(guest_job["job_id"], "friend", timeout=5)["status"] == "done"
    q.stop()


def test_hot_gpu_holds_jobs_until_it_cools(tmp_path):
    temperature = {"now": 88.0}
    guard = GpuGuard(pause_at=83, resume_at=72, cooldown_seconds=0, read_temperature=lambda: temperature["now"])
    q = JobQueue(str(tmp_path / "jobs.db"), handler=lambda job, emit: {}, gate=guard.hold_reason, poll_seconds=0.05)
    q.start()
    job = q.submit("owner", "s", "x", {})
    threading.Event().wait(0.3)
    assert q.get(job["job_id"], "owner")["status"] == "queued"
    assert "cooling" in q.hold_reason
    temperature["now"] = 78  # below the pause point but above resume: still cooling (no flapping)
    threading.Event().wait(0.2)
    assert q.get(job["job_id"], "owner")["status"] == "queued"
    temperature["now"] = 70
    assert q.wait(job["job_id"], "owner", timeout=5)["status"] == "done"
    q.stop()


def test_cooldown_between_jobs():
    clock = {"t": 100.0}
    guard = GpuGuard(cooldown_seconds=2, read_temperature=lambda: None, clock=lambda: clock["t"])
    assert guard.hold_reason() is None
    guard.job_finished()
    assert guard.hold_reason() == "Short break between jobs"
    clock["t"] += 2.5
    assert guard.hold_reason() is None


def test_legacy_accounts_get_roles(tmp_path):
    import sqlite3

    path = str(tmp_path / "legacy.db")
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE users (username TEXT PRIMARY KEY, name TEXT, created_at TEXT)")
        connection.execute("INSERT INTO users VALUES ('first', 'F', '2026-01-01'), ('second', 'S', '2026-02-01')")
    sharing = Sharing(path)
    assert sharing.member("second")["role"] == "member"
    assert sharing.member("first")["role"] == "owner"
