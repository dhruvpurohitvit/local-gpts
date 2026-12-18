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
- **Model hub.** Search Hugging Face, download GGUF files and load them into Ollama, or pull Ollama models by name.
- **Accounts and settings.** Per-user sessions, history, default model, temperature, context size and retention period.

---

## Quick start

You need Python 3.10+, Node.js 18+, [Ollama](https://ollama.com) and (for code execution) Docker.

```bash
git clone https://github.com/dhruvpurohitvit/local-gpts.git
cd local-gpts

# 1. Python dependencies
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 2. Models for your GPU (detects VRAM and pulls the right ones)
python -m backend.setup_models

# 3. Local embedding model for document search (one-time, needs internet)
python download_model.py

# 4. Build the web app
cd frontend-react && npm install && npm run build && cd ..

# 5. Start
python -m backend.serve
```

Open **http://localhost:8000** on the computer. On a fresh install you will be asked to **create the owner account**. There is no default password.

---

## Use it from your phone

1. Make sure the phone and the computer are on the **same Wi-Fi**.
2. Start the server with `python -m backend.serve` (it listens on the network and prints the phone address).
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
  serve.py          one-command launcher for LAN use
  setup_models.py   pulls the models for this machine's tier
frontend-react/     React app (mobile layout, PWA manifest, service worker)
tests/              unit and API tests that need no GPU or models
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
- Generated code runs in Docker with networking disabled.
- API docs are off by default.
