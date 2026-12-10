# Byte City — Night Watch (RUET CSE Fest 2K27 AI Hackathon, Mission 01)

Real-time stateful fraud rule engine API (`GET /health` and `POST /decide`) built for **Mission 01: Night Watch** at the Byte City AI Hackathon (Department of CSE, RUET · presented by Pubali Bank PLC).

---

## Project Overview

In **Night Watch**, each `session_id` represents an isolated simulated banking night. Events (`LOGIN`, `SIM_SWAP`, `DEVICE_CHANGE`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`, `SALARY_CREDIT`, `REMITTANCE_IN`, `ANALYST_VERDICT`, `RULES_UPDATE`, `SESSION_START`, `SESSION_END`) arrive over HTTP and may be **out of order**, **duplicated**, **concurrent**, or **dropped**.

The service:
1. Validates every incoming JSON event (`400` on schema/field/account/session errors).
2. Reorders out-of-order `seq` numbers per session within `config.gap_timeout_ms` (1500 ms) without blocking indefinitely on dropped events (`409 STALE_SEQ` if an event arrives after its slot is skipped).
3. Guarantees idempotent responses for duplicate `seq` deliveries (`409 PAYLOAD_MISMATCH` if the same `seq` arrives with a modified payload).
4. Compiles natural-language rulesets from `SESSION_START` and `RULES_UPDATE` into an exact AST aligned with the **Night Watch Rule Language Keyword Table**.
5. Computes built-in facts and Keyword Table sliding-window features over processed session history (Dhaka time `UTC+06:00`).
6. Enforces bank mechanics and the 7-step decision pipeline (money-in credits, account freezes, available balance reservation/capture/release, hourly analyst hold capacity, and `ANALYST_VERDICT` updates).

---

## API Contract

| Endpoint | Method | Purpose | Expected Response |
|---|---|---|---|
| `/health` | `GET` | Readiness & uptime probe | HTTP `200` with `{"status":"ok"}` (within 90s cold start) |
| `/decide` | `POST` | Synchronous event processing | HTTP `200` decision JSON, or `400` / `409` / `422` `{"error":"<CODE>"}` (within 8s) |

---

## Architecture Summary

### Module Breakdown

| Module | Responsibility |
|---|---|
| `app/main.py` | FastAPI application exposing `GET /health` and `POST /decide`, error-to-HTTP mapping, and request routing. |
| `app/validator.py` | Strict JSON and event schema/type validation (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`). |
| `app/session.py` | Per-`session_id` state isolation, async per-session concurrency lock, out-of-order `seq` reorder buffer (`gap_timeout_ms`), `STALE_SEQ`, and idempotency cache (`PAYLOAD_MISMATCH`). |
| `app/compiler.py` | Natural-language rule compiler turning spoken English rule texts into exact ASTs (`when`, `then`, `stop`) mapped strictly to the Keyword Table (`422 COMPILATION_FAILED` on failure). |
| `app/features.py` | Built-in facts (`account.balance`, `txn.hour`, `txn.geo_is_home`, `txn.amount_pct_of_monthly_avg`, `counterparty.*`) and Keyword Table sliding-window features (`f.*`) over processed `seq` history. |
| `app/evaluator.py` | Strict-typed rule condition evaluator (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any`, `is_missing`; `all`, `any`, `not`) and `facts` collector for enabled rules. |
| `app/ledger.py` | 7-step bank decision pipeline: money-in credits, frozen-account checks, available balance checks, rule engine execution, hourly `hold_capacity_per_hour` enforcement, `FREEZE` actions, and `ANALYST_VERDICT` handling. |

### Team Branch & Ownership Map

| Branch | Owned Files | Responsibility |
|---|---|---|
| `feat/deploy-docs` | `.gitignore`, `.env.example`, `requirements.txt`, `Dockerfile`, `Procfile`, `render.yaml`, `railway.json`, `README.md`, `docs/` | Deployment configs, single-worker HTTPS hosting, documentation & video script |
| `feat/validator-tests` | `app/validator.py`, `tests/*` | Strict request schema validation & automated Night 0 / concurrency / stress suite |
| `feat/core-engine` | `app/compiler.py`, `app/features.py`, `app/evaluator.py`, `app/ledger.py`, `app/session.py`, `app/main.py` | NL rule compiler, Keyword Table facts/features, rule evaluator, ledger, OOO & concurrency |

---

## Local Setup & Run Commands

### Prerequisites

- Python **3.12** (matches `Dockerfile` `python:3.12-slim` and `render.yaml` `3.12.7`)
- Git

### 1. Clone & Configure Environment

Copy `.env.example` to `.env` and fill in any optional LLM credentials if your compiler uses an external model:

#### Windows (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
Copy-Item .env.example .env
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1 --env-file .env
```

#### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
cp .env.example .env
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1 --env-file .env
```

### 2. Verify Health Endpoint

#### Windows (PowerShell)

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" -Method Get
# status
# ------
# ok
```

#### Linux / macOS

```bash
curl -i http://127.0.0.1:8000/health
# HTTP/1.1 200 OK
# {"status":"ok"}
```

---

## Testing Instructions

> **Branch Integration Note**: Automated tests (`pytest` and `tests/run_all.py`) are authored on `feat/validator-tests` and core `/decide` logic on `feat/core-engine`. Once all feature branches are merged into `main`, run:

Run unit and integration tests locally with `pytest`:

```bash
pytest
```

Run the end-to-end Night 0 and concurrency/stress runner against a running local or deployed server:

```bash
python tests/run_all.py --base-url http://127.0.0.1:8000
```

Against a deployed HTTPS endpoint:

```bash
python tests/run_all.py --base-url https://<your-service-domain>
```

---

## Deployment Instructions

> **CRITICAL ARCHITECTURE RULE**: All per-session banking state (`session_id` balances, holds, freezes, compiled rules, and `seq` history) is kept **in memory**. Every deployment configuration MUST run **exactly 1 instance and `--workers 1`**. Never run Gunicorn with multiple workers or enable horizontal auto-scaling (> 1 replica).

- **Required Uptime & Freeze**: Keep the deployed HTTPS service running continuously and **unchanged** through the 48-hour evaluation window (**10 Dec 10:00 PM BST – 12 Dec 10:00 PM BST**, per Problem Statement §4 & §12) and until **finalists are announced on 14 Dec 10:00 PM BST** (per Official Rulebook §3.1).
- **Repository Visibility Rule**: Keep the GitHub repository **private** during the live round (6:00 PM – 10:00 PM BST, per Rulebook §6.2), then make it public or share with the organizer GitHub account at/after the **10:00 PM BST** deadline (Rulebook §4.1).
- **No Expiring Tunnels**: Localhost and temporary tunnels (such as `ngrok` free tunnels or ephemeral dev tunnels) are not permitted by the rulebook.
- **Included Platform Configs** (all pre-configured with `--workers 1`, 1 instance, and `/health`):
  - `Dockerfile` (Python 3.12-slim + built-in `/health` `HEALTHCHECK` + `exec uvicorn ... --workers 1`)
  - `Procfile` (`web: uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1`)
  - `render.yaml` (`numInstances: 1`, `healthCheckPath: /health`, `--workers 1` — note: switch `plan: free` to `starter` for always-on uptime)
  - `railway.json` (`numReplicas: 1`, `healthcheckPath: "/health"`, `healthcheckTimeout: 90`, delegating start command to `Dockerfile`)

See [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md) for full step-by-step deployment and verification instructions, and [docs/VIDEO_SCRIPT.md](docs/VIDEO_SCRIPT.md) for the tiebreaker walkthrough script.

---

## Tech Stack

| Layer | Technology | Purpose |
|---|---|---|
| Language | Python 3.12 | Core backend runtime |
| Web Framework | FastAPI (`>=0.115.0`) | Async HTTP API (`GET /health`, `POST /decide`) |
| ASGI Server | Uvicorn (`>=0.32.0`, `[standard]`) | Single-worker (`--workers 1`) production server |
| Validation & Models | Pydantic (`>=2.9.0`) | Structured config/response handling |
| HTTP Client | HTTPX (`>=0.27.0`) | Async/sync test harness & external LLM calls |
| Testing | Pytest (`>=8.3.0`) | Unit, integration, and stress tests |
| Container / PaaS | Docker, Render, Railway | Public HTTPS single-instance deployment |

---

## AI Models, Tools & Credits

In accordance with **Byte City Official Rulebook §3.1 and §4.1**, we disclose all open-source libraries, AI models/APIs, and AI coding assistants used in building this submission:

### Open-Source Libraries & Frameworks
- [FastAPI](https://fastapi.tiangolo.com/) — API framework
- [Uvicorn](https://www.uvicorn.org/) — ASGI server
- [Pydantic](https://docs.pydantic.dev/) — Data modeling
- [HTTPX](https://www.python-httpx.org/) — HTTP client for testing and API calls
- [Pytest](https://docs.pytest.org/) — Test framework

### LLM APIs / Models (Rule Compilation)
- **Runtime Rule Compiler**: Deterministic parser + `[CONFIRM BEFORE 10:00 PM FREEZE: specify exact LLM_PROVIDER / LLM_MODEL if used in app/compiler.py, or state "Deterministic parser only (no external LLM API)" if none]`

### AI Coding Assistants Used During Development
- **Antigravity** (used for deployment configs, documentation, and rulebook auditing on `feat/deploy-docs`)
- `[CONFIRM BEFORE 10:00 PM FREEZE: list any additional AI coding assistants used by team members on feat/validator-tests and feat/core-engine]`

---

## Submission Metadata (Record at 10:00 PM BST Freeze)

- **Hosted HTTPS Base URL**: `https://<deployed-service-url>`
- **Deployed Commit Hash (`main`)**: `<git rev-parse HEAD>`
- **Repository Access**: Private during live round -> Public / shared with organizers at 10:00 PM BST
