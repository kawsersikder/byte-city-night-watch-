"""FastAPI entrypoint for the Night Watch real-time fraud rule engine."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from app.session import SessionManager

app = FastAPI(title="Night Watch", version="1.0.0")
session_manager = SessionManager()


@app.get("/health")
async def health() -> dict[str, str]:
    """Return service health status for grader readiness checks."""
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    """Process one Night Watch event synchronously and return the exact decision JSON."""
    raw_bytes = await request.body()
    status, body = await session_manager.handle_raw_request(raw_bytes)
    return JSONResponse(status_code=status, content=body)
