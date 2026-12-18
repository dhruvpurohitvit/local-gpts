"""
Sovereign AI Workbench API.

One process serves both the API and the built web app, so a phone on the same
Wi-Fi (or the same Tailscale network) opens a single address and gets the full
app. Every model request goes through the GPU job queue (backend/jobs.py).
"""

import json
import os
import secrets
import shutil
import subprocess
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend import model_config, pairing
from backend.gpu_guard import GpuGuard
from backend.sharing import PRIVACY_TEXT, Sharing, normalise_code
from backend.auth import (
    SESSION_COOKIE,
    authenticate,
    check_login_allowed,
    create_session,
    current_user,
    delete_session,
    describe_device,
    hash_password,
    needs_setup,
    record_login_result,
    register_user,
    signup_open,
    token_hash,
    user_settings,
    validate_new_account,
    verify_password,
)
from backend.db import DEFAULT_DB_PATH, db
from backend.hf_hub import hf_manager
from backend.jobs import JobQueue, default_workers
from backend.logger import log
from backend.model_manager import model_manager
from backend.network_sentry import check_airgap_status

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
WORKSPACE_DIR = os.path.join(PROJECT_ROOT, "workspace")
os.makedirs(WORKSPACE_DIR, exist_ok=True)
WEB_DIST = Path(PROJECT_ROOT) / "frontend-react" / "dist"
OLLAMA_COMMAND = shutil.which("ollama") or os.path.join(
    os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe"
)

# ----------------------------------------------------------------------------
# Upload limits. Phones upload full-resolution photos, so allow a generous
# size, but refuse anything that is not a file type the agent can use.
# ----------------------------------------------------------------------------
MAX_UPLOAD_MB = int(os.getenv("SOVEREIGN_MAX_UPLOAD_MB", "25"))
ALLOWED_UPLOAD_EXTENSIONS = {
    ".pdf", ".txt", ".md", ".csv", ".json",
    ".png", ".jpg", ".jpeg", ".webp", ".heic", ".bmp", ".gif",
    ".py", ".js", ".java", ".cpp", ".c", ".html", ".css", ".sql", ".sh",
    ".docx", ".pptx", ".xlsx",
}
RAG_EXTENSIONS = {".pdf", ".txt", ".md"}

# Paths that do not need a signed-in user. Everything under PROTECTED_PREFIXES
# needs one; anything else is the static web app.
PUBLIC_API_PATHS = {
    "/api/health", "/auth/login", "/auth/signup", "/auth/me", "/auth/status", "/auth/pair",
    "/auth/join", "/auth/invite",
}
PROTECTED_PREFIXES = (
    "/auth", "/users", "/sessions", "/chat", "/jobs", "/pair", "/models", "/system",
    "/projects", "/sentry", "/history", "/artifacts", "/download", "/admin", "/me",
)
# Only the owner may use these: they change the laptop itself.
OWNER_ONLY_PREFIXES = ("/admin",)
# Guests may not manage models or look at the machine.
NOT_FOR_GUESTS_PREFIXES = (
    "/models/pull", "/models/download", "/models/load", "/models/search", "/models/files",
    "/models/downloaded", "/system", "/sentry",
)
if os.getenv("SOVEREIGN_EXPOSE_DOCS", "false").lower() == "true":
    PUBLIC_API_PATHS |= {"/docs", "/openapi.json", "/redoc"}

COOKIE_SECURE = os.getenv("AUTH_COOKIE_SECURE", "false").lower() == "true"

# Set by sovereign.py so its tray icon can show status and pause guests. The
# token, not the client address, is the check: with Tailscale Funnel every
# outside request also arrives from 127.0.0.1.
CONTROL_TOKEN = os.getenv("SOVEREIGN_CONTROL_TOKEN", "")

# The Android app, so friends can download it straight from the host.
ANDROID_APK = Path(PROJECT_ROOT) / "downloads" / "Sovereign-AI.apk"


# ----------------------------------------------------------------------------
# The job handler: runs one request on the GPU and reports each step.
# ----------------------------------------------------------------------------

_agent = None


def get_agent():
    """Import the agent lazily so the API starts fast and tests need no models."""
    global _agent
    if _agent is None:
        from backend.agent import SovereignAgent

        _agent = SovereignAgent()
    return _agent


def run_agent_job(job: dict, emit) -> dict:
    params = job["params"]
    session_id = job["session_id"]
    file_path = params.get("file_path")

    if file_path and params.get("allow_files", True) is False:
        file_path = None
    if file_path and os.path.splitext(file_path)[1].lower() in RAG_EXTENSIONS:
        emit("stage", "Reading your document")
        try:
            from backend.rag_engine import ingest_document

            chunks = ingest_document(file_path, owner=job["user_id"], session_id=session_id)
            emit("stage", f"Indexed your document ({chunks} sections)")
        except Exception as error:  # the chat can still go on without RAG
            log.error(f"RAG ingestion failed for job {job['job_id']}: {error}")
            emit("warning", "Could not index the document; answering without it")

    agent = get_agent()
    labels = agent.STAGE_LABELS
    last_label = None
    state = {}
    for node_name, state in agent.stream_run(
        prompt=job["prompt"],
        session_id=session_id,
        file_path=file_path,
        config={
            "model_id": params.get("model_id", "auto"),
            "temperature": params.get("temperature", 0.0),
            "num_ctx": params.get("num_ctx", 8192),
            "system_prompt": params.get("system_prompt", ""),
            "allow_code": params.get("allow_code", True),
        },
    ):
        label = labels.get(node_name)
        if node_name == "router" and state.get("selected_model"):
            label = f"Using {state['selected_model']}"
        if label and label != last_label:
            emit("stage", label)
            last_label = label

    artifacts = db.get_session_artifacts(session_id)
    return {
        "session_id": session_id,
        "final_output": state.get("final_output"),
        "selected_model": state.get("selected_model"),
        "generated_code": state.get("generated_code"),
        "tool_result": state.get("tool_result"),
        "error_count": state.get("error_count"),
        "uploaded_file": params.get("file_name"),
        "artifacts": [_public_artifact(artifact) for artifact in artifacts],
        "artifact_count": len(artifacts),
    }


def _public_artifact(artifact: dict) -> dict:
    """Never send absolute server paths to the browser."""
    return {key: value for key, value in artifact.items() if key != "file_path"}


sharing = Sharing(DEFAULT_DB_PATH)
gpu_guard = GpuGuard()
jobs = JobQueue(
    DEFAULT_DB_PATH,
    handler=run_agent_job,
    workers=default_workers(),
    gate=gpu_guard.hold_reason,
    blocked_lanes=sharing.paused_lanes,
    on_finished=gpu_guard.job_finished,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    jobs.start()
    log.info(f"Model tier: {model_config.summary()}")
    yield
    jobs.stop()


app = FastAPI(title="Sovereign AI Workbench API", lifespan=lifespan, docs_url="/docs")

# CORS only matters for the Vite dev server. In normal use the API and the app
# share one origin.
allowed_origins = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    ).split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type"],
)


class LoginRequest(BaseModel):
    username: str
    password: str


class SignupRequest(BaseModel):
    username: str
    name: str
    email: str
    password: str


class PairRequest(BaseModel):
    code: str


class JoinRequest(BaseModel):
    code: str
    username: str
    name: str
    password: str
    email: Optional[str] = ""
    accept_privacy: bool = False


class InviteCreate(BaseModel):
    label: str = ""
    expires_in_hours: float = 72
    max_uses: int = 5
    daily_limit: Optional[int] = None
    allow_files: bool = True
    allow_code: bool = False


class MemberUpdate(BaseModel):
    daily_limit: Optional[int] = None
    allow_files: Optional[bool] = None
    allow_code: Optional[bool] = None
    disabled: Optional[bool] = None


class ServerSettingsUpdate(BaseModel):
    sharing_paused: Optional[bool] = None
    privacy_mode: Optional[str] = None
    guest_default_daily_limit: Optional[int] = None


class SettingsUpdate(BaseModel):
    name: Optional[str] = None
    theme: Optional[str] = None
    default_model: Optional[str] = None
    default_temperature: Optional[float] = None
    default_num_ctx: Optional[int] = None
    default_system_prompt: Optional[str] = None
    default_landing_page: Optional[str] = None
    session_retention_days: Optional[int] = None


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


def _is_protected(path: str) -> bool:
    if path in PUBLIC_API_PATHS or path.startswith("/auth/invite/"):
        return False
    return any(path == prefix or path.startswith(prefix + "/") for prefix in PROTECTED_PREFIXES)


@app.middleware("http")
async def require_authentication(request: Request, call_next):
    path = request.url.path
    if request.method == "OPTIONS" or not _is_protected(path):
        if path in {"/docs", "/openapi.json", "/redoc"} and path not in PUBLIC_API_PATHS:
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        return await call_next(request)
    try:
        user = current_user(request.cookies.get(SESSION_COOKIE))
        member = sharing.member(user["username"])
        if member["disabled"]:
            raise HTTPException(status_code=403, detail="The host has turned off your access.")
        user["role"] = member["role"]
        if _matches(path, OWNER_ONLY_PREFIXES) and user["role"] != "owner":
            raise HTTPException(status_code=403, detail="Only the host can do this")
        if _matches(path, NOT_FOR_GUESTS_PREFIXES) and user["role"] == "guest":
            raise HTTPException(status_code=403, detail="Guests cannot manage the host's models or machine")
        request.state.user = user
    except HTTPException as error:
        origin = request.headers.get("origin")
        headers = {"Access-Control-Allow-Credentials": "true"}
        if origin in allowed_origins:
            headers["Access-Control-Allow-Origin"] = origin
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail}, headers=headers)
    return await call_next(request)


def _matches(path: str, prefixes: tuple) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    return response


def _session_response(payload: dict, raw_token: str) -> JSONResponse:
    response = JSONResponse(payload)
    response.set_cookie(
        SESSION_COOKIE,
        raw_token,
        max_age=7 * 24 * 60 * 60,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    return response


# ----------------------------------------------------------------------------
# Health and auth
# ----------------------------------------------------------------------------

@app.get("/api/health")
def health():
    return {"service": "Sovereign AI Workbench", "status": "RUNNING"}


@app.get("/auth/status")
def auth_status():
    """Lets the app show 'create the owner account' on a fresh install."""
    return {"needs_setup": needs_setup(), "signup_open": signup_open(), "invites": True}


@app.post("/auth/login")
def login(credentials: LoginRequest, request: Request):
    username = credentials.username.strip().lower()
    throttle_key = f"{request.client.host if request.client else '?'}:{username}"
    check_login_allowed(throttle_key)
    user = authenticate(username, credentials.password)
    record_login_result(throttle_key, success=bool(user))
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    member = sharing.member(username)
    if member["disabled"]:
        raise HTTPException(status_code=403, detail="The host has turned off your access.")
    user["role"] = member["role"]
    token = create_session(user["username"], describe_device(request.headers.get("user-agent")))
    return _session_response({"authenticated": True, "user": user}, token)


@app.post("/auth/signup")
def signup(credentials: SignupRequest, request: Request):
    first_account = needs_setup()
    try:
        user = register_user(credentials.username, credentials.name, credentials.email, credentials.password)
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    user["role"] = sharing.set_role(user["username"], "owner" if first_account else "member")["role"]
    token = create_session(user["username"], describe_device(request.headers.get("user-agent")))
    return _session_response({"authenticated": True, "user": user}, token)


@app.get("/auth/me")
def auth_me(request: Request):
    try:
        user = current_user(request.cookies.get(SESSION_COOKIE))
    except HTTPException:
        return {"authenticated": False, "user": None}
    member = sharing.member(user["username"])
    if member["disabled"]:
        return {"authenticated": False, "user": None, "detail": "The host has turned off your access."}
    db.touch_auth_session(token_hash(request.cookies[SESSION_COOKIE]))
    user["role"] = member["role"]
    return {"authenticated": True, "user": user}


@app.post("/auth/logout")
def logout(request: Request):
    delete_session(request.cookies.get(SESSION_COOKIE))
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@app.post("/pair/start")
def pair_start(request: Request):
    """Called by a signed-in device to show a QR code a phone can scan."""
    code, ttl = pairing.start_pairing(request.state.user["username"])
    url = f"{pairing.public_base_url(str(request.base_url))}/#pair={code}"
    return {"code": code, "url": url, "expires_in": ttl, "qr_svg": pairing.qr_svg(url)}


@app.post("/auth/pair")
def pair_redeem(body: PairRequest, request: Request):
    throttle_key = f"pair:{request.client.host if request.client else '?'}"
    check_login_allowed(throttle_key)
    username = pairing.redeem(body.code)
    record_login_result(throttle_key, success=bool(username))
    if not username:
        raise HTTPException(status_code=400, detail="This pairing code is invalid or has expired")
    user = current_user_from_name(username)
    token = create_session(username, describe_device(request.headers.get("user-agent")))
    return _session_response({"authenticated": True, "user": user}, token)


@app.get("/auth/invite/{code}")
def invite_preview(code: str, request: Request):
    """What someone with an invite link sees before creating an account."""
    throttle_key = f"join:{request.client.host if request.client else '?'}"
    check_login_allowed(throttle_key)
    invite = sharing.check_invite(code)
    record_login_result(throttle_key, success=bool(invite))
    if not invite:
        raise HTTPException(status_code=404, detail="This invite is not valid. It may have expired or been used up.")
    owner = next((m for m in sharing.list_members() if m["role"] == "owner"), None)
    mode = sharing.settings()["privacy_mode"]
    return {
        "host_name": (owner or {}).get("name") or "the host",
        "label": invite["label"],
        "daily_limit": invite["daily_limit"],
        "allow_files": invite["allow_files"],
        "allow_code": invite["allow_code"],
        "expires_at": invite["expires_at"],
        "privacy_mode": mode,
        "privacy_text": PRIVACY_TEXT[mode],
    }


@app.post("/auth/join")
def join_with_invite(body: JoinRequest, request: Request):
    """Create a guest account with an invite code from the host."""
    throttle_key = f"join:{request.client.host if request.client else '?'}"
    check_login_allowed(throttle_key)
    if not sharing.check_invite(body.code):
        record_login_result(throttle_key, success=False)
        raise HTTPException(status_code=400, detail="This invite is not valid. It may have expired or been used up.")
    if not body.accept_privacy:
        raise HTTPException(status_code=422, detail="Please accept the privacy notice to join")
    try:
        username, name, email = validate_new_account(
            body.username, body.name, body.email or "", body.password, email_required=False
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    invite = sharing.use_invite(body.code)  # counts the use atomically
    if not invite:
        raise HTTPException(status_code=400, detail="This invite was just used up or expired")
    record_login_result(throttle_key, success=True)
    db.create_user(username, name, email, hash_password(body.password))
    sharing.set_role(
        username,
        "guest",
        invite_id=invite["invite_id"],
        daily_limit=invite["daily_limit"],
        allow_files=invite["allow_files"],
        allow_code=invite["allow_code"],
        consented_mode=sharing.settings()["privacy_mode"],
        consented_at=datetime.now(timezone.utc).isoformat(),
    )
    log.info(f"Guest {username} joined with invite {invite['label']!r}")
    token = create_session(username, describe_device(request.headers.get("user-agent")))
    user = {"username": username, "name": name, "email": email, "role": "guest"}
    return _session_response({"authenticated": True, "user": user}, token)


# ----------------------------------------------------------------------------
# What the signed-in person may do (limits, privacy notice), and their data
# ----------------------------------------------------------------------------

@app.get("/me/access")
def my_access(request: Request):
    return sharing.access(request.state.user["username"])


@app.post("/me/consent")
def my_consent(request: Request):
    return sharing.record_consent(request.state.user["username"])


@app.delete("/me")
def delete_my_account(request: Request):
    """A guest can leave and take their data with them (chats, uploads, indexed documents)."""
    username = request.state.user["username"]
    if request.state.user["role"] == "owner":
        raise HTTPException(status_code=400, detail="The host account cannot delete itself here")
    _delete_account_everywhere(username)
    response = JSONResponse({"deleted": True})
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


def _delete_account_everywhere(username: str) -> None:
    removed = sharing.delete_account(username)
    for session_id in removed["session_ids"]:
        shutil.rmtree(_session_workspace(session_id), ignore_errors=True)
    try:
        from backend.rag_engine import delete_owner_documents

        delete_owner_documents(username)
    except Exception as error:
        log.error(f"Could not remove indexed documents for {username}: {error}")


def current_user_from_name(username: str) -> dict:
    stored = db.get_user(username) or {}
    return {"username": username, "name": stored.get("name") or username, "email": stored.get("email") or ""}


@app.get("/auth/devices")
def list_devices(request: Request):
    current_hash = token_hash(request.cookies.get(SESSION_COOKIE, ""))
    devices = []
    for session in db.list_auth_sessions(request.state.user["username"]):
        devices.append({
            "id": session["token_hash"][:16],
            "name": session.get("device_name") or "Unknown device",
            "created_at": session.get("created_at"),
            "last_seen_at": session.get("last_seen_at"),
            "current": session["token_hash"] == current_hash,
        })
    return {"devices": devices}


@app.delete("/auth/devices/{device_id}")
def revoke_device(device_id: str, request: Request):
    if not db.delete_auth_session_for_user(request.state.user["username"], device_id):
        raise HTTPException(status_code=404, detail="Device not found")
    return {"revoked": True}


# ----------------------------------------------------------------------------
# User settings
# ----------------------------------------------------------------------------

@app.get("/users/me/settings")
def get_user_settings(request: Request):
    return user_settings(request.state.user["username"])


@app.patch("/users/me/settings")
def update_user_settings(request: Request, changes: SettingsUpdate):
    values = changes.model_dump(exclude_none=True)
    if "theme" in values and values["theme"] not in {"dark", "light", "system"}:
        raise HTTPException(status_code=422, detail="Invalid theme")
    if "default_landing_page" in values and values["default_landing_page"] not in {"chat", "models", "projects", "status", "settings"}:
        raise HTTPException(status_code=422, detail="Invalid landing page")
    if "default_temperature" in values and not 0 <= values["default_temperature"] <= 2:
        raise HTTPException(status_code=422, detail="Temperature must be between 0 and 2")
    if "default_num_ctx" in values and not 2048 <= values["default_num_ctx"] <= 32768:
        raise HTTPException(status_code=422, detail="Context window is out of range")
    if "session_retention_days" in values and not 1 <= values["session_retention_days"] <= 3650:
        raise HTTPException(status_code=422, detail="Session retention must be between 1 and 3650 days")
    db.update_user_settings(request.state.user["username"], values)
    return user_settings(request.state.user["username"])


@app.post("/users/me/password")
def change_password(request: Request, change: PasswordChange):
    if len(change.new_password) < 8:
        raise HTTPException(status_code=422, detail="New password must be at least 8 characters")
    username = request.state.user["username"]
    if not verify_password(username, change.current_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    db.update_user_password(username, hash_password(change.new_password))
    return {"success": True}


# ----------------------------------------------------------------------------
# Sessions, jobs and chat
# ----------------------------------------------------------------------------

@app.get("/sessions")
def get_sessions(request: Request):
    return {"sessions": db.get_all_sessions(user_id=request.state.user["username"])}


@app.post("/sessions/new")
def create_new_session(request: Request):
    session_id = db.create_session(user_id=request.state.user["username"])
    os.makedirs(_session_workspace(session_id), exist_ok=True)
    return {"success": True, "session_id": session_id}


def _session_workspace(session_id: str) -> str:
    return os.path.abspath(os.path.join(WORKSPACE_DIR, f"session_{session_id}"))


def _resolve_session(session_id: Optional[str], username: str) -> str:
    if not session_id or session_id == "None":
        return db.create_session(user_id=username)
    if not db.session_exists(session_id):
        db.create_session_with_id(session_id, username)
    elif not db.session_belongs_to_user(session_id, username):
        raise HTTPException(status_code=403, detail="Session does not belong to the current user")
    return session_id


def _save_upload(upload: UploadFile, workspace: str) -> tuple[str, str]:
    """Save an upload inside the session workspace, enforcing type and size."""
    name = os.path.basename(upload.filename or "").strip()
    extension = os.path.splitext(name)[1].lower()
    if not name or extension not in ALLOWED_UPLOAD_EXTENSIONS:
        raise HTTPException(status_code=415, detail=f"File type {extension or '(none)'} is not supported")
    os.makedirs(workspace, exist_ok=True)
    path = os.path.join(workspace, name)
    limit = MAX_UPLOAD_MB * 1024 * 1024
    written = 0
    with open(path, "wb") as out:
        while chunk := upload.file.read(1024 * 1024):
            written += len(chunk)
            if written > limit:
                out.close()
                os.remove(path)
                raise HTTPException(status_code=413, detail=f"File is larger than {MAX_UPLOAD_MB} MB")
            out.write(chunk)
    return name, path


def _submit(request: Request, prompt, session_id, model_id, temperature, num_ctx, system_prompt, file) -> dict:
    if not prompt.strip() and not (file and file.filename):
        raise HTTPException(status_code=422, detail="Type a message or attach a file")
    username = request.state.user["username"]
    access = sharing.access(username)
    if not access["can_send"]:
        status_code = 429 if access["daily_limit"] is not None and access["used_today"] >= access["daily_limit"] else 403
        raise HTTPException(status_code=status_code, detail=access["blocked_reason"])
    if file and file.filename and not access["allow_files"]:
        raise HTTPException(status_code=403, detail="The host has not allowed file uploads for your account")
    session_id = _resolve_session(session_id, username)
    file_name = file_path = None
    if file and file.filename:
        file_name, file_path = _save_upload(file, _session_workspace(session_id))
    params = {
        "model_id": model_id,
        "temperature": max(0.0, min(2.0, temperature)),
        "num_ctx": max(2048, min(32768, num_ctx)),
        "system_prompt": system_prompt,
        "file_path": file_path,
        "file_name": file_name,
        "allow_files": access["allow_files"],
        "allow_code": access["allow_code"],
    }
    lane = "guest" if access["role"] == "guest" else "host"
    try:
        return jobs.submit(username, session_id, prompt or "Describe this file.", params, file_name, lane=lane)
    except OverflowError as error:
        raise HTTPException(status_code=429, detail=str(error)) from error


def _public_job(job: dict) -> dict:
    job = dict(job)
    job.get("params", {}).pop("file_path", None)
    job.pop("user_id", None)
    if job.get("status") == "queued" and jobs.hold_reason:
        job["stage"] = jobs.hold_reason
    elif job.get("status") == "queued" and job.get("lane") == "guest" and sharing.settings()["sharing_paused"]:
        job["stage"] = "The host paused sharing; your message will run when it resumes"
    return job


@app.post("/jobs")
def submit_job(
    request: Request,
    prompt: str = Form(""),
    session_id: Optional[str] = Form(None),
    model_id: str = Form("auto"),
    temperature: float = Form(0.0),
    num_ctx: int = Form(8192),
    system_prompt: str = Form(""),
    file: Optional[UploadFile] = File(None),
):
    """Queue a request for the GPU and return immediately. Follow it with /jobs/{id}/events."""
    job = _submit(request, prompt, session_id, model_id, temperature, num_ctx, system_prompt, file)
    return _public_job(job)


@app.get("/jobs")
def list_jobs(request: Request):
    return {"jobs": [_public_job(job) for job in jobs.list(request.state.user["username"])]}


@app.get("/jobs/{job_id}")
def get_job(job_id: str, request: Request):
    job = jobs.get(job_id, request.state.user["username"])
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return _public_job(job)


@app.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: Request):
    if not jobs.cancel(job_id, request.state.user["username"]):
        raise HTTPException(status_code=409, detail="Only a job that is still waiting can be cancelled")
    return {"cancelled": True}


@app.get("/jobs/{job_id}/events")
def job_events(job_id: str, request: Request, after: int = 0):
    """
    Server-sent events: one event per step, then a final 'done' or 'error'.
    A phone that lost signal reconnects with ?after=<last index> and misses nothing.
    """
    username = request.state.user["username"]
    if not jobs.get(job_id, username):
        raise HTTPException(status_code=404, detail="Job not found")

    def stream():
        for event in jobs.follow(job_id, username, after=after):
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/chat")
def chat_endpoint(
    request: Request,
    prompt: str = Form(""),
    session_id: Optional[str] = Form(None),
    model_id: str = Form("auto"),
    temperature: float = Form(0.0),
    num_ctx: int = Form(8192),
    system_prompt: str = Form(""),
    file: Optional[UploadFile] = File(None),
):
    """Synchronous chat for simple clients: queues a job and waits for it."""
    job = _submit(request, prompt, session_id, model_id, temperature, num_ctx, system_prompt, file)
    finished = jobs.wait(job["job_id"], request.state.user["username"], timeout=900)
    if not finished or finished["status"] != "done":
        detail = (finished or {}).get("error") or "The request did not finish in time"
        raise HTTPException(status_code=500, detail=detail)
    return {"success": True, "job_id": job["job_id"], **finished["result"]}


# ----------------------------------------------------------------------------
# Host dashboard (owner only; enforced by the middleware)
# ----------------------------------------------------------------------------

@app.get("/admin/overview")
def admin_overview():
    queue_state = jobs.overview()
    return {
        "settings": sharing.settings(),
        "privacy_text": PRIVACY_TEXT,
        "gpu": gpu_guard.status(),
        "queue": queue_state,
        "members": [
            {key: member.get(key) for key in (
                "username", "name", "role", "daily_limit", "allow_files", "allow_code", "disabled",
                "used_today", "used_total", "last_seen_at", "joined_at", "consented_mode",
            )} | {"content_visible": sharing.owner_can_read(member["username"])}
            for member in sharing.list_members()
        ],
        "invites": sharing.list_invites(),
    }


@app.patch("/admin/settings")
def admin_update_settings(changes: ServerSettingsUpdate):
    try:
        settings = sharing.update_settings(**changes.model_dump(exclude_none=True))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    jobs.notify()  # resuming sharing should start waiting guest jobs at once
    return settings


@app.get("/admin/invites")
def admin_list_invites():
    return {"invites": sharing.list_invites()}


@app.post("/admin/invites")
def admin_create_invite(body: InviteCreate, request: Request):
    try:
        invite = sharing.create_invite(created_by=request.state.user["username"], **body.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    url = f"{pairing.public_base_url(str(request.base_url))}/#join={invite['code']}"
    return {**invite, "url": url, "qr_svg": pairing.qr_svg(url)}


@app.delete("/admin/invites/{invite_id}")
def admin_revoke_invite(invite_id: str):
    if not sharing.revoke_invite(invite_id):
        raise HTTPException(status_code=404, detail="Invite not found")
    return {"revoked": True}


def _guest_or_404(username: str) -> dict:
    if not db.user_exists(username):
        raise HTTPException(status_code=404, detail="User not found")
    member = sharing.member(username)
    if member["role"] == "owner":
        raise HTTPException(status_code=400, detail="That is the host account")
    return member


@app.patch("/admin/members/{username}")
def admin_update_member(username: str, body: MemberUpdate):
    _guest_or_404(username)
    if body.daily_limit is not None and not 1 <= body.daily_limit <= 10000:
        raise HTTPException(status_code=422, detail="Daily limit must be between 1 and 10000")
    member = sharing.update_member(username, **body.model_dump(exclude_none=True))
    if body.disabled:
        sharing.end_sessions(username)  # signs them out on every device right away
    return member


@app.delete("/admin/members/{username}")
def admin_delete_member(username: str):
    _guest_or_404(username)
    _delete_account_everywhere(username)
    return {"deleted": True}


def _readable_guest(username: str) -> None:
    _guest_or_404(username)
    if not sharing.owner_can_read(username):
        raise HTTPException(
            status_code=403,
            detail="This guest's conversations are private. Switch to team mode; the guest must accept it.",
        )


@app.get("/admin/members/{username}/sessions")
def admin_member_sessions(username: str):
    _readable_guest(username)
    return {"sessions": db.get_all_sessions(user_id=username)}


@app.get("/admin/members/{username}/history/{session_id}")
def admin_member_history(username: str, session_id: str):
    _readable_guest(username)
    if not db.session_belongs_to_user(session_id, username):
        raise HTTPException(status_code=404, detail="Session not found")
    history = db.get_session_history(session_id)
    return {"session_id": session_id, "message_count": len(history), "history": history}


# ----------------------------------------------------------------------------
# Local control for the tray icon (sovereign.py), and the Android app download
# ----------------------------------------------------------------------------

class SharingSwitch(BaseModel):
    paused: bool


def _require_control_token(request: Request) -> None:
    supplied = request.headers.get("x-sovereign-control", "")
    if not CONTROL_TOKEN or not secrets.compare_digest(supplied.encode(), CONTROL_TOKEN.encode()):
        raise HTTPException(status_code=404, detail="Not Found")


@app.get("/local/status", include_in_schema=False)
def local_status(request: Request):
    _require_control_token(request)
    queue_state = jobs.overview()
    settings = sharing.settings()
    return {
        "running": len(queue_state["running"]),
        "waiting": len(queue_state["waiting"]),
        "hold_reason": queue_state["hold_reason"],
        "sharing_paused": settings["sharing_paused"],
        "privacy_mode": settings["privacy_mode"],
        "gpu": gpu_guard.status(),
    }


@app.post("/local/sharing", include_in_schema=False)
def local_sharing(body: SharingSwitch, request: Request):
    _require_control_token(request)
    settings = sharing.update_settings(sharing_paused=body.paused)
    jobs.notify()
    return settings


@app.get("/app/android", include_in_schema=False)
def android_app():
    if not ANDROID_APK.is_file():
        raise HTTPException(status_code=404, detail="The Android app is not included in this copy")
    return FileResponse(
        ANDROID_APK, filename="Sovereign-AI.apk", media_type="application/vnd.android.package-archive"
    )


@app.get("/app/info")
def app_info():
    """Lets the web app offer the Android download only when it exists."""
    return {"android_app": ANDROID_APK.is_file()}


# ----------------------------------------------------------------------------
# Models
# ----------------------------------------------------------------------------

@app.get("/models/list")
def list_models():
    return model_manager.list_available_models()


@app.get("/models/roles")
def model_roles():
    """Which model the router uses for general chat, code and images on this machine."""
    return model_config.summary()


@app.get("/models/search")
def search_models(q: str, hf_token: Optional[str] = None):
    clean_token = hf_token.strip() if hf_token and hf_token.strip() else None
    return hf_manager.search_models(q, token=clean_token)


@app.get("/models/files")
def model_files(repo_id: str, hf_token: Optional[str] = None):
    clean_token = hf_token.strip() if hf_token and hf_token.strip() else None
    return hf_manager.get_model_files(repo_id, token=clean_token)


@app.post("/models/download")
def download_model(repo_id: str = Form(...), filename: str = Form(...), hf_token: Optional[str] = Form(None)):
    clean_token = hf_token.strip() if hf_token and hf_token.strip() else None
    dl_id = hf_manager.start_download(repo_id, filename, token=clean_token)
    return {"download_id": dl_id}


@app.get("/models/download/progress/{dl_id}")
def download_progress(dl_id: str):
    return hf_manager.get_download_status(dl_id)


@app.get("/models/downloaded")
def list_downloaded_models():
    return hf_manager.list_local_downloaded_files()


@app.post("/models/pull")
def pull_model(model_name: str = Form(...)):
    try:
        result = subprocess.run(
            [OLLAMA_COMMAND, "pull", model_name], capture_output=True, text=True, timeout=900, check=False
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    if result.returncode != 0:
        raise HTTPException(status_code=502, detail=result.stderr or "Ollama pull failed")
    return {"success": True, "model_id": model_name, "output": result.stdout}


@app.post("/models/load")
def load_downloaded_model(filename: str = Form(...)):
    safe_filename = os.path.basename(filename)
    downloaded_dir = os.path.abspath(os.path.join(PROJECT_ROOT, "models", "downloads"))
    file_path = os.path.abspath(os.path.join(downloaded_dir, safe_filename))
    if os.path.commonpath([downloaded_dir, file_path]) != downloaded_dir or not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="Downloaded model file not found")

    model_tag = os.path.splitext(safe_filename)[0].lower().replace("_", "-").replace(".", "-")
    modelfile_path = os.path.join(downloaded_dir, f"Modelfile.{model_tag}")
    try:
        with open(modelfile_path, "w", encoding="utf-8") as modelfile:
            modelfile.write(f"FROM ./{safe_filename}\n")
        result = subprocess.run(
            [OLLAMA_COMMAND, "create", model_tag, "-f", os.path.basename(modelfile_path)],
            capture_output=True, text=True, cwd=downloaded_dir, timeout=180, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    finally:
        if os.path.exists(modelfile_path):
            os.remove(modelfile_path)
    if result.returncode != 0:
        raise HTTPException(status_code=502, detail=result.stderr or "Ollama model creation failed")
    return {"success": True, "model_id": model_tag, "output": result.stdout}


# ----------------------------------------------------------------------------
# System, projects, history, artifacts
# ----------------------------------------------------------------------------

@app.get("/system/gpu")
def gpu_status():
    try:
        import pynvml

        pynvml.nvmlInit()
        devices = []
        for index in range(pynvml.nvmlDeviceGetCount()):
            handle = pynvml.nvmlDeviceGetHandleByIndex(index)
            memory = pynvml.nvmlDeviceGetMemoryInfo(handle)
            name = pynvml.nvmlDeviceGetName(handle)
            if isinstance(name, bytes):
                name = name.decode("utf-8", errors="replace")
            devices.append({
                "index": index,
                "name": name,
                "used_bytes": memory.used,
                "total_bytes": memory.total,
                "usage_ratio": memory.used / memory.total if memory.total else 0,
            })
        return {"available": True, "devices": devices, "guard": gpu_guard.status()}
    except Exception as error:
        return {"available": False, "devices": [], "message": str(error)}


@app.get("/projects")
def list_projects(request: Request):
    return db.get_projects(user_id=request.state.user["username"])


@app.post("/projects")
def create_project(request: Request, name: str = Form(...), description: str = Form("")):
    p_id = db.create_project(name, description, request.state.user["username"])
    return {"project_id": p_id}


@app.get("/sentry/status")
def sentry_status():
    return check_airgap_status()


@app.get("/history/{session_id}")
def get_history(request: Request, session_id: str):
    if not db.session_exists(session_id) or not db.session_belongs_to_user(session_id, request.state.user["username"]):
        raise HTTPException(status_code=404, detail="Session not found")
    history = db.get_session_history(session_id)
    return {"session_id": session_id, "message_count": len(history), "history": history}


@app.get("/artifacts/{session_id}")
def get_artifacts(request: Request, session_id: str):
    if not db.session_exists(session_id) or not db.session_belongs_to_user(session_id, request.state.user["username"]):
        raise HTTPException(status_code=404, detail="Session not found")
    artifacts = [_public_artifact(artifact) for artifact in db.get_session_artifacts(session_id)]
    return {"session_id": session_id, "artifact_count": len(artifacts), "artifacts": artifacts}


@app.get("/download/{session_id}/{file_name}")
def download_file(request: Request, session_id: str, file_name: str):
    if not db.session_belongs_to_user(session_id, request.state.user["username"]):
        raise HTTPException(status_code=404, detail="Artifact not found")
    safe_file_name = os.path.basename(file_name)
    session_workspace = _session_workspace(session_id)
    requested_file = os.path.abspath(os.path.join(session_workspace, safe_file_name))
    if os.path.commonpath([session_workspace, requested_file]) != session_workspace:
        raise HTTPException(status_code=403, detail="Invalid file path")
    artifact = next(
        (item for item in db.get_session_artifacts(session_id) if item["file_name"] == safe_file_name), None
    )
    if not artifact:
        raise HTTPException(status_code=404, detail="Artifact not registered")
    database_file_path = os.path.abspath(artifact["file_path"])
    if not os.path.exists(database_file_path):
        raise HTTPException(status_code=404, detail="Artifact file does not exist")
    if os.path.commonpath([session_workspace, database_file_path]) != session_workspace:
        raise HTTPException(status_code=403, detail="Invalid artifact location")
    return FileResponse(path=database_file_path, filename=safe_file_name, media_type="application/octet-stream")


# ----------------------------------------------------------------------------
# The web app (built with `npm run build` in frontend-react). Served last, so
# every API route above takes priority. Unknown paths fall back to index.html
# so client-side navigation and the /#pair=... link work.
# ----------------------------------------------------------------------------

if WEB_DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def web_app(path: str):
        candidate = (WEB_DIST / path).resolve()
        if path and candidate.is_file() and WEB_DIST.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(WEB_DIST / "index.html", headers={"Cache-Control": "no-cache"})
else:
    @app.get("/", include_in_schema=False)
    def web_app_missing():
        return JSONResponse({
            "service": "Sovereign AI Workbench API",
            "web_app": "not built: run `npm install && npm run build` in frontend-react",
        })
