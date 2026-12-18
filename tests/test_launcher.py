"""The one-command launcher and the endpoints its tray icon and the Android app use."""

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from backend import api

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sovereign  # noqa: E402


def test_tray_control_needs_the_secret_token(monkeypatch):
    monkeypatch.setattr(api, "CONTROL_TOKEN", "s3cret-token")
    with TestClient(api.app) as client:
        assert client.get("/local/status").status_code == 404
        assert client.get("/local/status", headers={"X-Sovereign-Control": "wrong"}).status_code == 404
        ok = client.get("/local/status", headers={"X-Sovereign-Control": "s3cret-token"})
        assert ok.status_code == 200 and "waiting" in ok.json()
        paused = client.post("/local/sharing", json={"paused": True}, headers={"X-Sovereign-Control": "s3cret-token"})
        assert paused.json()["sharing_paused"] is True
        client.post("/local/sharing", json={"paused": False}, headers={"X-Sovereign-Control": "s3cret-token"})


def test_tray_control_is_off_without_a_token(monkeypatch):
    monkeypatch.setattr(api, "CONTROL_TOKEN", "")
    with TestClient(api.app) as client:
        assert client.get("/local/status", headers={"X-Sovereign-Control": ""}).status_code == 404


def test_android_app_download(monkeypatch, tmp_path):
    apk = tmp_path / "Sovereign-AI.apk"
    with TestClient(api.app) as client:
        monkeypatch.setattr(api, "ANDROID_APK", apk)
        assert client.get("/app/info").json() == {"android_app": False}
        assert client.get("/app/android").status_code == 404
        apk.write_bytes(b"PK fake apk")
        assert client.get("/app/info").json() == {"android_app": True}
        response = client.get("/app/android")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/vnd.android.package-archive"


def test_web_build_stamp_changes_with_the_source(tmp_path, monkeypatch):
    web = tmp_path / "frontend-react"
    (web / "src").mkdir(parents=True)
    (web / "src" / "App.jsx").write_text("one")
    monkeypatch.setattr(sovereign, "ROOT", tmp_path)
    monkeypatch.setattr(sovereign, "WEB", web)
    first = sovereign.web_sources_hash()
    assert first == sovereign.web_sources_hash()
    (web / "src" / "App.jsx").write_text("two")
    assert sovereign.web_sources_hash() != first


def test_autostart_on_and_off(tmp_path, monkeypatch):
    target = tmp_path / "autostart" / "entry"
    monkeypatch.setattr(sovereign, "_autostart_file", lambda: target)
    sovereign.set_autostart(True)
    assert sovereign.autostart_enabled() and "sovereign.py" in target.read_text() and " run" in target.read_text()
    sovereign.set_autostart(False)
    assert not sovereign.autostart_enabled()


def test_port_in_use_detection():
    import socket

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        busy = server.getsockname()[1]
        assert sovereign.port_in_use(busy)
    assert not sovereign.port_in_use(busy)


def test_install_folder_check_is_quiet_outside_windows(monkeypatch):
    monkeypatch.setattr(sovereign, "IS_WIN", False)
    sovereign.check_install_folder()  # must not prompt or exit
