"""请求结构：复拣台标样选样、补借、签验与报损。"""
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

PIECE_ID_PATTERN = r"^[A-Za-z0-9._-]+$"


class PlanCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    run_id: UUID
    # 不传时沿用获批分群交接里的 manual_sort 待检件；显式给出则按这些件选样。
    piece_ids: list[str] | None = Field(default=None, min_length=1, max_length=5000)
    note: str = Field(default="", max_length=600)


class SupplementInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # 显式补借的拟合件 ID；留空时按当前完好标样重新求最少覆盖并补齐缺口。
    piece_ids: list[str] | None = Field(default=None, min_length=1, max_length=5000)
    note: str = Field(default="", max_length=600)


class ComparisonInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    piece_id: str = Field(min_length=1, max_length=48, pattern=PIECE_ID_PATTERN)
    # 当场比过且合格的同族标样（用源观测批次里的拟合件 ID 表示）。
    standard_piece_ids: list[str] = Field(min_length=1, max_length=20)


class SignCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    plan_id: UUID
    signed_at: datetime | None = None
    note: str = Field(default="", max_length=600)
    comparisons: list[ComparisonInput] = Field(min_length=1, max_length=5000)


class DamageReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # 三种定位方式任选其一：标样台账 UUID；或源件 ID（可再带 run_id/plan_id 消歧）。
    standard_id: UUID | None = None
    piece_id: str | None = Field(default=None, min_length=1, max_length=48, pattern=PIECE_ID_PATTERN)
    run_id: UUID | None = None
    plan_id: UUID | None = None
    # 实际损坏时间（晚到报损按它追查）；缺省为登记时刻。
    damaged_at: datetime
    reported_at: datetime | None = None
    note: str = Field(default="", max_length=600)
