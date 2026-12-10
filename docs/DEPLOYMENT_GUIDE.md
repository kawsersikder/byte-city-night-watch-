# Night Watch — Deployment Guide

This guide walks through deploying the `main` branch of `byte-city-night-watch-` to a **public HTTPS URL** that satisfies every requirement of the Byte City AI Hackathon (Mission 01: Night Watch).

---

## Mandatory Hackathon Constraints

Before deploying, verify every constraint below:

1. **Single Instance & Single Worker (`--workers 1`)**:
   - Session state (`session_id` balances, holds, freezes, reorder buffers, and compiled rulesets) is stored in memory.
   - Start command **must** be:
     ```bash
     uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1
     ```
   - Platform instance/replica count **must** be `1` (no autoscaling).
2. **Public HTTPS Base URL**:
   - `localhost` and expiring dev tunnels (e.g., temporary `ngrok` URLs) are disqualified.
3. **Health Readiness (`< 90s`)**:
   - `GET https://<your-domain>/health` must return HTTP `200` and exact JSON `{"status":"ok"}` within **90 seconds** of the grader's first request (covers cold starts).
4. **Decision Latency (`< 8s`)**:
   - Every `POST https://<your-domain>/decide` request—including out-of-order events held up to `gap_timeout_ms` (1500 ms) and rule compilation (`SESSION_START` / `RULES_UPDATE`)—must respond within **8 seconds**.
5. **Freeze & Continuous Uptime**:
   - Keep the service online and **completely unchanged** through the 48-hour evaluation window (**10 Dec 10:00 PM BST – 12 Dec 10:00 PM BST**, Problem Statement §4 & §12) and until **finalists are announced on 14 Dec 10:00 PM BST** (Official Rulebook §3.1). No commits or redeploys after 10:00 PM BST on 10 Dec.
6. **Repository Secrecy During Live Round**:
   - Keep the GitHub repo **private** during 6:00–10:00 PM BST (Rulebook §6.2), then make it public or share with the organizer GitHub account at submission lock (Rulebook §4.1).

---

## Option A: Deploy on Render (Blueprint via `render.yaml`)

The repository includes [`render.yaml`](../render.yaml) pre-configured with `numInstances: 1`, `healthCheckPath: /health`, and `--workers 1` (without hardcoding `PORT`, so Render injects its own `PORT` dynamically).

1. Push the merged `main` branch to GitHub.
2. Log in to [Render](https://dashboard.render.com/) and click **New +** -> **Blueprint** (or **Web Service**).
3. Connect the `kawsersikder/byte-city-night-watch-` repository (keep it private via GitHub OAuth until 10:00 PM) and select branch `main`.
4. If creating a Web Service manually instead of Blueprint, verify these exact settings:
   - **Runtime**: `Python 3` (or `Docker` using `Dockerfile`)
   - **Region**: `Singapore` (closest to Bangladesh / `UTC+06:00` for lower latency)
   - **Build Command**: `pip install --no-cache-dir -r requirements.txt`
   - **Start Command**: `uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1`
   - **Health Check Path**: `/health`
   - **Instances / Scaling**: `1` (Manual scaling, 1 instance; never > 1)
5. Add environment variables in **Environment** (do **not** hardcode `PORT`; leave all LLM keys unset):
   - `PYTHON_VERSION`: `3.12.7`
   - `COMPILER_MODE`: `deterministic`
6. Ensure `plan: starter` (always-on) is used, turn **auto-deploy OFF** after initial deploy, and wait for the service status to turn **Live**.

> **IMPORTANT Warning on Render `plan: free`**: Render's free tier spins down after 15 minutes of inactivity (~20–50s cold starts). While the grader waits up to 90s on `GET /health` before your **first** night, any >15m gap between later batches during the evaluation window will cause the next `POST /decide` to hit a >8s cold-start timeout and wipe all in-memory session state. For reliable scoring, switch `plan: free` to `plan: starter` (always-on) in `render.yaml` or deploy on **Railway** / **Fly.io** below.

---

## Option B: Deploy on Railway (Recommended Always-On via `railway.json` + `Dockerfile`)

The repository includes [`railway.json`](../railway.json) and [`Dockerfile`](../Dockerfile) pre-configured with `numReplicas: 1`, `healthcheckPath: "/health"`, `healthcheckTimeout: 90`, and `Dockerfile` `CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]`.

1. Log in to [Railway](https://railway.app/) -> **New Project** -> **Deploy from GitHub repo**.
2. Select `kawsersikder/byte-city-night-watch-` (`main` branch).
3. Railway automatically detects `railway.json` and builds with `Dockerfile`.
4. Confirm in **Settings -> Deploy**:
   - **Replicas**: `1`
   - **Start Command**: *(leave empty so `Dockerfile`'s `CMD` runs with shell `$PORT` expansion and `--workers 1`)*
   - **Healthcheck Path**: `/health`
5. Add `COMPILER_MODE=deterministic` under **Variables** and keep all LLM keys unset (do **not** hardcode `PORT`—Railway injects `PORT`, and turn **auto-deploy OFF** after the initial deploy).
6. Generate a public domain under **Settings -> Networking -> Generate Domain** (`https://<app>.up.railway.app`).

---

## Option C: Deploy on Fly.io (via `Dockerfile`)

1. Install `flyctl` and run `fly auth login`.
2. Launch without auto-deploying yet:
   ```bash
   fly launch --no-deploy --name night-watch-api --region sin
   ```
3. In the generated `fly.toml`, ensure **exactly 1 machine** stays running (never scale above 1):
   ```toml
   [http_service]
     internal_port = 8000
     force_https = true
     auto_stop_machines = "off"
     auto_start_machines = true
     min_machines_running = 1

   [[http_service.checks]]
     grace_period = "30s"
     interval = "30s"
     method = "GET"
     path = "/health"
     timeout = "5s"
   ```
4. Set deterministic mode and deploy:
   ```bash
   fly secrets set COMPILER_MODE=deterministic
   fly deploy --ha=false
   fly scale count 1
   ```

---

## Post-Deploy Verification

Replace `https://<your-url>` with your live public HTTPS base URL (no trailing slash).

### 1. Verify `/health` Returns HTTP 200 `{"status":"ok"}`

#### Windows (PowerShell)

```powershell
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$resp = Invoke-WebRequest -Uri "https://<your-url>/health" -Method Get -TimeoutSec 90
$sw.Stop()
Write-Host "Status: $($resp.StatusCode) | Elapsed: $($sw.Elapsed.TotalSeconds)s | Body: $($resp.Content)"
```

#### Linux / macOS

```bash
curl -i -w "\nTime: %{time_total}s\n" --max-time 90 https://<your-url>/health
```

Expected:
- HTTP status: `200`
- Body: `{"status":"ok"}`
- Cold-start / response time: `< 90s` (ideally `< 5s` warm, `< 45s` cold)

### 2. Verify `/decide` Latency (`< 8s`) & End-to-End Suite

Run the Night 0 smoke replay + HTTP validation/concurrency/bank-mechanics suite (using unique `S-014-smoke-<uuid>` / UUID session IDs so production `S-014` stays untouched):

```bash
python tests/run_all.py --base-url https://<your-url>
```

Check that:
- Every Night 0 event matches expected status and JSON body.
- Compilation (`SESSION_START` / `RULES_UPDATE`) and OOO events finish well under `8s`.
- Concurrent bursts (30+ requests across multiple sessions) return `200` without balance races or worker-split state errors.

---

## Final Submission Freeze Checklist (Before 10:00 PM BST)

- [ ] `main` branch contains all merged feature branches (`feat/core-engine`, `feat/deploy-docs-updates`, `feat/validator-tests`) and finalized `README.md`.
- [ ] Deployed service is running from the exact final commit hash on `main` with **1 instance**, **`--workers 1`**, `COMPILER_MODE=deterministic`, no LLM keys, and **auto-deploy OFF** (on an always-on tier with an external `/health` pinger every <=5 min).
- [ ] `GET https://<your-url>/health` verified returning `200` `{"status":"ok"}`.
- [ ] `python -m pytest -q tests/test_night_watch.py` and `python tests/run_all.py --base-url https://<your-url>` passed after the final deploy.
- [ ] Recorded `git rev-parse HEAD` commit hash for the submission form.
- [ ] Repository kept private during 6:00–10:00 PM BST, then made public (or shared with the organizer GitHub account) at 10:00 PM BST.
- [ ] Explanation video uploaded and link tested in an incognito browser.
- [ ] **No commits or redeploys after 10:00 PM BST** (keep service online and unchanged through **12 Dec 10:00 PM BST** and until finalist announcement on **14 Dec 10:00 PM BST**).
