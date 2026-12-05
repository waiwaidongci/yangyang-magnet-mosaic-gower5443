"""复拣台标样工作流 HTTP 接口。

主挂载前缀为 ``/api/reinspection``；同一组路由也挂在
``/api/recheck-bench``、``/api/recheck``、``/api/reference-standards``、
``/api/standards``、``/api/standard-samples`` 下，并提供
``/api/runs/{run_id}/standard-plans`` 嵌套入口与 ``/verifications``、
``/loss-reports``、``/physical-standards`` 同义路径。所有登录角色均可查看与
登记本站作业（演示环境的三账号即班组账号）。
"""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from src.schemas.standards import DamageReportInput, PlanCreate, SignCreate, SupplementInput
from src.security import current_user
from src.services import reinspection as service


router = APIRouter(tags=["复拣台标样"])
# 与既有 /api/runs/{run_id}/release/... 风格一致的嵌套入口。
nested_router = APIRouter(tags=["复拣台标样"])


class NestedPlanBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    piece_ids: list[str] | None = Field(default=None, min_length=1, max_length=5000)
    note: str = Field(default="", max_length=600)


@router.post("/plans", status_code=201, summary="按获批分群尺度求最少标样借用计划")
def create_plan(data: PlanCreate, user=Depends(current_user)):
    return service.create_plan(data, user["id"])


@router.get("/plans", summary="列出标样借用计划")
def list_plans(
    run_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return {"items": service.list_plans(limit, offset, run_id), "limit": limit, "offset": offset}


@router.get("/plans/{plan_id}", summary="回读计划：选样、覆盖与标样当前完好状态")
def get_plan(plan_id: UUID, _user=Depends(current_user)):
    return service.plan_detail(plan_id)


@router.post("/plans/{plan_id}/supplements", status_code=201, summary="补借标样（须在新签验中重新比过）")
def add_supplements(plan_id: UUID, data: SupplementInput, user=Depends(current_user)):
    return service.add_supplements(plan_id, data, user["id"])


@router.post("/signs", status_code=201, summary="签验：登记当场比过的合格标样并判定保留/退回")
def create_sign(data: SignCreate, user=Depends(current_user)):
    return service.create_sign(data, user["id"])


@router.get("/signs", summary="列出签验记录")
def list_signs(
    plan_id: UUID | None = None,
    status: Literal["retained", "partially_returned", "returned"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return service.list_signs(plan_id, status, limit, offset)


@router.get("/signs/{sign_id}", summary="回读原签：用过哪些样、当时与现在是否作数")
def get_sign(sign_id: UUID, _user=Depends(current_user)):
    return service.sign_detail(sign_id)


@router.post("/damage-reports", status_code=201, summary="登记报损（按实际损坏时间追查原签）")
def report_damage(data: DamageReportInput, user=Depends(current_user)):
    return service.report_damage(data, user["id"])


@router.get("/damage-reports", summary="列出报损记录")
def list_damage_reports(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return {"items": service.list_damage_reports(limit, offset), "limit": limit, "offset": offset}


@router.get("/standards", summary="标样台账与当前完好状态")
def list_standards(
    run_id: UUID | None = None,
    plan_id: UUID | None = None,
    family_code: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return service.list_standards(run_id, plan_id, family_code, limit, offset)


@router.get("/recheck-queue", summary="退回复检队列")
def recheck_queue(
    status: Literal["pending", "resolved"] | None = None,
    run_id: UUID | None = None,
    plan_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return service.recheck_queue(status, limit, offset, run_id, plan_id)


# ---------------------------------------------------------------------------
# 与既有 run 嵌套资源风格一致的入口：/api/runs/{run_id}/standard-plans
# ---------------------------------------------------------------------------


@nested_router.post("/runs/{run_id}/standard-plans", status_code=201,
                    summary="为指定获批分群创建最少标样计划")
def create_run_plan(run_id: UUID, data: NestedPlanBody, user=Depends(current_user)):
    return service.create_plan(
        PlanCreate(run_id=run_id, piece_ids=data.piece_ids, note=data.note), user["id"],
    )


@nested_router.get("/runs/{run_id}/standard-plans", summary="列出某获批分群的标样计划")
def list_run_plans(
    run_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return {"items": service.list_plans(limit, offset, run_id), "limit": limit, "offset": offset}


# 同义路径别名：签验也可称 verification，报损也可称 loss-report。
router.add_api_route(
    "/verifications", create_sign, methods=["POST"], status_code=201,
    summary="签验（/signs 的同义路径）",
)
router.add_api_route(
    "/verifications", list_signs, methods=["GET"],
    summary="签验列表（/signs 的同义路径）",
)
router.add_api_route(
    "/verifications/{sign_id}", get_sign, methods=["GET"],
    summary="回读原签（/signs/{id} 的同义路径）",
)
router.add_api_route(
    "/loss-reports", report_damage, methods=["POST"], status_code=201,
    summary="报损登记（/damage-reports 的同义路径）",
)
router.add_api_route(
    "/loss-reports", list_damage_reports, methods=["GET"],
    summary="报损列表（/damage-reports 的同义路径）",
)
router.add_api_route(
    "/physical-standards", list_standards, methods=["GET"],
    summary="实物标样台账（/standards 的同义路径）",
)
