# Byte City — Night Watch (RUET CSE Fest 2K27 AI Hackathon, Mission 01)

Real-time stateful fraud rule engine API (`GET /health`, `POST /decide`) built for **Mission 01: Night Watch**.

## Architecture & Module Ownership

| Branch | Owner | Owned Files | Responsibility |
|---|---|---|---|
| `feat/deploy-docs` | Member 1 | `.gitignore`, `.env.example`, `requirements.txt`, `Dockerfile`, `Procfile`, `README.md`, `docs/` | Deployment, single-worker HTTPS hosting, docs & video script |
| `feat/validator-tests` | Member 2 | `app/validator.py`, `tests/*` | Strict request schema validation (`400` errors) & automated grader/stress suite |
| `feat/core-engine` | Member 3 | `app/compiler.py`, `app/features.py`, `app/evaluator.py`, `app/ledger.py`, `app/session.py`, `app/main.py` | NL rule compiler, Keyword Table facts/features, rule engine, ledger, OOO & concurrency |

## Local Setup & Run

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Verify health endpoint:

```bash
curl http://127.0.0.1:8000/health
# {"status":"ok"}
```

## Deployment Notes

- Run with **exactly 1 worker** (`--workers 1`) and 1 instance because per-session night state is stored in memory.
- Keep `GET /health` returning HTTP `200` with `{"status":"ok"}`.

## Tech Stack

- Python 3.12+ / FastAPI / Uvicorn (single-worker async)
- HTTPX / Pytest (automated grader & concurrency test suite)

## AI Models, Tools & Credits

- *(To be completed before submission with exact AI models/APIs and AI coding assistants used, per Rulebook §3.1 and §4.1.)*
