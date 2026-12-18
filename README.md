# Sovereign AI Workbench

**Private AI that runs on your own GPU and that you can use from your phone.**

Chat, ask questions about your documents, photograph a page or a receipt and ask about it, generate and run code, and produce Word, PowerPoint or CSV files. Every model runs on your computer. No prompt, document or photo is sent to a cloud AI service.

Built as a team project for Smart India Hackathon 2026.

```
 Phone (browser or home-screen app)            Laptop / workstation
 ┌──────────────────────────┐   Wi-Fi or     ┌──────────────────────────────────────────────────┐
 │ type, or photo / file    │   Tailscale    │ FastAPI  ──►  GPU job queue  ──►  LangGraph agent │
 │ live progress            │ ─────────────► │  auth, pairing,  (one job at a     RAG (ChromaDB)  │
 │ answer + downloads       │ ◄───────────── │  upload limits    time on the GPU)  Ollama models  │
 └──────────────────────────┘  server-sent   │                                     Docker sandbox │
                                  events      └──────────────────────────────────────────────────┘
```

---

## The problem it solves

Teams that handle confidential data (banks, hospitals, legal and government teams) often cannot paste documents into cloud chatbots, because of policy, regulation or contracts. A local model avoids that, but a local setup usually breaks down in practice:

| Real-world problem | What the workbench does |
|---|---|
| Data must not leave the machine | All models run locally through Ollama. A network sentry reports outbound connections. |
| One user's documents must not reach another user's answers | Every document chunk is tagged with its owner, and retrieval filters on the owner. A missing owner returns nothing instead of everything. |
| Local GPUs are scarce; two big requests at once run out of VRAM | Requests go into a **GPU job queue** that runs one job at a time (configurable), shows your place in the line, and limits how many jobs one user can queue. |
| The GPU is in a laptop on a desk, but the question comes up on your phone | The laptop serves a **phone-friendly web app** on the local network. Pair the phone by **scanning a QR code**; take a photo and ask about it. |
| Phones lose signal and lock their screen mid-answer | Jobs are saved in SQLite and progress is streamed as events. A phone that reconnects resumes from the last step it saw, and the answer waits for you. |
| Generated code could be harmful | Code runs in a network-isolated Docker container. If it fails, the error goes back to the model, with at most 3 attempts. |
| Shipped default passwords get left on | There are no default accounts. The first visitor creates the owner account, and sign-up then closes. Repeated wrong passwords are locked out. |
| Different machines have different GPUs | Models are chosen by GPU memory tier and can be overridden per role. |

---

## Features

- **Chat with routing to the right model.** General questions, code and images each go to a model suited to them (see [Models](#models)).
- **Document Q&A (RAG).** Upload PDF, TXT or Markdown; it is chunked, embedded locally and searched for every question, only within your own documents.
- **Vision.** Photos, screenshots and scanned PDFs go to a vision model. On a phone, the **Camera** button opens the camera directly.
- **Code generation and execution** in a network-isolated Docker sandbox, with automatic error correction.
- **File generation.** Ask for a Word document, a PowerPoint deck or a CSV and download it.
- **Phone remote.** QR pairing, a mobile layout, live step-by-step progress, resume after reconnecting, a list of signed-in devices with remote sign-out, and installation to the home screen over HTTPS.
- **Share your GPU with friends.** Invite links with an expiry, a people limit and a daily message limit; guests take turns fairly behind your own jobs; one switch pauses all guests; jobs pause when the GPU runs hot. See [Share with friends](#share-with-friends).
- **Model hub.** Search Hugging Face, download GGUF files and load them into Ollama, or pull Ollama models by name.
- **Accounts and settings.** Per-user sessions, history, default model, temperature, context size and retention period.

---

## Quick start

### Windows: double-click

1. Download this repository: **Code → Download ZIP** (or a release zip, which already has the web app built), and unzip it.
2. Double-click **`Start Sovereign.bat`**.

### macOS / Linux

```bash
git clone <this repository> && cd <folder>
./start.sh
```

The first run sets up everything and tells you what it is doing:

| Step | What happens |
|---|---|
| 1 | Creates a private Python environment (`.venv`). Nothing is installed system-wide. |
| 2 | Installs the Python packages (a few minutes, once). |
| 3 | Builds the web app (offers to install Node.js if it is missing; release zips skip this step). |
| 4 | Installs and starts **Ollama**, which runs the models (offers to install it with winget / Homebrew / the official script). |
| 5 | Downloads the models that fit your GPU, chosen from its memory (several GB, once). |
| 6 | Downloads the small document-search model. |
| 7 | Checks for Docker. Without it, everything works except running code. |
| 8 | Asks whether friends on other networks should reach you. If yes, it sets up a free Tailscale Funnel address. |

Then it starts Sovereign **in the background** and opens it in its own window. On a fresh install you first **create the owner account** (there is no default password). Windows may ask whether to allow Python on your network; allow it for private networks so phones can connect.

Later runs start in seconds. A **tray icon** (menu bar on macOS) stays while it runs:

- **Open Sovereign AI**
- **Invite friends / host dashboard**
- **Pause guests**: your own messages keep running
- **Start when I sign in**: runs at login with no window
- **Open logs folder** · **Quit**

You can also use these commands: `python sovereign.py status`, `stop`, `setup`, `autostart on|off`, and options `--skip-models`, `--internet`, `--no-window`.

<details>
<summary>Manual setup (for development)</summary>

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m backend.setup_models                        # models for your GPU
python download_model.py                              # document-search model
cd frontend-react && npm install && npm run build && cd ..
python -m backend.serve                               # or: cd frontend-react && npm run dev
```
</details>

---

## Android app

The `android/` folder is a small native app. It is a full-screen window onto a host's Sovereign server, and it adds:

- a home-screen icon,
- the camera (full-size photos, kept private to the app),
- downloads of generated files,
- opening invite links shared from WhatsApp or other apps.

- **Get it:** every Sovereign server offers it at **`<server address>/app/android`**. The invite page shows a *Get the Android app* button on Android phones. It is also attached to each GitHub release.
- **Install:** Android asks you to allow installs from your browser once, because the app is not from the Play Store.
- **Connect:** paste the invite link, or long-press the link in WhatsApp → **Share** → **Sovereign AI**. The app remembers the server.
- **Build it yourself:** `cd android && ./gradlew assembleRelease` (JDK 17+ and the Android SDK). The APK is in `app/build/outputs/apk/release/`. Copy it to `downloads/Sovereign-AI.apk` to serve it. To sign with your own key, set `SOVEREIGN_KEYSTORE`, `SOVEREIGN_KEYSTORE_PASSWORD`, `SOVEREIGN_KEY_ALIAS` and `SOVEREIGN_KEY_PASSWORD`. Otherwise the debug key is used.

iPhones use the web app instead: open the invite link in Safari, then **Share → Add to Home Screen**.

---

## Use it from your phone

1. Make sure the phone and the computer are on the **same Wi-Fi**.
2. Start Sovereign (`Start Sovereign.bat` or `./start.sh`). It listens on the network and prints the phone address.
3. On the computer, open **Phone & devices → Show pairing QR code**.
4. Scan the code with the phone's camera. The phone is now signed in as you. No password typing.
5. In the chat, tap **📷 Camera**, take a photo and ask about it. The computer's GPU does the work; the phone shows each step and then the answer.

The pairing code works once and expires after 5 minutes. It travels in the URL fragment (`/#pair=…`), which browsers never send to servers or logs. You can sign out any device from **Phone & devices**.

### Away from home: Tailscale (recommended)

[Tailscale](https://tailscale.com) gives your devices a private network with HTTPS, without opening ports on your router:

```bash
tailscale serve --bg 8000                      # on the computer
export SOVEREIGN_PUBLIC_URL=https://<your-pc>.<tailnet>.ts.net
export AUTH_COOKIE_SECURE=true
python -m backend.serve
```

Over HTTPS the phone can **install the app to the home screen** (Chrome: ⋮ → *Add to Home screen*; Safari: Share → *Add to Home Screen*). It then opens full-screen like a normal app.

> Do not expose port 8000 directly to the internet. Use the same Wi-Fi or Tailscale.

---

## Share with friends

Your laptop becomes a small AI server for friends, classmates or a project group. They use it from their own phone or laptop, on any network, and your GPU does the work.

### 1. Give the server a public HTTPS address (free)

Friends are not on your Tailscale network, so use **Tailscale Funnel**. It publishes one port at a fixed `https://<your-pc>.<tailnet>.ts.net` address, with a real certificate. You don't need to open router ports or know your IP.

**Easiest:** run `python sovereign.py --internet` (or answer *yes* on first run). It installs Tailscale if needed, signs you in, turns Funnel on and uses that address everywhere. By hand:

```bash
# once: install Tailscale, sign in, and enable Funnel for your tailnet when it asks
tailscale funnel --bg 8000

export SOVEREIGN_PUBLIC_URL=https://<your-pc>.<tailnet>.ts.net
export AUTH_COOKIE_SECURE=true
python -m backend.serve
```

Stop sharing on the internet at any time with `tailscale funnel --bg off` (or `tailscale funnel reset`).

### 2. Invite people

Open **Host → Invite someone**. Set:

- a label (for example "Project group"),
- an expiry from 1 hour to 30 days,
- how many people may use the invite,
- their messages per day,
- whether they may upload photos and files, and whether they may run code.

You get a link and a QR code to send. The code is shown once and stored only as a hash. Invites can be revoked.

A friend opens the link, sees what they get and the privacy notice, picks a username and password, and is in. Their phone can install the app to the home screen like any other app.

### 3. Stay in control

| Control | What it does |
|---|---|
| **Pause guests** | Guests' messages wait (or are refused) while yours keep running. Use it when you need the GPU. |
| **Fair queue** | Your own messages go first. Guests then take turns, so one person sending 20 questions can't block everyone. |
| **Heat guard** | No new job starts above 83 °C. Jobs resume below 72 °C. Change these with `SOVEREIGN_GPU_PAUSE_C` / `SOVEREIGN_GPU_RESUME_C`, and add a pause between jobs with `SOVEREIGN_JOB_COOLDOWN_S`. |
| **Per-person limits** | Change a person's daily limit, block their uploads, turn them off (signs them out everywhere), or delete them with all their chats, files and indexed documents. |
| **Model and machine pages** | Only for you. Guests cannot pull models, load models, or see system pages. |

### Privacy: private mode and team mode

You pick one mode for the server, and every guest sees it before joining.

- **Private (default):** you see who used the server, how much, and when. You don't see what they wrote.
- **Team:** you can also read guests' conversations, for example in a project group where you help each other. When you switch to team mode, each guest must accept the new notice before they can send again. Chats from before they accept are not shown to you.

Guests can delete their own account and data at any time. Even in private mode, their messages are processed and stored on your laptop. Treat that data with care, and don't use team mode without telling people (the app makes sure they are told).

---

## Models

`backend/model_config.py` picks models by GPU memory. Run `python -m backend.setup_models` to pull them.

| Tier | GPU memory | General | Code | Vision |
|---|---|---|---|---|
| small | under 8 GB, or CPU | `qwen3:4b` | `qwen2.5-coder:3b` | `qwen2.5vl:3b` |
| medium | 8–12 GB (most gaming laptops) | `qwen3:8b` | `qwen2.5-coder:7b` | `qwen2.5vl:7b` |
| large | 16 GB+ | `qwen3:14b` | `qwen2.5-coder:14b` | `qwen2.5vl:7b` |

Override anything with environment variables:

```bash
SOVEREIGN_TIER=medium                     # skip auto-detection
SOVEREIGN_MODEL_GENERAL=llama3.1:8b       # replace one role
SOVEREIGN_MODEL_VISION=gemma3:12b
```

**Phone & devices** shows which tier and models are active. You can also choose a specific model per chat under **Model settings**.

---

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `SOVEREIGN_PUBLIC_URL` | (auto: LAN IP) | Address put in the pairing QR code, for example a Tailscale URL |
| `AUTH_COOKIE_SECURE` | `false` | Set `true` when served over HTTPS |
| `SOVEREIGN_ALLOW_SIGNUP` | `false` | Allow more accounts after the owner account exists |
| `SOVEREIGN_GPU_PAUSE_C` · `SOVEREIGN_GPU_RESUME_C` | `83` · `72` | Hold new jobs while the GPU is hot, until it cools to the resume point |
| `SOVEREIGN_JOB_COOLDOWN_S` | `0` | Seconds to wait between jobs (lets fans catch up) |
| `SOVEREIGN_GPU_WORKERS` | `1` | Jobs that may run on the GPU at the same time |
| `SOVEREIGN_MAX_UPLOAD_MB` | `25` | Largest upload accepted |
| `AUTH_MAX_FAILED_LOGINS` / `AUTH_LOCKOUT_SECONDS` | `5` / `300` | Lockout after repeated wrong passwords |
| `SOVEREIGN_DB_PATH` | `storage/app_state.db` | SQLite database for users, sessions and jobs |
| `SOVEREIGN_EXPOSE_DOCS` | `false` | Serve the OpenAPI docs at `/docs` |
| `VLLM_BASE_URL` | (unset) | Use a vLLM server instead of Ollama |

---

## API

All endpoints except health, sign-in and pairing need a signed-in session cookie.

| Endpoint | What it does |
|---|---|
| `POST /jobs` | Queue a message (optional file). Returns at once with a `job_id`. |
| `GET /jobs/{id}/events?after=N` | Server-sent events: one per step, then `done` or `error`. Reconnect with the last index seen. |
| `GET /jobs/{id}` · `GET /jobs` · `POST /jobs/{id}/cancel` | Result, recent jobs, cancel a job that has not started |
| `POST /chat` | Synchronous version for scripts: queues the job and waits |
| `POST /pair/start` · `POST /auth/pair` | Create a QR pairing code · redeem it on the phone |
| `GET /auth/devices` · `DELETE /auth/devices/{id}` | Signed-in devices · sign one out |
| `GET /models/roles` | Active GPU tier and model per role |
| `GET /auth/invite/{code}` · `POST /auth/join` | Preview an invite · create a guest account with it |
| `GET /me/access` · `POST /me/consent` · `DELETE /me` | Your limits and privacy notice · accept the notice · delete your account and data |
| `GET /admin/overview` | Host only: queue, GPU temperature, people, usage, invites |
| `POST /admin/invites` · `DELETE /admin/invites/{id}` | Host only: create · revoke an invite |
| `PATCH /admin/settings` | Host only: pause sharing, privacy mode, default daily limit |
| `PATCH /admin/members/{user}` · `DELETE /admin/members/{user}` | Host only: limits, uploads, code, turn off · delete with all data |
| `GET /admin/members/{user}/sessions` | Host only, team mode, guest has accepted: read a guest's chats |

Example from a script:

```bash
curl -b cookies.txt -F prompt="Summarise this" -F file=@report.pdf http://localhost:8000/jobs
curl -b cookies.txt -N http://localhost:8000/jobs/<job_id>/events
```

---

## Project layout

```
backend/
  api.py            HTTP API; also serves the built web app
  jobs.py           GPU job queue: SQLite-backed, ordered, resumable event stream
  pairing.py        one-time QR pairing codes for phones
  auth.py           accounts, sessions, login lockout, first-run setup
  model_config.py   model per role and GPU tier
  router.py         decides general / code / vision for a request
  agent.py          LangGraph agent: RAG → route → generate → sandbox → self-correct → save
  rag_engine.py     ChromaDB document search, scoped to the owner
  tools/            Docker sandbox, Word/PowerPoint/CSV generation
  sharing.py        roles, invite codes, guest limits, privacy modes
  gpu_guard.py      pauses new jobs while the GPU is hot
  serve.py          plain server start (sovereign.py is the friendly launcher)
  setup_models.py   pulls the models for this machine's tier
sovereign.py        one-command install + background run + tray icon
Start Sovereign.bat / start.sh   double-click / terminal entry points
frontend-react/     React app (mobile layout, PWA manifest, service worker)
android/            Android app (native WebView shell, camera, downloads, invite links)
downloads/          the built Android app, served at /app/android
tests/              unit and API tests that need no GPU or models
.github/workflows/  tests on every push; release zip + APK on a version tag
```

---

## Tests

```bash
pytest tests          # job queue, pairing, model selection, auth, uploads, API (no GPU needed)
```

The `test_*.py` files in the repository root are older integration checks. Some need Ollama, Docker and the embedding model.

---

## Security notes

- No default credentials. The first account is created in the browser on first start.
- Session tokens are random, stored only as SHA-256 hashes, sent as `HttpOnly`, `SameSite=Lax` cookies, and can be revoked per device.
- Wrong passwords and wrong pairing codes are rate-limited per client.
- Uploads are limited by type and size and stored per session. Server file paths are never returned to the browser.
- Document retrieval is filtered by owner.
- Guests come only from invites. Invite codes have 60 bits of randomness, are stored hashed, expire and have a use limit, and wrong codes are rate-limited. A guest account cannot reach host pages; this is checked on the server, not only hidden in the app.
- Generated code runs in Docker with networking disabled.
- API docs are off by default.
