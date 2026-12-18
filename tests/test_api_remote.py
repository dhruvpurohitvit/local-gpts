"""API behaviour that matters when the workbench is reachable from a phone."""

import io
import time

import pytest
from fastapi.testclient import TestClient

from backend import api, auth
from backend.auth import hash_password
from backend.db import db
from conftest import TEST_PASSWORD, TEST_USER


@pytest.fixture
def fake_agent(monkeypatch):
    """Replace the model-backed handler so API tests need no GPU."""

    def handler(job, emit):
        emit("stage", "Thinking")
        return {"session_id": job["session_id"], "final_output": f"echo: {job['prompt']}",
                "uploaded_file": job["params"].get("file_name")}

    monkeypatch.setattr(api.jobs, "handler", handler)


@pytest.fixture
def client(fake_agent):
    with TestClient(api.app) as test_client:
        login = test_client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD})
        assert login.status_code == 200
        yield test_client


@pytest.fixture
def anonymous():
    with TestClient(api.app) as test_client:
        yield test_client


def test_api_requires_sign_in(anonymous):
    for method, path in [("get", "/jobs"), ("get", "/sessions"), ("post", "/pair/start"), ("get", "/auth/devices")]:
        assert getattr(anonymous, method)(path).status_code == 401, path


def test_api_docs_are_hidden_by_default(anonymous):
    assert anonymous.get("/openapi.json").status_code == 404


def test_signup_is_closed_once_an_owner_exists(anonymous):
    assert anonymous.get("/auth/status").json() == {"needs_setup": False, "signup_open": False, "invites": True}
    response = anonymous.post("/auth/signup", json={
        "username": "intruder", "name": "X", "email": "x@example.com", "password": "password123"})
    assert response.status_code == 403


def test_no_default_admin_account(anonymous):
    assert anonymous.post("/auth/login", json={"username": "admin", "password": "admin123"}).status_code == 401


def test_repeated_wrong_passwords_are_throttled(anonymous, monkeypatch):
    monkeypatch.setattr(auth, "_failed_logins", {})
    db.create_user("victim", "V", "v@example.com", hash_password("correct-horse-1"))
    codes = [anonymous.post("/auth/login", json={"username": "victim", "password": "wrong"}).status_code
             for _ in range(auth.MAX_FAILED_LOGINS + 1)]
    assert codes[:-1] == [401] * auth.MAX_FAILED_LOGINS and codes[-1] == 429
    # Even the right password is refused during the lockout.
    assert anonymous.post("/auth/login", json={"username": "victim", "password": "correct-horse-1"}).status_code == 429


def test_job_submit_and_stream_events(client):
    job = client.post("/jobs", data={"prompt": "hi"}).json()
    assert job["status"] in {"queued", "running", "done"}
    assert "user_id" not in job
    with client.stream("GET", f"/jobs/{job['job_id']}/events") as response:
        body = "".join(response.iter_text())
    assert '"Thinking"' in body and '"type": "done"' in body
    finished = client.get(f"/jobs/{job['job_id']}").json()
    assert finished["result"]["final_output"] == "echo: hi"


def test_sync_chat_still_works(client):
    response = client.post("/chat", data={"prompt": "hello"})
    assert response.status_code == 200
    assert response.json()["final_output"] == "echo: hello"


def test_photo_upload_from_phone(client):
    photo = io.BytesIO(b"\xff\xd8\xff fake jpeg bytes")
    job = client.post("/jobs", data={"prompt": "what is this?"},
                      files={"file": ("IMG_2041.jpg", photo, "image/jpeg")}).json()
    assert "file_path" not in job["params"], "server paths must not reach the browser"
    finished = client.get(f"/jobs/{job['job_id']}").json()
    for _ in range(50):
        if finished["status"] == "done":
            break
        time.sleep(0.05)
        finished = client.get(f"/jobs/{job['job_id']}").json()
    assert finished["result"]["uploaded_file"] == "IMG_2041.jpg"


def test_upload_type_and_size_limits(client, monkeypatch):
    bad = client.post("/jobs", data={"prompt": "x"}, files={"file": ("tool.exe", io.BytesIO(b"MZ"), "application/x-msdownload")})
    assert bad.status_code == 415
    monkeypatch.setattr(api, "MAX_UPLOAD_MB", 0)
    big = client.post("/jobs", data={"prompt": "x"}, files={"file": ("big.txt", io.BytesIO(b"a" * 10), "text/plain")})
    assert big.status_code == 413


def test_cannot_use_another_users_session(client):
    other_session = db.create_session(user_id="someone_else")
    response = client.post("/jobs", data={"prompt": "x", "session_id": other_session})
    assert response.status_code == 403


def test_pair_phone_with_qr_code(client):
    start = client.post("/pair/start").json()
    assert start["url"].endswith(f"/#pair={start['code']}")
    assert start["qr_svg"].lstrip().startswith("<svg")

    with TestClient(api.app) as phone:
        phone.headers["user-agent"] = "Mozilla/5.0 (Linux; Android 15; Pixel 9) Mobile Chrome/131.0"
        paired = phone.post("/auth/pair", json={"code": start["code"]})
        assert paired.status_code == 200 and paired.json()["user"]["username"] == TEST_USER
        assert phone.get("/jobs").status_code == 200
        # The code works only once.
        assert TestClient(api.app).post("/auth/pair", json={"code": start["code"]}).status_code == 400

        devices = client.get("/auth/devices").json()["devices"]
        phone_device = next(device for device in devices if device["name"] == "Android phone (Chrome)")
        assert client.delete(f"/auth/devices/{phone_device['id']}").status_code == 200
        assert phone.get("/jobs").status_code == 401, "a revoked phone must be signed out"


def test_model_roles_endpoint(client):
    roles = client.get("/models/roles").json()
    assert set(roles["models"]) == {"general", "coder", "vision"}
