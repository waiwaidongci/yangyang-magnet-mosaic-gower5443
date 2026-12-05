"""Create the three local accounts, deterministic observations and one approved run."""
import json

from psycopg.types.json import Jsonb

from src.config import settings
from src.database import pool
from src.domain import contract
from src.domain.algorithm import evaluate
from src.domain.contract import SAMPLE_FILE, Parameters
from src.domain.fixture import sample_rows
from src.enums import Role
from src.models import audit, datasets, users
from src.schemas.datasets import DatasetInput
from src.security import password_digest
from src.services.datasets import prepare


SEED_RUN_KEY = "seed-m17-approved-cut-distance-0.26"
SEED_CUT = 0.26
SEED_REVIEW_NOTE = "演示种子：Gower 分群达到 holdout 门槛，批准复拣台沿用该距离尺度。"


def seed_approved_run(conn, rows, checksum):
    analyst = users.by_username(conn, Role.ANALYST.value)
    reviewer = users.by_username(conn, Role.REVIEWER.value)
    dataset = conn.execute("SELECT id FROM datasets WHERE name=%s", (SAMPLE_FILE,)).fetchone()
    if analyst is None or reviewer is None or dataset is None:
        return None
    existing = conn.execute(
        "SELECT id FROM runs WHERE created_by=%s AND request_key=%s",
        (analyst["id"], SEED_RUN_KEY),
    ).fetchone()
    if existing is not None:
        has_review = conn.execute("SELECT 1 FROM reviews WHERE run_id=%s", (existing["id"],)).fetchone()
        if has_review is None:
            conn.execute(
                "INSERT INTO reviews(run_id,reviewer_id,verdict,note) VALUES (%s,%s,'approve',%s)",
                (existing["id"], reviewer["id"], SEED_REVIEW_NOTE),
            )
        return existing["id"]
    result = evaluate(rows, Parameters(cut_distance=SEED_CUT))
    report = {
        "dataset_sha256": checksum,
        "observations": len(rows),
        "metrics": result["metrics"],
        "diagnostics": result["diagnostics"],
        "handoff": contract.handoff(result),
        "artifact": {"columns": list(result["records"][0]), "records": result["records"]},
    }
    run_id = conn.execute(
        """INSERT INTO runs
           (id, dataset_id, created_by, state, request_key, parameters, attempts, report, finished_at)
           VALUES (gen_random_uuid(), %s, %s, 'succeeded', %s, %s, 1, %s, now())
           RETURNING id""",
        (dataset["id"], analyst["id"], SEED_RUN_KEY,
         Jsonb({"cut_distance": SEED_CUT}), Jsonb(report)),
    ).fetchone()["id"]
    conn.execute(
        "INSERT INTO reviews(run_id,reviewer_id,verdict,note) VALUES (%s,%s,'approve',%s)",
        (run_id, reviewer["id"], SEED_REVIEW_NOTE),
    )
    audit.record(conn, analyst["id"], "run.succeeded", run_id, {"seed": True, "request_key": SEED_RUN_KEY})
    audit.record(conn, reviewer["id"], "review.finalized", run_id, {"verdict": "approve", "seed": True})
    return run_id


def seed():
    if len(settings.demo_password) < 12:
        raise RuntimeError("Set DEMO_PASSWORD before seeding.")
    rows, checksum = prepare(DatasetInput(name=SAMPLE_FILE, rows=sample_rows()))
    with pool.connection() as conn:
        for role in Role:
            if users.by_username(conn, role.value) is None:
                users.insert(conn, role.value, role.value, password_digest(settings.demo_password))
        datasets.insert(conn, SAMPLE_FILE, checksum, rows, None)
        seeded_run = seed_approved_run(conn, rows, checksum)
        return conn.execute(
            "SELECT (SELECT count(*) FROM users) AS users, (SELECT count(*) FROM datasets) AS datasets, "
            "(SELECT count(*) FROM runs) AS runs, (SELECT count(*) FROM reviews) AS reviews"
        ).fetchone() | {"seeded_run_id": str(seeded_run) if seeded_run else None}


if __name__ == "__main__":
    pool.open(wait=True)
    try:
        print(json.dumps(seed(), default=str))
    finally:
        pool.close()
