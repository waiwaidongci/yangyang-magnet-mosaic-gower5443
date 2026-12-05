"""复拣台标样工作流：选样计划、补借、签验、报损追查与回读。

所有写操作在单个 PostgreSQL 事务内完成，并对涉及的标样行 ``FOR UPDATE``
加锁，使“签验写入”与“报损登记”并发时的判定可串行化；回读一律由不可变比对
记录与报损台账按实际损坏时间实时重算。
"""
import time
from datetime import datetime
from uuid import UUID

import psycopg

from src.database import pool
from src.domain import standards as rules
from src.domain.algorithm import build_fit_context
from src.domain.contract import Parameters
from src.enums import RunState, Verdict
from src.errors import Problem
from src.models import audit, datasets, runs, standards as store

REQUIRED = rules.REQUIRED_STANDARDS
RETRY_ERRORS = (
    psycopg.errors.DeadlockDetected,
    psycopg.errors.SerializationFailure,
    psycopg.errors.LockNotAvailable,
)


# --------------------------------------------------------------------------- helpers

def _run_context(conn, run_id: UUID):
    run = runs.require_run(conn, run_id)
    review = runs.fetch_review(conn, run_id)
    if review is None or review["verdict"] != Verdict.APPROVE.value:
        raise Problem(409, "run_not_approved", "标样选样只能沿用审核通过（approve）的获批分群。")
    if run["state"] != RunState.SUCCEEDED or not run.get("report"):
        raise Problem(409, "run_not_succeeded", "获批分群的运行结果尚未成功保存。")
    dataset = datasets.retrieve(conn, run["dataset_id"])
    if dataset is None:
        raise Problem(404, "dataset_missing", "分群对应的观测批次不存在。")
    parameters = Parameters.model_validate(run["parameters"])
    try:
        ctx = build_fit_context(dataset["rows"], parameters.cut_distance)
    except ValueError as error:
        raise Problem(409, "cluster_scale_unavailable", f"获批分群的距离尺度无法重建：{error}") from None
    return run, dataset, parameters, ctx


def _damage_by_piece(conn, run_id: UUID) -> dict[str, list[dict]]:
    rows = conn.execute(
        """SELECT s.piece_id AS piece_id, d.id AS report_id, d.damaged_at,
                  d.reported_at, d.note
           FROM standard_samples s
           LEFT JOIN damage_reports d ON d.standard_id = s.id
           WHERE s.run_id=%s
           ORDER BY s.piece_id, d.damaged_at, d.id""",
        (run_id,),
    ).fetchall()
    result: dict[str, list[dict]] = {}
    for row in rows:
        if row["report_id"] is None:
            continue
        result.setdefault(row["piece_id"], []).append({
            "id": str(row["report_id"]), "damaged_at": row["damaged_at"],
            "reported_at": row["reported_at"], "note": row["note"] or "",
        })
    return result


def _damage_by_standard(conn, standard_ids) -> dict[str, list[dict]]:
    events = store.list_damage_for_standards(conn, standard_ids)
    result: dict[str, list[dict]] = {str(sid): [] for sid in standard_ids}
    for event in events:
        result.setdefault(str(event["standard_id"]), []).append({
            "id": str(event["id"]), "damaged_at": event["damaged_at"],
            "reported_at": event["reported_at"], "note": event["note"] or "",
        })
    return result


def _intact_now(events: list[dict], now: datetime) -> bool:
    return rules.intact_at([event["damaged_at"] for event in events], now)


def _slot_index(ctx) -> dict[str, tuple[int, int]]:
    """standard observation piece id -> (approved family index, reference slot)."""
    mapping: dict[str, tuple[int, int]] = {}
    for family_index, slots in enumerate(ctx.group_slots):
        for slot in slots:
            mapping[ctx.rows[int(ctx.reference[slot])]["id"]] = (family_index, int(slot))
    return mapping


def _compute_selection(ctx, pending_ids: list[str], damage_by_piece: dict[str, list[dict]],
                      now: datetime, required: int = REQUIRED):
    """Exact minimum double-cover over currently intact approved-family fit pieces."""
    slot_map = _slot_index(ctx)
    selection_by_family: dict[str, list[str]] = {}
    coverage: list[dict] = []
    unsatisfied: list[str] = []
    family_meta: list[dict] = []
    total = 0

    pending_by_family: dict[int, list[str]] = {}
    for pid in pending_ids:
        pending_by_family.setdefault(ctx.family_index_for_piece(pid), []).append(pid)

    for family_index, code in enumerate(ctx.family_codes):
        family_pending = pending_by_family.get(family_index, [])
        slots = ctx.family_standard_slots(family_index)
        all_candidate_pieces = [ctx.rows[int(ctx.reference[slot])]["id"] for slot in slots]
        intact_candidates = [
            pid for pid in all_candidate_pieces
            if _intact_now(damage_by_piece.get(pid, []), now)
        ]
        covers: dict[str, list[str]] = {}
        pair_distances: dict[tuple[str, str], float] = {}
        for pid in family_pending:
            prow = ctx.row_index(pid)
            within: list[str] = []
            for slot in slots:
                cpid = ctx.rows[int(ctx.reference[slot])]["id"]
                if cpid not in intact_candidates or cpid == pid:
                    continue
                distance = ctx.pairwise_distance(prow, slot)
                pair_distances[(pid, cpid)] = distance
                if distance <= ctx.cut_distance:
                    within.append(cpid)
            covers[pid] = within
        solution = rules.minimum_multi_cover(family_pending, intact_candidates, covers, required)
        selection_by_family[code] = list(solution.selected)
        total += solution.minimum_count or 0
        if not solution.feasible:
            unsatisfied.extend(solution.unsatisfied)
        for pid in family_pending:
            chosen = solution.covering.get(pid, ())
            coverage.append({
                "piece_id": pid,
                "family_code": code,
                "required": required,
                "available_within_line": solution.available_counts.get(pid, 0),
                "covering_standard_ids": list(chosen),
                "covering_distances": [
                    {"standard_piece_id": sid,
                     "distance": round(pair_distances[(pid, sid)], 6)}
                    for sid in chosen
                ],
                "feasible": pid not in solution.unsatisfied,
            })
        family_meta.append({
            "family_code": code,
            "fit_piece_count": len(all_candidate_pieces),
            "intact_candidate_count": len(intact_candidates),
            "pending_count": len(family_pending),
            "minimum_standard_count": solution.minimum_count,
            "unsatisfied": list(solution.unsatisfied),
        })
    return {
        "selection_by_family": selection_by_family,
        "coverage": coverage,
        "unsatisfied": unsatisfied,
        "family_meta": family_meta,
        "minimum_count": total,
        "slot_map": slot_map,
    }


def _with_write(action):
    """Run a write transaction with bounded retries for concurrency serialization."""
    last_error = None
    for attempt in range(4):
        try:
            with pool.connection() as conn:
                return action(conn)
        except RETRY_ERRORS as error:  # pragma: no cover - exercised under real contention
            last_error = error
            time.sleep(0.02 * (attempt + 1))
    raise last_error  # type: ignore[misc]


# --------------------------------------------------------------------------- plan read model

def plan_detail(plan_id: UUID) -> dict:
    with pool.connection() as conn:
        plan = store.get_plan(conn, plan_id)
        if plan is None:
            raise Problem(404, "plan_missing", "标样借用计划不存在。")
        items = store.list_plan_items(conn, plan_id)
        damage_by_standard = _damage_by_standard(conn, [item["standard_id"] for item in items])
        creator = conn.execute(
            "SELECT username FROM users WHERE id=%s", (plan["created_by"],),
        ).fetchone()
        damage_by_piece = _damage_by_piece(conn, plan["run_id"])
    now = rules.now_utc()

    standards_payload = []
    intact_by_piece: dict[str, bool] = {}
    for item in items:
        events = damage_by_standard.get(str(item["standard_id"]), [])
        intact_now = rules.intact_at([event["damaged_at"] for event in events], now)
        intact_by_piece[item["piece_id"]] = intact_now
        standards_payload.append({
            "standard_id": str(item["standard_id"]),
            "piece_id": item["piece_id"],
            "family_code": item["family_code"],
            "origin": item["origin"],
            "added_at": item["added_at"].isoformat() if item.get("added_at") else None,
            "added_by": str(item["added_by"]) if item.get("added_by") else None,
            "intact_now": intact_now,
            "damage_reports": [
                {
                    "id": event["id"],
                    "damaged_at": event["damaged_at"].isoformat() if isinstance(event["damaged_at"], datetime) else event["damaged_at"],
                    "reported_at": event["reported_at"].isoformat() if isinstance(event.get("reported_at"), datetime) else event.get("reported_at"),
                    "note": event.get("note") or "",
                } for event in events
            ],
        })

    analysis = plan["analysis"] or {}
    coverage = []
    for row in analysis.get("coverage", []):
        enriched = dict(row)
        enriched["covering_standards"] = [
            {
                "standard_piece_id": dist["standard_piece_id"],
                "distance": dist["distance"],
                "intact_now": intact_by_piece.get(dist["standard_piece_id"], True),
            }
            for dist in row.get("covering_distances", [])
        ]
        coverage.append(enriched)

    return {
        "id": str(plan["id"]),
        "run_id": str(plan["run_id"]),
        "dataset_id": str(plan["dataset_id"]),
        "status": plan["status"],
        "feasible": plan["feasible"],
        "pending_scope": plan["pending_scope"],
        "pending_piece_ids": list(plan["pending_piece_ids"]),
        "required_per_piece": plan["required_per_piece"],
        "cut_distance": plan["cut_distance"],
        "minimum_standard_count": plan["minimum_standard_count"],
        "note": plan["note"] or "",
        "created_by": str(plan["created_by"]) if plan.get("created_by") else None,
        "created_by_username": creator["username"] if creator else None,
        "created_at": plan["created_at"].isoformat(),
        "standards": standards_payload,
        "coverage": coverage,
        "families": analysis.get("family_meta", []),
        "selected_by_family": analysis.get("selection_by_family", {}),
        "unsatisfied_piece_ids": analysis.get("unsatisfied", []),
        "current_intact_standard_piece_ids": sorted(pid for pid, ok in intact_by_piece.items() if ok),
    }


def list_plans(limit: int, offset: int, run_id: UUID | None = None) -> list[dict]:
    with pool.connection() as conn:
        rows = store.list_plans(conn, limit, offset, run_id=run_id)
    return [
        {
            "id": str(row["id"]), "run_id": str(row["run_id"]), "dataset_id": str(row["dataset_id"]),
            "status": row["status"], "feasible": row["feasible"], "pending_scope": row["pending_scope"],
            "pending_piece_count": len(row["pending_piece_ids"]),
            "required_per_piece": row["required_per_piece"], "cut_distance": row["cut_distance"],
            "minimum_standard_count": row["minimum_standard_count"],
            "note": row["note"] or "", "created_at": row["created_at"].isoformat(),
        } for row in rows
    ]


# --------------------------------------------------------------------------- plan creation / supplements

def create_plan(data, actor_id: UUID) -> dict:
    now = rules.now_utc()

    def action(conn):
        run, dataset, parameters, ctx = _run_context(conn, data.run_id)
        if data.piece_ids:
            pending_ids = list(dict.fromkeys(data.piece_ids))
            unknown = [pid for pid in pending_ids if pid not in ctx.id_to_row]
            if unknown:
                raise Problem(422, "unknown_piece", f"待检件不在获批批次中：{', '.join(unknown[:5])}")
            scope = "explicit"
        else:
            pending_ids = list((run["report"] or {}).get("handoff", {}).get("review_ids", []))
            scope = "manual_sort"
            if not pending_ids:
                raise Problem(409, "no_manual_pieces", "获批交接没有需要复拣的待检件，可显式提供 piece_ids。")

        damage_by_piece = _damage_by_piece(conn, data.run_id)
        computed = _compute_selection(ctx, pending_ids, damage_by_piece, now, REQUIRED)
        feasible = not computed["unsatisfied"]
        status = rules.PLAN_READY if feasible else rules.PLAN_BLOCKED
        analysis = {
            "required_per_piece": REQUIRED,
            "cut_distance": ctx.cut_distance,
            "selection_by_family": computed["selection_by_family"],
            "coverage": computed["coverage"],
            "family_meta": computed["family_meta"],
            "unsatisfied": computed["unsatisfied"],
            "scale_ranges": ctx.numeric_ranges(),
        }
        plan = store.insert_plan(
            conn, run_id=run["id"], dataset_id=run["dataset_id"], created_by=actor_id,
            status=status, pending_scope=scope, pending_piece_ids=pending_ids, required=REQUIRED,
            cut_distance=ctx.cut_distance, minimum_count=computed["minimum_count"],
            feasible=feasible, analysis=analysis, note=data.note or "",
        )
        added = 0
        if feasible:
            for family_code, piece_ids in computed["selection_by_family"].items():
                for pid in piece_ids:
                    sample = store.upsert_sample(
                        conn, run_id=run["id"], dataset_id=run["dataset_id"],
                        piece_id=pid, family_code=family_code,
                    )
                    store.add_plan_item(conn, plan["id"], sample["id"], rules.ORIGIN_SELECTED, actor_id)
                    added += 1
        audit.record(
            conn, actor_id,
            "standards.plan_created" if feasible else "standards.plan_blocked",
            plan["id"],
            {"run_id": str(run["id"]), "scope": scope, "pending": len(pending_ids),
             "selected": added, "unsatisfied": computed["unsatisfied"]},
        )
        return str(plan["id"]), feasible

    plan_id, feasible = _with_write(action)
    payload = plan_detail(UUID(plan_id))
    if not feasible:
        raise Problem(
            409, "coverage_infeasible",
            "至少一件待检件凑不齐两块同族且在距离线内的完好标样，按规则不开检。",
            extra={"plan": payload, "unsatisfied_piece_ids": payload["unsatisfied_piece_ids"]},
        )
    return payload


def add_supplements(plan_id: UUID, data, actor_id: UUID) -> dict:
    now = rules.now_utc()

    def action(conn):
        plan = store.get_plan(conn, plan_id, lock=True)
        if plan is None:
            raise Problem(404, "plan_missing", "标样借用计划不存在。")
        if plan["status"] != rules.PLAN_READY:
            raise Problem(409, "plan_blocked", "计划尚未凑齐双标样覆盖，不能通过补借使其变为可开检。")
        run, _dataset, _params, ctx = _run_context(conn, plan["run_id"])
        pending_ids = list(plan["pending_piece_ids"])
        damage_by_piece = _damage_by_piece(conn, plan["run_id"])
        existing_items = store.list_plan_items(conn, plan_id)
        existing_pieces = {item["piece_id"] for item in existing_items}
        slot_map = _slot_index(ctx)
        pending_families = {ctx.family_index_for_piece(pid) for pid in pending_ids}

        explicit = list(dict.fromkeys(data.piece_ids or []))
        additions: list[tuple[str, str]] = []  # (piece_id, family_code)
        if explicit:
            for pid in explicit:
                if pid not in slot_map:
                    raise Problem(422, "standard_not_fit", f"补借件 {pid} 不是获批分群的拟合件。")
                family_index, _slot = slot_map[pid]
                if family_index not in pending_families:
                    raise Problem(422, "family_mismatch", f"补借件 {pid} 与本计划待检件不同族。")
                if not _intact_now(damage_by_piece.get(pid, []), now):
                    raise Problem(422, "standard_damaged", f"补借件 {pid} 已有实际损坏记录，不能作为完好标样借入。")
                if pid not in existing_pieces:
                    additions.append((pid, ctx.family_codes[family_index]))
        else:
            computed = _compute_selection(ctx, pending_ids, damage_by_piece, now, plan["required_per_piece"])
            for family_code, piece_ids in computed["selection_by_family"].items():
                for pid in piece_ids:
                    if pid not in existing_pieces:
                        additions.append((pid, family_code))

        added_rows = []
        for pid, family_code in additions:
            sample = store.upsert_sample(
                conn, run_id=plan["run_id"], dataset_id=plan["dataset_id"],
                piece_id=pid, family_code=family_code,
            )
            item = store.add_plan_item(conn, plan_id, sample["id"], rules.ORIGIN_SUPPLEMENTAL, actor_id)
            added_rows.append({"standard_id": str(sample["id"]), "piece_id": pid,
                               "family_code": family_code, "origin": item["origin"]})
        audit.record(conn, actor_id, "standards.supplements_borrowed", plan_id,
                     {"added": added_rows, "note": data.note or ""})
        return added_rows

    added = _with_write(action)
    payload = plan_detail(plan_id)
    payload["supplements_added"] = added
    return payload


# --------------------------------------------------------------------------- sign read model

def _sign_payload(conn, sign_row) -> dict:
    comparisons = store.get_sign_comparisons(conn, sign_row["id"])
    standard_ids = list({row["standard_id"] for row in comparisons})
    damage_events = _damage_by_standard(conn, standard_ids)
    now = rules.now_utc()
    eval_comparisons = [
        {
            "piece_id": row["piece_id"],
            "standard_id": str(row["standard_id"]),
            "standard_piece_id": row["standard_piece_id"],
            "family_code": row["family_code"],
            "distance": float(row["distance"]),
            "within_line": bool(row["within_line"]),
        }
        for row in comparisons
    ]
    evaluation = rules.evaluate_sign(
        signed_at=sign_row["signed_at"], comparisons=eval_comparisons,
        damage_by_standard=damage_events, now=now,
        required=sign_row.get("required_per_piece") or REQUIRED,
    )
    # sign_row from get_sign/list does not include required_per_piece; fetch via plan if absent.
    header = {
        "id": str(sign_row["id"]),
        "plan_id": str(sign_row["plan_id"]),
        "run_id": str(sign_row["run_id"]),
        "inspector_id": str(sign_row["inspector_id"]) if sign_row.get("inspector_id") else None,
        "inspector": sign_row.get("inspector"),
        "signed_at": sign_row["signed_at"].isoformat() if isinstance(sign_row["signed_at"], datetime) else sign_row["signed_at"],
        "note": sign_row.get("note") or "",
        "created_at": sign_row["created_at"].isoformat() if isinstance(sign_row["created_at"], datetime) else sign_row["created_at"],
        "stored_status": sign_row["status"],
    }
    return {**header, **evaluation.to_dict()}


def sign_detail(sign_id: UUID) -> dict:
    with pool.connection() as conn:
        sign_row = store.get_sign(conn, sign_id)
        if sign_row is None:
            raise Problem(404, "sign_missing", "签验记录不存在。")
        plan = store.get_plan(conn, sign_row["plan_id"])
        sign_row = dict(sign_row)
        sign_row["required_per_piece"] = plan["required_per_piece"] if plan else REQUIRED
        return _sign_payload(conn, sign_row)


def list_signs(plan_id: UUID | None, status: str | None, limit: int, offset: int) -> dict:
    with pool.connection() as conn:
        rows = store.list_signs(conn, plan_id=plan_id, status=status, limit=limit, offset=offset)
    return {
        "items": [
            {
                "id": str(row["id"]), "plan_id": str(row["plan_id"]), "run_id": str(row["run_id"]),
                "inspector": row.get("inspector"),
                "signed_at": row["signed_at"].isoformat() if isinstance(row["signed_at"], datetime) else row["signed_at"],
                "status": row["status"], "note": row.get("note") or "",
                "comparison_rows": row["comparison_rows"], "returned_pieces": row["returned_pieces"],
                "created_at": row["created_at"].isoformat() if isinstance(row["created_at"], datetime) else row["created_at"],
            } for row in rows
        ],
        "limit": limit, "offset": offset,
    }


# --------------------------------------------------------------------------- create sign

def create_sign(data, actor_id: UUID) -> dict:
    signed_at = rules.ensure_utc(data.signed_at) or rules.now_utc()

    def action(conn):
        plan = store.get_plan(conn, data.plan_id, lock=True)
        if plan is None:
            raise Problem(404, "plan_missing", "标样借用计划不存在。")
        if plan["status"] != rules.PLAN_READY:
            raise Problem(409, "plan_not_ready", "计划未凑齐两块同族标样，不能开检签验。")
        run_row = runs.require_run(conn, plan["run_id"])
        dataset = datasets.retrieve(conn, run_row["dataset_id"])
        parameters = Parameters.model_validate(run_row["parameters"])
        ctx = build_fit_context(dataset["rows"], parameters.cut_distance)

        pending_ids = list(plan["pending_piece_ids"])
        pending_set = set(pending_ids)
        items = store.list_plan_items(conn, plan["id"])
        item_by_piece = {item["piece_id"]: item for item in items}
        slot_map = _slot_index(ctx)

        referenced_standard_ids = set()
        normalized: list[dict] = []
        for comp in data.comparisons:
            if comp.piece_id not in pending_set:
                raise Problem(422, "piece_not_in_plan", f"待检件 {comp.piece_id} 不在该计划的待检清单内。")
            pending_family = ctx.family_index_for_piece(comp.piece_id)
            seen: set[str] = set()
            for cpid in comp.standard_piece_ids:
                if cpid in seen:
                    continue
                seen.add(cpid)
                item = item_by_piece.get(cpid)
                if item is None:
                    raise Problem(422, "standard_not_borrowed",
                                   f"标样 {cpid} 不在本计划借用清单内；补借样须先登记并在本次签验中重新比过。")
                if cpid not in slot_map:
                    raise Problem(422, "standard_scale_missing", f"标样 {cpid} 无法在获批分群尺度中定位。")
                family_index, slot = slot_map[cpid]
                if family_index != pending_family:
                    raise Problem(422, "family_mismatch",
                                   f"待检件 {comp.piece_id} 与标样 {cpid} 不同族，不能作为同族标样。")
                distance = ctx.pairwise_distance(ctx.row_index(comp.piece_id), slot)
                if distance > parameters.cut_distance:
                    raise Problem(422, "comparison_outside_distance_line",
                                   f"比对 {comp.piece_id}~{cpid} 的 Gower 距离 {round(distance, 6)} "
                                   f"超过获批距离线 {parameters.cut_distance}，不能记为合格标样。")
                referenced_standard_ids.add(item["standard_id"])
                normalized.append({
                    "piece_id": comp.piece_id,
                    "standard_id": item["standard_id"],
                    "family_code": ctx.family_codes[family_index],
                    "distance": round(float(distance), 6),
                    "within_line": True,
                })

        # 与并发报损争抢同一批标样行锁，保证签验/报损判定顺序一致。
        store.lock_standards(conn, sorted(referenced_standard_ids, key=lambda value: str(value)))

        damage_events = _damage_by_standard(conn, list(referenced_standard_ids))
        evaluation = rules.evaluate_sign(
            signed_at=signed_at,
            comparisons=[{
                "piece_id": row["piece_id"], "standard_id": str(row["standard_id"]),
                "standard_piece_id": next(i["piece_id"] for i in items if i["standard_id"] == row["standard_id"]),
                "family_code": row["family_code"], "distance": row["distance"],
                "within_line": True,
            } for row in normalized],
            damage_by_standard=damage_events, now=rules.now_utc(),
            required=plan["required_per_piece"],
        )

        sign = store.insert_sign(
            conn, plan_id=plan["id"], run_id=plan["run_id"], inspector_id=actor_id,
            signed_at=signed_at, status=evaluation.status, note=data.note or "",
        )
        store.insert_comparisons(conn, sign["id"], normalized)
        store.replace_piece_results(conn, sign["id"], [
            {
                "piece_id": piece.piece_id, "verdict": piece.verdict,
                "compared_count": piece.compared_count,
                "intact_at_sign_count": piece.intact_at_sign_count,
                "required": piece.required,
            } for piece in evaluation.pieces
        ])
        for piece in evaluation.pieces:
            if piece.verdict == rules.VERDICT_RETURNED:
                store.upsert_recheck(
                    conn, plan_id=plan["id"], run_id=plan["run_id"], piece_id=piece.piece_id,
                    source_sign_id=sign["id"],
                    reason="fewer_than_two_intact_standards_at_sign_time",
                )
            else:
                store.resolve_recheck_for_piece(conn, piece.piece_id, plan["run_id"])
        audit.record(conn, actor_id, "sign.recorded", sign["id"], {
            "plan_id": str(plan["id"]), "status": evaluation.status,
            "pieces": len(evaluation.pieces), "recheck": evaluation.recheck_piece_ids,
            "comparisons": len(normalized), "signed_at": signed_at.isoformat(),
        })
        return str(sign["id"])

    sign_id = _with_write(action)
    return sign_detail(UUID(sign_id))


# --------------------------------------------------------------------------- damage report

def report_damage(data, actor_id: UUID) -> dict:
    damaged_at = rules.ensure_utc(data.damaged_at) or rules.now_utc()
    reported_at = rules.ensure_utc(data.reported_at) or rules.now_utc()

    def action(conn):
        sample = None
        if data.standard_id is not None:
            sample = store.get_sample(conn, data.standard_id, lock=True)
            if sample is None:
                raise Problem(404, "standard_missing", "标样台账中没有该标准样。")
        elif data.piece_id:
            matches = store.find_sample_by_piece(
                conn, data.piece_id, run_id=data.run_id, plan_id=data.plan_id, lock=True,
            )
            if not matches:
                # 允许直接按获批分群里的拟合件登记报损：先补建物理标样台账行。
                effective_run_id = data.run_id
                if effective_run_id is None and data.plan_id is not None:
                    plan_row = store.get_plan(conn, data.plan_id)
                    effective_run_id = plan_row["run_id"] if plan_row else None
                if effective_run_id is not None:
                    _run, dataset, _params, ctx = _run_context(conn, effective_run_id)
                    slot_map = _slot_index(ctx)
                    if data.piece_id not in slot_map:
                        raise Problem(404, "standard_missing",
                                      f"件 ID {data.piece_id} 不是该获批分群的完好拟合标样。")
                    family_index, _slot = slot_map[data.piece_id]
                    sample = store.upsert_sample(
                        conn, run_id=effective_run_id, dataset_id=dataset["id"],
                        piece_id=data.piece_id, family_code=ctx.family_codes[family_index],
                    )
                    sample = store.get_sample(conn, sample["id"], lock=True)
                else:
                    raise Problem(404, "standard_missing",
                                  f"找不到件 ID 为 {data.piece_id} 的标样台账记录，"
                                  "请携带 run_id/plan_id 或使用 standard_id。")
            elif len(matches) > 1:
                raise Problem(409, "standard_ambiguous",
                              "该件 ID 对应多块标样，请用 standard_id 或 run_id/plan_id 消歧。")
            else:
                sample = matches[0]
        else:
            raise Problem(422, "locator_required", "报损必须提供 standard_id 或 piece_id。")

        report = store.insert_damage(
            conn, standard_id=sample["id"], reporter_id=actor_id,
            damaged_at=damaged_at, reported_at=reported_at, note=data.note or "",
        )
        affected_ids = store.affected_sign_ids(conn, sample["id"])
        recomputed = []
        now = rules.now_utc()
        for sign_id in affected_ids:
            sign_row = store.get_sign(conn, sign_id, lock=True)
            comparisons = store.get_sign_comparisons(conn, sign_id)
            standard_ids = list({row["standard_id"] for row in comparisons})
            damage_map = _damage_by_standard(conn, standard_ids)
            plan = store.get_plan(conn, sign_row["plan_id"])
            evaluation = rules.evaluate_sign(
                signed_at=sign_row["signed_at"],
                comparisons=[{
                    "piece_id": row["piece_id"], "standard_id": str(row["standard_id"]),
                    "standard_piece_id": row["standard_piece_id"], "family_code": row["family_code"],
                    "distance": float(row["distance"]), "within_line": bool(row["within_line"]),
                } for row in comparisons],
                damage_by_standard=damage_map, now=now,
                required=plan["required_per_piece"] if plan else REQUIRED,
            )
            store.replace_piece_results(conn, sign_id, [
                {
                    "piece_id": piece.piece_id, "verdict": piece.verdict,
                    "compared_count": piece.compared_count,
                    "intact_at_sign_count": piece.intact_at_sign_count,
                    "required": piece.required,
                } for piece in evaluation.pieces
            ])
            store.update_sign_status(conn, sign_id, evaluation.status)
            for piece in evaluation.pieces:
                if piece.verdict == rules.VERDICT_RETURNED:
                    store.upsert_recheck(
                        conn, plan_id=sign_row["plan_id"], run_id=sign_row["run_id"],
                        piece_id=piece.piece_id, source_sign_id=sign_id,
                        reason="late_damage_traced_by_actual_damage_time",
                    )
            recomputed.append({"sign_id": str(sign_id), "status": evaluation.status,
                               "recheck_piece_ids": evaluation.recheck_piece_ids})
        audit.record(conn, actor_id, "standard.damage_reported", sample["id"], {
            "piece_id": sample["piece_id"], "damaged_at": damaged_at.isoformat(),
            "reported_at": reported_at.isoformat(), "affected_signs": [str(sid) for sid in affected_ids],
        })
        return {
            "damage_report": {
                "id": str(report["id"]), "standard_id": str(report["standard_id"]),
                "standard_piece_id": sample["piece_id"], "family_code": sample["family_code"],
                "damaged_at": report["damaged_at"].isoformat(),
                "reported_at": report["reported_at"].isoformat(),
                "note": report["note"] or "",
            },
            "affected_signs": recomputed,
        }

    return _with_write(action)


def list_damage_reports(limit: int, offset: int) -> list[dict]:
    with pool.connection() as conn:
        rows = store.list_damage_reports(conn, limit, offset)
    return [
        {
            "id": str(row["id"]), "standard_id": str(row["standard_id"]),
            "standard_piece_id": row["standard_piece_id"], "run_id": str(row["run_id"]),
            "family_code": row["family_code"], "reporter": row.get("reporter"),
            "damaged_at": row["damaged_at"].isoformat(),
            "reported_at": row["reported_at"].isoformat(),
            "note": row["note"] or "", "created_at": row["created_at"].isoformat(),
        } for row in rows
    ]


def list_standards(run_id: UUID | None, plan_id: UUID | None, family_code: str | None,
                   limit: int, offset: int) -> dict:
    with pool.connection() as conn:
        rows = store.list_standards(
            conn, run_id=run_id, plan_id=plan_id, family_code=family_code, limit=limit, offset=offset,
        )
        ids = [row["id"] for row in rows]
        damage_map = _damage_by_standard(conn, ids)
    now = rules.now_utc()
    items = []
    for row in rows:
        events = damage_map.get(str(row["id"]), [])
        items.append({
            "standard_id": str(row["id"]), "run_id": str(row["run_id"]),
            "dataset_id": str(row["dataset_id"]), "piece_id": row["piece_id"],
            "family_code": row["family_code"], "created_at": row["created_at"].isoformat(),
            "damage_count": row["damage_count"],
            "earliest_damaged_at": row["earliest_damaged_at"].isoformat() if row["earliest_damaged_at"] else None,
            "intact_now": rules.intact_at([event["damaged_at"] for event in events], now),
            "damage_reports": [
                {"id": event["id"],
                 "damaged_at": event["damaged_at"].isoformat() if isinstance(event["damaged_at"], datetime) else event["damaged_at"],
                 "reported_at": event["reported_at"].isoformat() if isinstance(event.get("reported_at"), datetime) else event.get("reported_at"),
                 "note": event.get("note") or ""}
                for event in events
            ],
        })
    return {"items": items, "limit": limit, "offset": offset}


def recheck_queue(status_filter: str | None, limit: int, offset: int,
                  run_id: UUID | None = None, plan_id: UUID | None = None) -> dict:
    with pool.connection() as conn:
        rows = store.list_recheck_queue(
            conn, status=status_filter, limit=limit, offset=offset, run_id=run_id, plan_id=plan_id,
        )
    return {
        "items": [
            {
                "id": row["id"], "plan_id": str(row["plan_id"]), "run_id": str(row["run_id"]),
                "piece_id": row["piece_id"], "source_sign_id": str(row["source_sign_id"]),
                "reason": row["reason"], "status": row["status"],
                "source_inspector": row.get("source_inspector"),
                "created_at": row["created_at"].isoformat(),
                "resolved_at": row["resolved_at"].isoformat() if row.get("resolved_at") else None,
            } for row in rows
        ],
        "limit": limit, "offset": offset,
    }
