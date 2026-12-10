# Night Watch — Explanation Video Script & Checklist

Per **Problem Statement §11.2 & §13**, the explanation video is submitted alongside the hosted HTTPS URL and GitHub repository and is used as a **tiebreaker** in final ranking. Keep it crisp, technical, and **2:30 to 2:45** long (under 3 minutes).

---

## Screen-Recording Checklist

- **Resolution**: 1080p (1920x1080), readable font size (14–16pt) in editor and terminal.
- **Audio**: Clear microphone, minimal background noise; speak directly to the engineering decisions.
- **Tabs / Windows Ready**:
  1. Editor open to `app/session.py`, `app/ledger.py`, `app/compiler.py`, `app/features.py`, and `render.yaml` / `Dockerfile`.
  2. Terminal ready to run `curl` / `Invoke-RestMethod` against the live HTTPS URL and `python tests/run_all.py --base-url https://<your-url>` (once `feat/validator-tests` and `feat/core-engine` are merged to `main`).
  3. Browser tab showing the live deployment dashboard (confirming `1 instance` / `--workers 1`) and `https://<your-url>/health`.
- **Upload**: Upload as Unlisted (YouTube / Google Drive with "Anyone with the link can view") and verify in an incognito window before 10:00 PM BST.

---

## Script (Target: ~2 min 45 sec)

### 0:00 – 0:30 | Problem Overview & API Contract
**On screen**: Show `README.md` architecture table and `app/main.py` (`GET /health`, `POST /decide`).

> "Hi, we're Team **[TEAM_NAME]** presenting our solution for **Byte City Mission 01: Night Watch**.
> Night Watch is a stateful, real-time fraud rule engine exposing `GET /health` and `POST /decide`. Every `session_id` simulates an isolated banking night where events arrive concurrently, out of order, duplicated, or dropped, while fraud rules arrive mid-night in spoken English. Because all session state lives in memory, our service runs on a single instance with `uvicorn --workers 1`."

---

### 0:30 – 1:15 | Architecture Walkthrough (OOO Buffer, Concurrency, Ledger & Features)
**On screen**: Scroll briefly through `app/session.py`, `app/ledger.py`, and `app/features.py`.

> "Each `POST /decide` request passes through four layers:
> First, `session.py` enforces strict UTF-8 / RFC-8259 JSON parsing (`_strict_parse_raw_json`) and schema/field validation (`_fallback_validate_event`), returning exact `400` codes without mutating session state.
> Second, `session.py` isolates every `session_id` behind an async concurrency lock and an out-of-order `seq` reorder buffer. If a `seq` gap appears, we wait up to `gap_timeout_ms`—1500 milliseconds—for the missing event, never blocking past the 8-second HTTP limit. Late arrivals after a gap is skipped return `409 STALE_SEQ`, and duplicate `seq` deliveries replay the exact original response—or `409 PAYLOAD_MISMATCH` if altered.
> Third, `features.py` computes built-in facts and Keyword Table sliding-window features over processed `seq` history in Dhaka time (`UTC+06:00`).
> Fourth, `ledger.py` executes the 7-step bank pipeline: crediting money-in events, blocking frozen accounts, checking available balance, running enabled rules, enforcing hourly `hold_capacity_per_hour`, applying `FREEZE` actions, and handling `ANALYST_VERDICT` releases, captures, and confirmed-fraud tracking."

---

### 1:15 – 2:00 | NL Rule Compiler (Spoken English -> Keyword Table AST)
**On screen**: Show `app/compiler.py` and an example rule from Night 0 (`SESSION_START` / `RULES_UPDATE`).

> "For natural-language rules in `SESSION_START` and `RULES_UPDATE`, `compiler.py` runs in deterministic mode (`COMPILER_MODE=deterministic`, zero external LLM calls at runtime) using a recursive-descent parser and semantic Keyword Table resolver to translate each spoken English rule sub-millisecond into the Night Watch AST (`when`, `then`, `stop`).
> During evaluation, `evaluator.py` enforces strict JSON typing—so booleans never coerce to integers—handles missing facts cleanly, evaluates rules in ascending `(priority, id)` order, and returns only the `facts` actually read by enabled rules in the live ruleset. If compilation fails, we return `422 COMPILATION_FAILED` and consume the `seq` turn—preserving the previous ruleset on `RULES_UPDATE`, or initializing `config` and `accounts` with the ruleset's `default` fallback on `SESSION_START`."

---

### 2:00 – 2:45 | Live Demo Against Deployed HTTPS URL
**On screen**: Terminal running `GET /health` and `python tests/run_all.py --base-url https://<your-url>`.

> "Let's test our live HTTPS deployment.
> First, `GET /health` returns HTTP `200` with `{"status":"ok"}`.
> Next, we run our full test suite (`python tests/run_all.py` from `feat/validator-tests`) against the deployed endpoint. This replays Night 0 (`P-03`) with out-of-order waves, `RULES_UPDATE` mid-night, duplicate deliveries, validation error cases, and concurrent rush-hour bursts across multiple sessions.
> Every check passes well within the 8-second per-request budget, and balances, holds, and `facts` match the specification exactly. Thanks for watching!"
