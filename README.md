# Byte City — Night Watch (RUET CSE Fest 2K27 AI Hackathon, Mission 01)

Real-time stateful fraud rule engine API (`GET /health`, `POST /decide`) built for **Mission 01: Night Watch**.

## API Endpoints

- `GET /health` — returns HTTP `200` with `{"status": "ok"}`.
- `POST /decide` — strictly validates JSON/schema (`400`), maintains per-session idempotency (`409` on mismatch/stale seq) and out-of-order sequencing (`1500 ms` default gap timeout), compiles English fraud rules (`422 COMPILATION_FAILED` on invalid rulesets), updates balances/holds/freezes in chronological `seq` order, and returns the exact decision JSON within the 8-second SLA.

## Architecture

- [`app/main.py`](app/main.py) — FastAPI entrypoint wiring `/health` and `/decide` to a single `SessionManager`.
- [`app/session.py`](app/session.py) — Strict UTF-8 / RFC-8259 JSON parsing (`_strict_parse_raw_json`), request validation (`_fallback_validate_event`), per-session locking, OOO reorder buffer & anchored gap deadlines, idempotency cache, and concurrent `RULES_UPDATE` precompilation.
- [`app/ledger.py`](app/ledger.py) — Chronological 7-step transaction pipeline (frozen-account gate, Dhaka-hour hold-capacity tracking, rule evaluation, balance deduction, account freeze, internal transfers, and `ANALYST_VERDICT` handling).
- [`app/compiler.py`](app/compiler.py) — Deterministic recursive-descent grammar compiler (`_SliceCondParser`), outcome/freeze/stop extractor, Keyword Table resolver, SHA-256 rule cache, and `<2 ms` AST verifier (`verify_compiled_rule`), plus optional LLM fallback code (disabled in production).
- [`app/evaluator.py`](app/evaluator.py) — Strict-typed condition AST evaluator (`bool != int`, NFC lowercased `contains_any`, `DECLINE > HOLD > APPROVE` precedence, ordered deduplicated reason codes, and enabled-rule `facts` projection).
- [`app/features.py`](app/features.py) — All 36 `event.*` fields (with per-type allowlist), 8 built-in facts, and 49 windowed/latest `f.*` features.
- [`app/validator.py`](app/validator.py) — Shared `ValidationError` and JSON helper definitions (live validation runs directly in `app/session.py`).

## Local Setup & Run

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
COMPILER_MODE=deterministic uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Verify health endpoint:

```bash
curl http://127.0.0.1:8000/health
# {"status":"ok"}
```

Run standalone regression tests locally (`pytest` is only needed for local dev/CI and is excluded from production `requirements.txt`):

```bash
pip install pytest
python -m pytest -q tests/test_night_watch.py
```

The HTTP integration suites require a running server and use isolated UUID session IDs (safe to run against local or deployed endpoints):

```bash
python tests/run_all.py --base-url http://127.0.0.1:8000
```

## Team Contributions

Merged branches on `main`: `feat/core-engine` (compiler, evaluator, features, ledger, session engine, core tests), `feat/deploy-docs-updates` (Railway/Render configs, deployment guide, video script), and `feat/validator-tests` (HTTP Night 0, validation, concurrency/OOO, and bank-mechanics suites).

Build and run with Docker:

```bash
docker build -t night-watch .
docker run --rm -p 8000:8000 -e COMPILER_MODE=deterministic night-watch
```

## Production Deployment

- **Compiler mode:** Deployed with `COMPILER_MODE=deterministic` explicitly configured and **no LLM API keys** in the production environment, guaranteeing sub-millisecond rule compilation and bounded tail latency without external network dependencies.
- **Process model:** Run with **exactly 1 instance and `--workers 1`** because per-session night state, sequence ordering, and idempotency records are held in memory.
- **Availability:** Host on an always-on tier with auto-deploy **disabled** after submission and an external `GET /health` pinger (every <=5 minutes) through the evaluation window.

## AI Models, Tools & Credits Disclosure

Per Rulebook §3.1 and §4.1:

- **Production Inference:** Runs purely on deterministic Python parsing and rule evaluation (`COMPILER_MODE=deterministic`) with zero external LLM API calls or keys in production. Dormant optional LLM fallback helpers in `app/compiler.py` target OpenRouter (`google/gemma-4-26b-a4b-it:free`, `google/gemma-4-31b-it:free`) as well as OpenAI-compatible/Gemini endpoints when explicitly configured, and remain disabled unless an API key and non-deterministic mode are supplied.
- **AI Coding & Auditing Assistants Used During Development:**
  - Google Antigravity (Gemini) — engine architecture, implementation, and iterative refinement.
  - Claude Code / Claude Opus — adversarial auditing, independent clean-room differential oracle, paraphrase fuzzing, validation fuzzing, and concurrency/lock verification.
  - OpenCode — secondary code review, compiler audit, and regression research.
- **Open-Source Libraries Credited:**
  - Python 3.12, FastAPI (`0.166.0`), Uvicorn (`0.56.0`), HTTPX (`0.28.1`), Pydantic (`2.12.4`), and Pytest (local testing).
