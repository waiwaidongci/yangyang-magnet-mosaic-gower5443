from contextlib import asynccontextmanager
import logging

from typing import Annotated

from fastapi import Depends, FastAPI, Query

from src.cache import client
from src.config import settings
from src.database import migrate, pool
from src.domain import contract
from src.enums import Role
from src.errors import configure_errors
from src.middleware import limit_body, request_context
from src.models import audit
from src.routes import auth, datasets, reviews, reinspection, runs
from src.security import require


@asynccontextmanager
async def lifespan(_app):
    settings.validate()
    pool.open(wait=True)
    try:
        migrate()
        if settings.seed_demo:
            from scripts.seed_demo import seed
            try:
                seed()
            except Exception:
                logging.getLogger(__name__).exception("Demo seed failed")
        yield
    finally:
        client.close()
        pool.close()


app = FastAPI(title=contract.TITLE, description=contract.WORKFLOW, version="1.0.0", lifespan=lifespan, docs_url=None, redoc_url=None)
configure_errors(app)
app.middleware("http")(limit_body)
app.middleware("http")(request_context)
for router in (auth.router, datasets.router, runs.router, reviews.router):
    app.include_router(router, prefix="/api")
# 复拣台标样工作流：主口径 /api/reinspection，并保留若干同义挂载便于交接/回读。
for prefix in (
    "/api/reinspection",
    "/api/recheck-bench",
    "/api/recheck",
    "/api/reference-standards",
    "/api/standards",
    "/api/standard-samples",
):
    app.include_router(reinspection.router, prefix=prefix)
app.include_router(reinspection.nested_router, prefix="/api")


@app.get("/healthz", tags=["Operations"])
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1").fetchone()
    client.ping()
    return {"status": "healthy", "project": contract.SLUG, "postgres": "ready", "redis": "ready"}


@app.get("/api/workflow", tags=["Operations"])
def workflow():
    return {
        "project": contract.SLUG, "title": contract.TITLE, "method": contract.METHOD,
        "team": contract.TEAM, "workflow": contract.WORKFLOW, "downstream": contract.DOWNSTREAM,
        "resource": f"/api/{contract.RESOURCE}", "sample_file": contract.SAMPLE_FILE,
        "observation": contract.Observation.model_json_schema(),
        "parameters": contract.Parameters.model_json_schema(),
        "handoff_rule": contract.RULE, "handoff_route": "/api/runs/{run_id}/release/magnet-sort-baskets",
        "reinspection": {
            "prefix": "/api/reinspection",
            "routes": [
                "POST /plans", "GET /plans", "GET /plans/{plan_id}",
                "POST /plans/{plan_id}/supplements",
                "POST /signs", "GET /signs", "GET /signs/{sign_id}",
                "POST /damage-reports", "GET /damage-reports",
                "GET /standards", "GET /recheck-queue",
            ],
            "nested_route": "POST/GET /api/runs/{run_id}/standard-plans",
            "alias_prefixes": ["/api/recheck-bench", "/api/recheck", "/api/reference-standards",
                               "/api/standards", "/api/standard-samples"],
            "required_same_family_standards": 2,
            "seed_approved_run_key": "seed-m17-approved-cut-distance-0.26",
        },
    }


@app.get("/api/audit", tags=["Operations"])
def recent_audit(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    _user=Depends(require(Role.REVIEWER)),
):
    with pool.connection() as conn:
        return audit.recent(conn, limit)
