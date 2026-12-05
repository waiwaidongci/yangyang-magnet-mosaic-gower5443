"""PostgreSQL access for standard plans, samples, damage, signs and recheck queue."""
from uuid import uuid4

from psycopg.types.json import Jsonb


PLAN_SUMMARY = (
    "id, run_id, dataset_id, created_by, status, pending_scope, pending_piece_ids, "
    "required_per_piece, cut_distance, minimum_standard_count, feasible, analysis, "
    "note, created_at"
)

SIGN_SUMMARY = (
    "s.id, s.plan_id, s.run_id, s.inspector_id, s.signed_at, s.status, s.note, s.created_at, "
    "u.username AS inspector"
)


# --------------------------------------------------------------------------- plans

def insert_plan(conn, *, run_id, dataset_id, created_by, status, pending_scope,
                pending_piece_ids, required, cut_distance, minimum_count, feasible,
                analysis, note):
    row = conn.execute(
        f"""INSERT INTO standard_plans
            (id, run_id, dataset_id, created_by, status, pending_scope, pending_piece_ids,
             required_per_piece, cut_distance, minimum_standard_count, feasible, analysis, note)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING {PLAN_SUMMARY}""",
        (uuid4(), run_id, dataset_id, created_by, status, pending_scope, Jsonb(pending_piece_ids),
         required, cut_distance, minimum_count, feasible, Jsonb(analysis), note),
    ).fetchone()
    return row


def get_plan(conn, plan_id, *, lock=False):
    statement = f"SELECT {PLAN_SUMMARY} FROM standard_plans WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (plan_id,)).fetchone()


def list_plans(conn, limit, offset, run_id=None):
    if run_id is None:
        return conn.execute(
            f"SELECT {PLAN_SUMMARY} FROM standard_plans ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
    return conn.execute(
        f"SELECT {PLAN_SUMMARY} FROM standard_plans WHERE run_id=%s "
        "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (run_id, limit, offset),
    ).fetchall()


# ---------------------------------------------------------------- samples/items

def upsert_sample(conn, *, run_id, dataset_id, piece_id, family_code):
    return conn.execute(
        """INSERT INTO standard_samples (id, run_id, dataset_id, piece_id, family_code)
           VALUES (%s,%s,%s,%s,%s)
           ON CONFLICT (run_id, piece_id) DO UPDATE
             SET family_code = EXCLUDED.family_code
           RETURNING id, run_id, dataset_id, piece_id, family_code, created_at""",
        (uuid4(), run_id, dataset_id, piece_id, family_code),
    ).fetchone()


def add_plan_item(conn, plan_id, standard_id, origin, added_by):
    return conn.execute(
        """INSERT INTO standard_plan_items (plan_id, standard_id, origin, added_by)
           VALUES (%s,%s,%s,%s)
           ON CONFLICT (plan_id, standard_id) DO UPDATE
             SET origin = CASE WHEN standard_plan_items.origin='selected' THEN 'selected'
                               ELSE EXCLUDED.origin END,
             added_by = COALESCE(standard_plan_items.added_by, EXCLUDED.added_by)
           RETURNING plan_id, standard_id, origin, added_at""",
        (plan_id, standard_id, origin, added_by),
    ).fetchone()


def list_plan_items(conn, plan_id):
    return conn.execute(
        """SELECT i.plan_id, i.standard_id, i.origin, i.added_at, i.added_by,
                  s.run_id, s.dataset_id, s.piece_id, s.family_code
           FROM standard_plan_items i
           JOIN standard_samples s ON s.id = i.standard_id
           WHERE i.plan_id=%s
           ORDER BY CASE i.origin WHEN 'selected' THEN 0 ELSE 1 END,
                    s.family_code, s.piece_id""",
        (plan_id,),
    ).fetchall()


def lock_standards(conn, standard_ids):
    if not standard_ids:
        return []
    return conn.execute(
        "SELECT id FROM standard_samples WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
        (list(standard_ids),),
    ).fetchall()


def get_sample(conn, standard_id, *, lock=False):
    statement = "SELECT * FROM standard_samples WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (standard_id,)).fetchone()


def find_sample_by_piece(conn, piece_id, run_id=None, plan_id=None, *, lock=False):
    clauses = ["s.piece_id=%s"]
    args: list = [piece_id]
    if run_id is not None:
        clauses.append("s.run_id=%s")
        args.append(run_id)
    if plan_id is not None:
        clauses.append("EXISTS (SELECT 1 FROM standard_plan_items i WHERE i.plan_id=%s AND i.standard_id=s.id)")
        args.append(plan_id)
    statement = f"SELECT s.* FROM standard_samples s WHERE {' AND '.join(clauses)} ORDER BY s.created_at DESC"
    if lock:
        statement += " FOR UPDATE"
    rows = conn.execute(statement, tuple(args)).fetchall()
    return rows


def list_standards(conn, *, run_id=None, plan_id=None, family_code=None, limit=200, offset=0):
    clauses = []
    args: list = []
    if run_id is not None:
        clauses.append("s.run_id=%s"); args.append(run_id)
    if plan_id is not None:
        clauses.append("EXISTS (SELECT 1 FROM standard_plan_items i WHERE i.plan_id=%s AND i.standard_id=s.id)")
        args.append(plan_id)
    if family_code is not None:
        clauses.append("s.family_code=%s"); args.append(family_code)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    args.extend((limit, offset))
    return conn.execute(
        f"""SELECT s.id, s.run_id, s.dataset_id, s.piece_id, s.family_code, s.created_at,
                   (SELECT min(d.damaged_at) FROM damage_reports d WHERE d.standard_id=s.id) AS earliest_damaged_at,
                   (SELECT count(*) FROM damage_reports d WHERE d.standard_id=s.id) AS damage_count
            FROM standard_samples s{where}
            ORDER BY s.created_at DESC, s.id DESC LIMIT %s OFFSET %s""",
        tuple(args),
    ).fetchall()


# ---------------------------------------------------------------- damage

def insert_damage(conn, *, standard_id, reporter_id, damaged_at, reported_at, note):
    return conn.execute(
        """INSERT INTO damage_reports (id, standard_id, reporter_id, damaged_at, reported_at, note)
           VALUES (%s,%s,%s,%s,%s,%s)
           RETURNING id, standard_id, reporter_id, damaged_at, reported_at, note, created_at""",
        (uuid4(), standard_id, reporter_id, damaged_at, reported_at, note),
    ).fetchone()


def list_damage_for_standards(conn, standard_ids):
    if not standard_ids:
        return []
    return conn.execute(
        """SELECT id, standard_id, reporter_id, damaged_at, reported_at, note, created_at
           FROM damage_reports WHERE standard_id = ANY(%s)
           ORDER BY standard_id, damaged_at, id""",
        (list(standard_ids),),
    ).fetchall()


def list_damage_reports(conn, limit, offset):
    return conn.execute(
        """SELECT d.id, d.standard_id, d.reporter_id, d.damaged_at, d.reported_at, d.note,
                  d.created_at, s.piece_id AS standard_piece_id, s.run_id, s.family_code,
                  u.username AS reporter
           FROM damage_reports d
           JOIN standard_samples s ON s.id = d.standard_id
           LEFT JOIN users u ON u.id = d.reporter_id
           ORDER BY d.created_at DESC, d.id DESC LIMIT %s OFFSET %s""",
        (limit, offset),
    ).fetchall()


def affected_sign_ids(conn, standard_id):
    return [row["sign_id"] for row in conn.execute(
        "SELECT DISTINCT sign_id FROM sign_comparisons WHERE standard_id=%s ORDER BY sign_id",
        (standard_id,),
    ).fetchall()]


# ---------------------------------------------------------------- signs

def insert_sign(conn, *, plan_id, run_id, inspector_id, signed_at, status, note):
    return conn.execute(
        """INSERT INTO inspection_signs (id, plan_id, run_id, inspector_id, signed_at, status, note)
           VALUES (%s,%s,%s,%s,%s,%s,%s)
           RETURNING id, plan_id, run_id, inspector_id, signed_at, status, note, created_at""",
        (uuid4(), plan_id, run_id, inspector_id, signed_at, status, note),
    ).fetchone()


def insert_comparisons(conn, sign_id, rows):
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO sign_comparisons (sign_id, piece_id, standard_id, family_code, distance, within_line)
               VALUES (%s,%s,%s,%s,%s,%s)
               ON CONFLICT (sign_id, piece_id, standard_id) DO NOTHING""",
            [(sign_id, row["piece_id"], row["standard_id"], row["family_code"],
              row["distance"], row["within_line"]) for row in rows],
        )


def replace_piece_results(conn, sign_id, results):
    conn.execute("DELETE FROM sign_piece_results WHERE sign_id=%s", (sign_id,))
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO sign_piece_results
               (sign_id, piece_id, verdict, compared_count, intact_at_sign_count, required, evaluated_at)
               VALUES (%s,%s,%s,%s,%s,%s,now())""",
            [(sign_id, r["piece_id"], r["verdict"], r["compared_count"],
              r["intact_at_sign_count"], r["required"]) for r in results],
        )


def update_sign_status(conn, sign_id, status):
    conn.execute("UPDATE inspection_signs SET status=%s WHERE id=%s", (status, sign_id))


def get_sign(conn, sign_id, *, lock=False):
    statement = f"SELECT {SIGN_SUMMARY} FROM inspection_signs s LEFT JOIN users u ON u.id=s.inspector_id WHERE s.id=%s"
    if lock:
        statement += " FOR UPDATE OF s"
    return conn.execute(statement, (sign_id,)).fetchone()


def list_signs(conn, *, plan_id=None, status=None, limit=30, offset=0):
    clauses = []
    args: list = []
    if plan_id is not None:
        clauses.append("s.plan_id=%s"); args.append(plan_id)
    if status is not None:
        clauses.append("s.status=%s"); args.append(status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    args.extend((limit, offset))
    return conn.execute(
        f"""SELECT {SIGN_SUMMARY},
                   (SELECT count(*) FROM sign_comparisons c WHERE c.sign_id=s.id) AS comparison_rows,
                   (SELECT count(*) FROM sign_piece_results r WHERE r.sign_id=s.id AND r.verdict='returned') AS returned_pieces
            FROM inspection_signs s LEFT JOIN users u ON u.id=s.inspector_id
            {where} ORDER BY s.created_at DESC, s.id DESC LIMIT %s OFFSET %s""",
        tuple(args),
    ).fetchall()


def get_sign_comparisons(conn, sign_id):
    return conn.execute(
        """SELECT c.id, c.sign_id, c.piece_id AS piece_id, c.standard_id, c.family_code,
                  c.distance, c.within_line, c.created_at,
                  s.piece_id AS standard_piece_id, s.run_id AS standard_run_id
           FROM sign_comparisons c
           JOIN standard_samples s ON s.id = c.standard_id
           WHERE c.sign_id=%s
           ORDER BY c.id""",
        (sign_id,),
    ).fetchall()


# ---------------------------------------------------------------- recheck queue

def upsert_recheck(conn, *, plan_id, run_id, piece_id, source_sign_id, reason):
    return conn.execute(
        """INSERT INTO recheck_queue (plan_id, run_id, piece_id, source_sign_id, reason, status)
           VALUES (%s,%s,%s,%s,%s,'pending')
           ON CONFLICT (source_sign_id, piece_id) DO UPDATE
             SET status='pending', resolved_at=NULL, reason=EXCLUDED.reason
           RETURNING id, piece_id, source_sign_id, status""",
        (plan_id, run_id, piece_id, source_sign_id, reason),
    ).fetchone()


def resolve_recheck_for_piece(conn, piece_id, run_id=None):
    if run_id is None:
        return conn.execute(
            """UPDATE recheck_queue SET status='resolved', resolved_at=now()
               WHERE piece_id=%s AND status='pending' RETURNING id""",
            (piece_id,),
        ).fetchall()
    return conn.execute(
        """UPDATE recheck_queue SET status='resolved', resolved_at=now()
           WHERE piece_id=%s AND run_id=%s AND status='pending' RETURNING id""",
        (piece_id, run_id),
    ).fetchall()


def list_recheck_queue(conn, status=None, limit=100, offset=0, run_id=None, plan_id=None):
    clauses = []
    args: list = []
    if status is not None:
        clauses.append("q.status=%s"); args.append(status)
    if run_id is not None:
        clauses.append("q.run_id=%s"); args.append(run_id)
    if plan_id is not None:
        clauses.append("q.plan_id=%s"); args.append(plan_id)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    args.extend((limit, offset))
    return conn.execute(
        f"""SELECT q.*, u.username AS source_inspector
           FROM recheck_queue q
           LEFT JOIN inspection_signs s ON s.id=q.source_sign_id
           LEFT JOIN users u ON u.id=s.inspector_id
           {where} ORDER BY q.created_at DESC, q.id DESC LIMIT %s OFFSET %s""",
        tuple(args),
    ).fetchall()
