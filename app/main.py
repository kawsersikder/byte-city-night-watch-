"""FastAPI entrypoint for the Night Watch real-time fraud rule engine."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="Night Watch", version="0.1.0")


@app.get("/health")
async def health() -> dict[str, str]:
    """Return service health status for grader readiness checks."""
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    """Placeholder event decision endpoint until core engine is wired."""
    _ = request
    return JSONResponse(
        status_code=501,
        content={"error": "NOT_IMPLEMENTED"},
    )
