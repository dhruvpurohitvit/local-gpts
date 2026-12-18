#!/usr/bin/env python3
"""
Sovereign AI: one command to install, start and control everything.

    Windows       double-click  "Start Sovereign.bat"
    macOS/Linux   ./start.sh    (or: python3 sovereign.py)

The first run creates a private Python environment, installs the packages,
builds the web app, installs and starts Ollama, and downloads the models that
fit your GPU. That takes a while, once. Later runs start in seconds.

Sovereign then keeps running in the background, with an icon in the system
tray (menu bar on a Mac): open the app, invite friends, pause guests, start
with the computer, or quit.

Other commands:

    python sovereign.py status            is it running, and at which addresses
    python sovereign.py stop              stop it
    python sovereign.py setup             install or update only, do not start
    python sovereign.py autostart on|off  start with the computer (no window)

Options: --skip-models  --no-window  --port 8000  --internet / --no-internet

This file uses only the Python standard library until it has created the
private environment (.venv), so it runs on a fresh Python install.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / ".sovereign"
LOGS = ROOT / "logs"
VENV = ROOT / ".venv"
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
VENV_PY = VENV / ("Scripts/python.exe" if IS_WIN else "bin/python")
VENV_PYW = VENV / "Scripts/pythonw.exe" if IS_WIN else VENV_PY
CONFIG_FILE = STATE / "config.json"
PID_FILE = STATE / "sovereign.pid"
TOKEN_FILE = STATE / "control-token"
WEB = ROOT / "frontend-react"
EMBEDDING_DIR = ROOT / "models" / "all-MiniLM-L6-v2"
APP_NAME = "Sovereign AI"
OLLAMA_URL = "http://127.0.0.1:11434"


# --------------------------------------------------------------------- output

def say(message: str = "") -> None:
    print(message, flush=True)


def step(number: int, title: str) -> None:
    say(f"\n[{number}/8] {title}")


def fail(message: str) -> None:
    say(f"\n  ✗ {message}")
    if IS_WIN and sys.stdin and sys.stdin.isatty():
        input("\nPress Enter to close.")
    sys.exit(1)


def interactive() -> bool:
    return bool(sys.stdin and sys.stdin.isatty())


def ask_yes(question: str, default: bool) -> bool:
    if not interactive():
        return default
    hint = "Y/n" if default else "y/N"
    answer = input(f"  {question} [{hint}] ").strip().lower()
    return default if not answer else answer.startswith("y")


def run(cmd: list[str], **kwargs) -> int:
    """Run a command, showing its output. Returns the exit code."""
    try:
        return subprocess.run(cmd, cwd=kwargs.pop("cwd", ROOT), check=False, **kwargs).returncode
    except FileNotFoundError:
        return 127


def quiet(cmd: list[str], timeout: float = 20) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None


# --------------------------------------------------------------------- config

def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_config(config: dict) -> None:
    STATE.mkdir(exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(config, indent=2))


def control_token() -> str:
    """A secret that lets the tray icon (and only it) pause guests or read status."""
    STATE.mkdir(exist_ok=True)
    if not TOKEN_FILE.exists():
        TOKEN_FILE.write_text(secrets.token_urlsafe(32))
        try:
            TOKEN_FILE.chmod(0o600)
        except OSError:
            pass
    return TOKEN_FILE.read_text().strip()


def files_hash(*paths: Path) -> str:
    digest = hashlib.sha256()
    for base in paths:
        files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())
        for path in files:
            digest.update(str(path.relative_to(ROOT)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


# ------------------------------------------------------------- 1. Python env

def ensure_python_env() -> None:
    """Create .venv on first run and continue this script inside it."""
    if sys.version_info < (3, 10):
        fail(f"Python 3.10 or newer is needed (this is {sys.version.split()[0]}). Get 3.12 from python.org.")
    if Path(sys.prefix).resolve() == VENV.resolve():
        return
    if not VENV_PY.exists():
        say(f"{APP_NAME}: first-time setup. This takes a while once; later starts take seconds.")
        check_install_folder()
        step(1, "Creating a private Python environment (.venv)")
        import venv

        try:
            venv.create(VENV, with_pip=True)
        except Exception as error:  # Debian/Ubuntu ship venv separately
            fail(f"Could not create .venv ({error}). On Ubuntu run: sudo apt install python3-venv")
    # Re-run this same command with the environment's Python.
    sys.exit(subprocess.call([str(VENV_PY), str(Path(__file__).resolve()), *sys.argv[1:]],
                             env=dict(os.environ, SOVEREIGN_REEXEC="1")))


def windows_long_paths_enabled() -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            return winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1
    except OSError:
        return False


def check_install_folder() -> None:
    """Catch the two folder problems that break installs on Windows, before they happen."""
    if not IS_WIN:
        return
    problems = []
    if "onedrive" in str(ROOT).lower():
        problems.append("This folder is inside OneDrive, which tries to sync thousands of package files.")
    # Some packages (PyTorch) contain very long file names; Windows refuses paths over 260
    # characters unless long paths are turned on.
    if len(str(ROOT)) > 45 and not windows_long_paths_enabled():
        problems.append(f"The folder path is long ({len(str(ROOT))} characters) and Windows long paths are off,")
        problems.append("so installing PyTorch may fail with 'No such file or directory'.")
    if problems:
        say("")
        for line in problems:
            say(f"  ! {line}")
        say("    Easiest fix: move this folder to C:\\Sovereign and start it from there.")
        if not ask_yes("Continue here anyway?", False):
            sys.exit(1)


def ensure_packages() -> None:
    step(2, "Python packages")
    requirements = ROOT / "requirements.txt"
    wanted = files_hash(requirements)
    marker = STATE / "requirements.sha256"
    if marker.exists() and marker.read_text() == wanted:
        say("  ✓ up to date")
        return
    say("  Installing (first time: a few minutes, about 1-3 GB)...")
    run([str(VENV_PY), "-m", "pip", "install", "--upgrade", "pip", "-q"])
    if run([str(VENV_PY), "-m", "pip", "install", "-r", str(requirements)]) != 0:
        fail("Installing packages failed. Check your internet connection and run this again.")
    STATE.mkdir(exist_ok=True)
    marker.write_text(wanted)
    say("  ✓ installed")


# ------------------------------------------------------------- 3. web app

def install_with_package_manager(windows_id: str, mac_formula: str, linux_hint: str, what: str) -> bool:
    if IS_WIN and shutil.which("winget"):
        if ask_yes(f"Install {what} now with winget?", True):
            return run(["winget", "install", "-e", "--id", windows_id,
                        "--accept-source-agreements", "--accept-package-agreements"]) == 0
    elif IS_MAC and shutil.which("brew"):
        if ask_yes(f"Install {what} now with Homebrew?", True):
            return run(["brew", "install", *mac_formula.split()]) == 0
    elif not IS_WIN and not IS_MAC and linux_hint:
        if ask_yes(f"Install {what} now? (runs: {linux_hint})", True):
            return run(["sh", "-c", linux_hint]) == 0
    return False


def find_npm() -> str | None:
    """npm on PATH, or where the Node.js installer puts it (a fresh install is not on PATH yet)."""
    found = shutil.which("npm")
    if found:
        return found
    if IS_WIN:
        for base in (os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
            candidate = Path(base or "") / "nodejs" / "npm.cmd"
            if base and candidate.exists():
                os.environ["PATH"] = f"{candidate.parent}{os.pathsep}{os.environ.get('PATH', '')}"
                return str(candidate)
    return None


def web_sources_hash() -> str:
    """Fingerprint of the web app's source; a release zip ships dist/ with this stamp."""
    sources = [WEB / "src", WEB / "public", WEB / "index.html", WEB / "package.json", WEB / "vite.config.js"]
    return files_hash(*[path for path in sources if path.exists()])


def ensure_web_app() -> None:
    step(3, "Web app")
    dist = WEB / "dist"
    wanted = web_sources_hash()
    stamp = dist / ".build-stamp"
    if stamp.exists() and stamp.read_text() == wanted and (dist / "index.html").exists():
        say("  ✓ up to date")
        return
    npm = find_npm()
    if not npm:
        if (dist / "index.html").exists():
            say("  ! Node.js is not installed, so using the web app that is already built.")
            return
        say("  Node.js is needed once, to build the web app.")
        install_with_package_manager("OpenJS.NodeJS.LTS", "node", "", "Node.js")
        npm = find_npm()
        if not npm:
            fail("Install Node.js LTS from https://nodejs.org, then start Sovereign again.")
    say("  Building (about a minute)...")
    if not (WEB / "node_modules").exists() and run([npm, "ci" if (WEB / "package-lock.json").exists() else "install", "--no-audit", "--no-fund"], cwd=WEB) != 0:
        fail("npm install failed. Check your internet connection and run this again.")
    if run([npm, "run", "build"], cwd=WEB) != 0:
        fail("Building the web app failed (see above).")
    stamp.write_text(wanted)
    say("  ✓ built")


# ------------------------------------------------------------- 4-6. models

def find_ollama() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    candidates = []
    if IS_WIN:
        candidates.append(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe")
    if IS_MAC:
        candidates += [Path("/Applications/Ollama.app/Contents/Resources/ollama"),
                       Path("/opt/homebrew/bin/ollama"), Path("/usr/local/bin/ollama")]
    return next((str(path) for path in candidates if path.exists()), None)


def ollama_running() -> bool:
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=2):
            return True
    except (urllib.error.URLError, OSError):
        return False


def start_ollama(ollama: str) -> bool:
    if ollama_running():
        return True
    LOGS.mkdir(exist_ok=True)
    log = open(LOGS / "ollama.log", "ab")
    detach(subprocess.Popen, [ollama, "serve"], stdout=log, stderr=subprocess.STDOUT)
    for _ in range(30):
        if ollama_running():
            return True
        time.sleep(1)
    return False


def ensure_ollama() -> str:
    step(4, "Ollama (runs the AI models on your GPU)")
    ollama = find_ollama()
    if not ollama:
        say("  Ollama is not installed.")
        install_with_package_manager("Ollama.Ollama", "ollama", "curl -fsSL https://ollama.com/install.sh | sh", "Ollama")
        ollama = find_ollama()
        if not ollama:
            fail("Install Ollama from https://ollama.com/download, then start Sovereign again.")
    if not start_ollama(ollama):
        fail("Ollama is installed but did not start. Open the Ollama app once, then try again.")
    say("  ✓ running")
    return ollama


def installed_models() -> set[str]:
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=5) as response:
            names = [model["name"] for model in json.load(response).get("models", [])]
    except (urllib.error.URLError, OSError, ValueError):
        return set()
    return {name if ":" in name else f"{name}:latest" for name in names}


def ensure_models(ollama: str, skip: bool) -> None:
    step(5, "AI models for your GPU")
    sys.path.insert(0, str(ROOT))
    from backend import model_config  # needs the packages from step 2

    info = model_config.summary()
    say(f"  GPU tier: {info['tier']} ({info['tier_note']})")
    have = installed_models()
    missing = [model for model in dict.fromkeys(info["models"].values())
               if (model if ":" in model else f"{model}:latest") not in have]
    if not missing:
        say("  ✓ " + ", ".join(info["models"].values()))
        return
    if skip:
        say("  ! Skipped (--skip-models). Missing: " + ", ".join(missing))
        return
    say("  Downloading " + ", ".join(missing) + " (several GB, once)...")
    for model in missing:
        if run([ollama, "pull", model]) != 0:
            fail(f"Downloading {model} failed. Check your internet connection and run this again.")
    say("  ✓ ready")


def ensure_embedding_model() -> None:
    step(6, "Document search model")
    if (EMBEDDING_DIR / "config.json").exists() or (EMBEDDING_DIR / "modules.json").exists():
        say("  ✓ ready")
        return
    if run([str(VENV_PY), "download_model.py"]) != 0:
        fail("Downloading the document search model failed. Check your internet connection.")
    say("  ✓ ready")


def check_sandbox() -> None:
    step(7, "Code sandbox (optional)")
    docker = shutil.which("docker")
    result = quiet([docker, "info"], timeout=15) if docker else None
    if result and result.returncode == 0:
        say("  ✓ Docker is running: the AI can run code in an isolated sandbox")
    else:
        say("  - Docker not running: chat, documents and photos work; running code is off.")
        say("    (Install Docker Desktop to turn it on.)")


# ------------------------------------------------------- 8. outside access

def find_tailscale() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    candidates = []
    if IS_WIN:
        candidates.append(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe")
    if IS_MAC:
        candidates.append(Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"))
    return next((str(path) for path in candidates if path.exists()), None)


def tailscale_status(tailscale: str) -> dict:
    result = quiet([tailscale, "status", "--json"])
    try:
        return json.loads(result.stdout) if result and result.stdout else {}
    except ValueError:
        return {}


def setup_internet(config: dict, port: int, wanted: bool | None) -> None:
    """Let friends on other networks connect, through Tailscale Funnel (free, HTTPS)."""
    step(8, "Access from other networks (friends on mobile data)")
    if wanted is None:
        wanted = config.get("internet")
    if wanted is None:
        say("  On the same Wi-Fi, phones can always connect. For friends on mobile data or other")
        say("  networks, Sovereign can use Tailscale Funnel (free) to get a fixed https:// address.")
        wanted = ask_yes("Set that up now?", False)
    config["internet"] = bool(wanted)
    if not wanted:
        config.pop("public_url", None)
        say("  - Same Wi-Fi only. Turn on later with:  python sovereign.py --internet")
        return
    tailscale = find_tailscale()
    if not tailscale:
        install_with_package_manager("tailscale.tailscale", "--cask tailscale",
                                     "curl -fsSL https://tailscale.com/install.sh | sh", "Tailscale")
        tailscale = find_tailscale()
        if not tailscale:
            say("  ! Install Tailscale from https://tailscale.com/download and run this again.")
            return
    status = tailscale_status(tailscale)
    if status.get("BackendState") != "Running":
        say("  Sign in to Tailscale (a browser window or link will appear)...")
        run([tailscale, "up"])
        status = tailscale_status(tailscale)
    dns_name = (status.get("Self") or {}).get("DNSName", "").rstrip(".")
    if not dns_name:
        say("  ! Tailscale is not signed in. Run this again after signing in.")
        return
    say("  Turning on Funnel. If it prints a link, open it once to allow Funnel for your account.")
    if run([tailscale, "funnel", "--bg", str(port)]) != 0:
        say("  ! Funnel did not start. Same Wi-Fi still works. Details: https://tailscale.com/kb/1223/funnel")
        return
    config["public_url"] = f"https://{dns_name}"
    say(f"  ✓ Friends can reach you at {config['public_url']}")


# ----------------------------------------------------------- running server

def detach(popen, cmd: list[str], **kwargs):
    """Start a process that keeps running after this window closes."""
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    kwargs.setdefault("cwd", ROOT)
    if IS_WIN:
        kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # detached, new group, no window
    else:
        kwargs["start_new_session"] = True
    return popen(cmd, **kwargs)


def health(port: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as response:
            data = json.load(response)
            return data if data.get("service") == "Sovereign AI Workbench" else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def control(port: int, path: str, body: dict | None = None) -> dict | None:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/local/{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Sovereign-Control": control_token(), "Content-Type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.load(response)
    except (urllib.error.URLError, OSError, ValueError):
        return None


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            return probe.getsockname()[0]
    except OSError:
        return None


def open_window(url: str) -> None:
    """Open the app in its own window (Edge/Chrome app mode), else the normal browser."""
    candidates: list[str] = []
    if IS_WIN:
        for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
            if base:
                candidates += [str(Path(base) / "Microsoft/Edge/Application/msedge.exe"),
                               str(Path(base) / "Google/Chrome/Application/chrome.exe")]
    elif IS_MAC:
        candidates += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                       "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    else:
        candidates += [shutil.which(name) or "" for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge")]
    for browser in candidates:
        if browser and Path(browser).exists():
            try:
                detach(subprocess.Popen, [browser, f"--app={url}", "--window-size=1280,860"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            except OSError:
                continue
    webbrowser.open(url)


def print_addresses(port: int, config: dict) -> None:
    say(f"\n  {APP_NAME} is running.")
    say(f"    On this computer   http://localhost:{port}")
    ip = lan_ip()
    if ip:
        say(f"    Phones on Wi-Fi    http://{ip}:{port}")
    if config.get("public_url"):
        say(f"    Anywhere           {config['public_url']}")
    say("    Android app        download it from the address above + /app/android")
    say("\n  Use the tray icon to open it, invite friends, pause guests or quit.")


def start_in_background(port: int, open_app: bool, config: dict) -> None:
    if not health(port):
        LOGS.mkdir(exist_ok=True)
        log = open(LOGS / "sovereign.log", "ab")
        python = VENV_PYW if VENV_PYW.exists() else VENV_PY
        detach(subprocess.Popen, [str(python), str(ROOT / "sovereign.py"), "run", "--port", str(port)],
               stdout=log, stderr=subprocess.STDOUT)
        for _ in range(90):
            if health(port):
                break
            time.sleep(1)
        else:
            fail(f"The server did not start. See {LOGS / 'server.log'}")
    print_addresses(port, config)
    if open_app:
        open_window(f"http://localhost:{port}")


# ------------------------------------------------- the background supervisor

def supervise(port: int) -> None:
    """Runs in the background: keeps the server and Ollama up, shows the tray icon."""
    STATE.mkdir(exist_ok=True)
    LOGS.mkdir(exist_ok=True)
    PID_FILE.write_text(str(os.getpid()))
    config = load_config()
    env = dict(os.environ, SOVEREIGN_CONTROL_TOKEN=control_token(), SOVEREIGN_PORT=str(port))
    if config.get("public_url"):
        env.update(SOVEREIGN_PUBLIC_URL=config["public_url"], AUTH_COOKIE_SECURE="true")

    ollama = find_ollama()
    if ollama:
        start_ollama(ollama)

    stopping = threading.Event()
    state = {"server": None, "status": {}}

    def start_server():
        log = open(LOGS / "server.log", "ab")
        flags = {"creationflags": 0x08000000} if IS_WIN else {}
        state["server"] = subprocess.Popen(
            [str(VENV_PY), "-m", "uvicorn", "backend.api:app", "--host", "0.0.0.0", "--port", str(port)],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **flags,
        )

    def watchdog():
        restarts: list[float] = []
        while not stopping.is_set():
            server = state["server"]
            if server is not None and server.poll() is not None and not stopping.is_set():
                restarts = [t for t in restarts if t > time.time() - 300] + [time.time()]
                if len(restarts) > 5:
                    stopping.set()  # crashing in a loop: give up rather than spin
                    break
                time.sleep(3)
                start_server()
            stopping.wait(2)

    def poll_status():
        while not stopping.is_set():
            state["status"] = control(port, "status") or {}
            update_tray_title()
            stopping.wait(10)

    tray = {"icon": None}

    def update_tray_title():
        icon, status = tray["icon"], state["status"]
        if not icon or not status:
            return
        parts = [APP_NAME]
        gpu = status.get("gpu") or {}
        if gpu.get("temperature_c") is not None:
            parts.append(f"{gpu['temperature_c']:.0f} °C" + (" cooling" if gpu.get("cooling") else ""))
        parts.append(f"{status.get('running', 0)} running, {status.get('waiting', 0)} waiting")
        if status.get("sharing_paused"):
            parts.append("guests paused")
        try:
            icon.title = " · ".join(parts)[:120]
        except Exception:
            pass

    def shutdown(*_):
        stopping.set()
        if tray["icon"]:
            try:
                tray["icon"].stop()
            except Exception:
                pass

    signal.signal(signal.SIGTERM, shutdown)
    if hasattr(signal, "SIGINT"):
        signal.signal(signal.SIGINT, shutdown)

    awake = KeepAwake()
    if config.get("keep_awake", True):
        awake.start()
    state["awake"] = awake

    start_server()
    threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=poll_status, daemon=True).start()

    icon = make_tray(port, state, shutdown)
    if icon is not None:
        tray["icon"] = icon
        icon.run()  # blocks until Quit
    else:
        while not stopping.is_set():  # no desktop tray (e.g. a headless server)
            stopping.wait(1)

    stopping.set()
    awake.stop()
    server = state["server"]
    if server and server.poll() is None:
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()
    PID_FILE.unlink(missing_ok=True)


def tray_image():
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, 62, 62), radius=14, fill=(184, 228, 118, 255))
    try:
        font = ImageFont.truetype("arialbd.ttf" if IS_WIN else "DejaVuSans-Bold.ttf", 40)
    except OSError:
        font = ImageFont.load_default()
    draw.text((32, 33), "S", fill=(16, 35, 31, 255), font=font, anchor="mm")
    return image


def make_tray(port: int, state: dict, shutdown):
    try:
        import pystray
    except Exception:  # no desktop session, or pystray not installed
        return None

    def paused(_item=None) -> bool:
        return bool(state["status"].get("sharing_paused"))

    def toggle_pause(icon, _item):
        control(port, "sharing", {"paused": not paused()})
        state["status"] = control(port, "status") or state["status"]
        icon.update_menu()

    def toggle_awake(icon, _item):
        awake = state["awake"]
        awake.stop() if awake.active else awake.start()
        config = load_config()
        config["keep_awake"] = awake.active
        save_config(config)
        icon.update_menu()

    def toggle_autostart(icon, _item):
        set_autostart(not autostart_enabled())
        icon.update_menu()

    menu = pystray.Menu(
        pystray.MenuItem(f"Open {APP_NAME}", lambda: open_window(f"http://localhost:{port}"), default=True),
        pystray.MenuItem("Invite friends / host dashboard", lambda: open_window(f"http://localhost:{port}/?page=host")),
        pystray.MenuItem("Pause guests", toggle_pause, checked=paused),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Keep laptop awake", toggle_awake, checked=lambda _item: state["awake"].active),
        pystray.MenuItem("Start when I sign in", toggle_autostart, checked=lambda _item: autostart_enabled()),
        pystray.MenuItem("Open logs folder", lambda: open_path(LOGS)),
        pystray.MenuItem(f"Quit {APP_NAME}", lambda: shutdown()),
    )
    try:
        return pystray.Icon("sovereign-ai", tray_image(), APP_NAME, menu)
    except Exception:
        return None


def open_path(path: Path) -> None:
    path.mkdir(exist_ok=True)
    if IS_WIN:
        os.startfile(path)  # noqa: S606 - opens Explorer on our own logs folder
    else:
        subprocess.Popen(["open" if IS_MAC else "xdg-open", str(path)])


# --------------------------------------------------------------- keep awake

class KeepAwake:
    """Stops the laptop going to sleep while Sovereign runs, so friends are not cut off.
    The screen can still turn off. Closing the lid follows the power settings."""

    def __init__(self):
        self._stop: threading.Event | None = None
        self._process: subprocess.Popen | None = None

    @property
    def active(self) -> bool:
        return self._stop is not None or self._process is not None

    def start(self) -> None:
        if self.active:
            return
        if IS_WIN:
            # The request lasts while the thread that made it is alive.
            self._stop = threading.Event()

            def hold(stop=self._stop):
                import ctypes

                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # continuous + system
                stop.wait()
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)

            threading.Thread(target=hold, daemon=True).start()
        elif IS_MAC and shutil.which("caffeinate"):
            self._process = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        elif shutil.which("systemd-inhibit"):
            self._process = subprocess.Popen(
                ["systemd-inhibit", "--what=idle:sleep", "--who=Sovereign AI", "--why=Serving AI requests",
                 "sleep", "infinity"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
            self._stop = None
        if self._process is not None:
            self._process.terminate()
            self._process = None


# ---------------------------------------------------------------- autostart

def _autostart_file() -> Path:
    if IS_WIN:
        return Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup" / "Sovereign AI.vbs"
    if IS_MAC:
        return Path.home() / "Library/LaunchAgents/io.github.dhruvpurohitvit.sovereign.plist"
    return Path.home() / ".config/autostart/sovereign-ai.desktop"


def autostart_enabled() -> bool:
    return _autostart_file().exists()


def set_autostart(enabled: bool) -> None:
    target = _autostart_file()
    if not enabled:
        target.unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    python = str(VENV_PYW if VENV_PYW.exists() else VENV_PY)
    script = str(ROOT / "sovereign.py")
    if IS_WIN:
        quote = lambda text: text.replace('"', '""')  # noqa: E731
        target.write_text(
            'Set shell = CreateObject("WScript.Shell")\r\n'
            f'shell.CurrentDirectory = "{quote(str(ROOT))}"\r\n'
            f'shell.Run """{quote(python)}"" ""{quote(script)}"" run", 0, False\r\n'
        )
    elif IS_MAC:
        target.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>io.github.dhruvpurohitvit.sovereign</string>
  <key>ProgramArguments</key><array><string>{python}</string><string>{script}</string><string>run</string></array>
  <key>WorkingDirectory</key><string>{ROOT}</string>
  <key>RunAtLoad</key><true/>
</dict></plist>
""")
    else:
        target.write_text(
            "[Desktop Entry]\nType=Application\nName=Sovereign AI\n"
            f'Exec="{python}" "{script}" run\nPath={ROOT}\nX-GNOME-Autostart-enabled=true\n'
        )


def create_desktop_shortcut() -> None:
    """Windows: a 'Sovereign AI' icon on the desktop that opens the app."""
    if not IS_WIN:
        return
    icon = STATE / "sovereign.ico"
    try:
        tray_image().save(icon, sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    except Exception:
        icon = None
    python = str(VENV_PYW if VENV_PYW.exists() else VENV_PY)
    ps = (
        "$d=[Environment]::GetFolderPath('Desktop');"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(\"$d\\Sovereign AI.lnk\");"
        f"$s.TargetPath='{python}';"
        f"$s.Arguments='\"{ROOT / 'sovereign.py'}\" open';"
        f"$s.WorkingDirectory='{ROOT}';"
        + (f"$s.IconLocation='{icon}';" if icon else "")
        + "$s.Save()"
    )
    quiet(["powershell", "-NoProfile", "-Command", ps])


# ---------------------------------------------------------------- commands

def stop() -> None:
    try:
        pid = int(PID_FILE.read_text())
    except (OSError, ValueError):
        say("Sovereign is not running (no process recorded).")
        return
    if IS_WIN:
        quiet(["taskkill", "/PID", str(pid), "/T", "/F"])
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    PID_FILE.unlink(missing_ok=True)
    say("Sovereign stopped.")


def status(port: int) -> None:
    if not health(port):
        say("Sovereign is not running. Start it with:  python sovereign.py")
        return
    print_addresses(port, load_config())
    info = control(port, "status") or {}
    if info:
        say(f"\n  Queue: {info.get('running', 0)} running, {info.get('waiting', 0)} waiting"
            f" · guests {'paused' if info.get('sharing_paused') else 'allowed'}"
            f" · privacy: {info.get('privacy_mode', '?')}")


def setup(args, config: dict) -> None:
    ensure_packages()
    ensure_web_app()
    ollama = ensure_ollama()
    ensure_models(ollama, args.skip_models)
    ensure_embedding_model()
    check_sandbox()
    setup_internet(config, args.port, args.internet)
    if not config.get("asked_shortcuts") and interactive():
        if IS_WIN and ask_yes("Add a 'Sovereign AI' icon to the desktop?", True):
            create_desktop_shortcut()
        if ask_yes("Start Sovereign automatically when you sign in to this computer?", False):
            set_autostart(True)
        config["asked_shortcuts"] = True
    save_config(config)


def main() -> None:
    parser = argparse.ArgumentParser(description="Install, start and control Sovereign AI")
    parser.add_argument("command", nargs="?", default="start",
                        choices=["start", "setup", "run", "open", "stop", "status", "autostart"])
    parser.add_argument("value", nargs="?", help="on/off for autostart")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--skip-models", action="store_true", help="do not download models now")
    parser.add_argument("--no-window", action="store_true", help="do not open the app window")
    parser.add_argument("--internet", dest="internet", action="store_true", default=None,
                        help="let friends on other networks connect (Tailscale Funnel)")
    parser.add_argument("--no-internet", dest="internet", action="store_false")
    args = parser.parse_args()

    config = load_config()
    port = args.port or config.get("port") or int(os.getenv("SOVEREIGN_PORT", "8000"))
    config["port"] = args.port = port

    if args.command in ("start", "open") and not health(port) and port_in_use(port):
        free = next((p for p in range(port + 1, port + 30) if not port_in_use(p)), None)
        if free is None:
            fail(f"Port {port} is used by another program. Start with:  python sovereign.py --port 8090")
        say(f"Port {port} is used by another program, so Sovereign will use port {free}.")
        config["port"] = args.port = port = free
        save_config(config)

    if args.command == "stop":
        return stop()
    if args.command == "status":
        return status(port)

    ensure_python_env()  # from here on we run inside .venv

    if args.command == "autostart":
        set_autostart(args.value != "off")
        return say(f"Start with the computer: {'on' if autostart_enabled() else 'off'}")
    if args.command == "run":
        return supervise(port)
    if args.command == "open":  # the desktop icon: start quietly if needed, then open
        return start_in_background(port, True, config)

    if not os.environ.get("SOVEREIGN_REEXEC"):
        say(f"{APP_NAME}: checking setup")
    say("\n[1/8] Python environment\n  ✓ ready")
    setup(args, config)
    if args.command == "setup":
        return say("\nSetup complete. Start with:  python sovereign.py")
    start_in_background(port, not args.no_window, config)
    if IS_WIN and interactive():
        say("\n  You can close this window; Sovereign keeps running in the tray.")
        time.sleep(4)


if __name__ == "__main__":
    main()
