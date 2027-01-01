"""Health probes and request timings without request content or identifiers."""
import logging
import sqlite3
import time
from tempfile import TemporaryFile

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from .db import DATA, db

router = APIRouter()
logger = logging.getLogger("uvicorn.error")


@router.get("/health/live")
async def live():
    return {"status": "alive"}


@router.get("/health/ready")
def ready():
    try:
        with db() as c:
            c.execute("SELECT id FROM files LIMIT 1").fetchone()
            c.execute("SELECT rowid FROM chunks_fts LIMIT 1").fetchone()
        with TemporaryFile(dir=DATA / "files") as probe:
            probe.write(b"ok")
            probe.flush()
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Readiness check failed (%s)", type(exc).__name__)
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}


class RequestLog:
    """Measure streaming responses through their final body chunk."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        start = time.monotonic()
        status = 500
        completed = False

        def log(code):
            route = getattr(scope.get("route"), "path", "unmatched")
            if code >= 400 or route not in ("/health/live", "/health/ready"):
                elapsed = (time.monotonic() - start) * 1000
                logger.info("method=%s route=%s status=%d duration_ms=%.1f",
                            scope["method"], route, code, elapsed)

        async def track(message):
            nonlocal status, completed
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                completed = True
                log(status)

        try:
            await self.app(scope, receive, track)
        finally:
            if not completed:
                log(500)
