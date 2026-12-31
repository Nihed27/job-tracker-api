"""Job Tracker API: follow internship (PFE) applications."""

import os
import time
from datetime import UTC, datetime
from enum import StrEnum

import redis
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.telemetry import LATENCY, REQUESTS, current_trace_id, log, metrics_payload, setup_tracing

KEY = "applications"
db = redis.Redis.from_url(
    os.getenv("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True, socket_timeout=2
)
app = FastAPI(title="Job Tracker API", version="1.0.0")


class Status(StrEnum):
    draft = "draft"
    sent = "sent"
    interview = "interview"
    accepted = "accepted"
    rejected = "rejected"


class ApplicationIn(BaseModel):
    company: str = Field(min_length=1, max_length=100)
    position: str = Field(min_length=1, max_length=100)
    status: Status = Status.draft


class StatusUpdate(BaseModel):
    status: Status


class Application(ApplicationIn):
    id: int
    created_at: datetime


def load(app_id: int, store=None) -> Application:
    """Return one application, or raise a 404."""
    raw = (store or db).hget(KEY, str(app_id))
    if raw is None:
        raise HTTPException(404, "Application not found")
    return Application.model_validate_json(raw)


def save(item: Application, store=None) -> Application:
    (store or db).hset(KEY, str(item.id), item.model_dump_json())
    return item


@app.middleware("http")
async def observe(request: Request, call_next):
    """Record one metric and one JSON log line per request."""
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        log.exception("unhandled error")
        response = JSONResponse({"detail": "Internal server error"}, status_code=500)
    duration = time.perf_counter() - start
    # Template (/applications/{app_id}), not the real URL, to keep few metric labels
    path = getattr(request.scope.get("route"), "path", "unmatched")
    if path not in ("/metrics", "/health", "/ready"):
        REQUESTS.labels(request.method, path, response.status_code).inc()
        LATENCY.labels(request.method, path).observe(duration)
        fields = {"method": request.method, "path": request.url.path}
        fields |= {"status": response.status_code, "duration_ms": round(duration * 1000, 2)}
        log.log(40 if response.status_code >= 500 else 20, "request", extra={"fields": fields})
    response.headers["X-Trace-Id"] = current_trace_id()
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@app.exception_handler(redis.RedisError)
def redis_down(request: Request, exc: redis.RedisError):
    log.error("redis error", extra={"fields": {"error": str(exc)}})
    return JSONResponse({"detail": "Storage unavailable"}, status_code=503)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready")
def ready():
    db.ping()
    return {"status": "ready"}


@app.get("/metrics", include_in_schema=False)
def metrics():
    return Response(*metrics_payload())


@app.post("/applications", status_code=201)
def create(data: ApplicationIn) -> Application:
    new_id = db.incr("applications:next_id")
    return save(Application(id=new_id, created_at=datetime.now(UTC), **data.model_dump()))


@app.get("/applications")
def list_all(status: Status | None = None) -> list[Application]:
    items = [Application.model_validate_json(raw) for raw in db.hvals(KEY)]
    return sorted((i for i in items if status in (None, i.status)), key=lambda i: i.id)


@app.get("/applications/{app_id}")
def get_one(app_id: int) -> Application:
    return load(app_id)


@app.patch("/applications/{app_id}")
def update_status(app_id: int, data: StatusUpdate) -> Application:
    def change(pipe) -> Application:
        item = load(app_id, pipe).model_copy(update={"status": data.status})
        pipe.multi()
        return save(item, pipe)

    # WATCH/MULTI: starts again if the data changed between the read and the write
    return db.transaction(change, KEY, value_from_callable=True)


@app.delete("/applications/{app_id}", status_code=204)
def delete(app_id: int) -> None:
    if not db.hdel(KEY, str(app_id)):
        raise HTTPException(404, "Application not found")


@app.get("/stats")
def stats() -> dict[str, int]:
    items = list_all()
    return {s.value: sum(i.status == s for i in items) for s in Status}


setup_tracing(app)
