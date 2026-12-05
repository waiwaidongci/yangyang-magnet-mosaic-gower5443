"""Input contract for 拼装体验馆磁吸块拆展分篮."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-magnet-mosaic-gower'
TITLE = '拼装体验馆磁吸块拆展分篮'
METHOD = 'Gower 混合距离层次聚类'
TEAM = '柳岸实物拼装馆五人拆展组，负责体验墙版样的拆件回收'
WORKFLOW = '下墙样片含磁接、材质、形状和厚度等混合记录。按图案名归篮会混入不同厚度的组件，过早分得太细又占走回收篮，特殊连接件要留人工核对。'
DOWNSTREAM = '按可拆卸件的回收兼容画像发布分篮建议，用可用篮数覆盖主要类别，向复拣台交出未入篮部件。'
RESOURCE = 'interactive-magnet-recovery-pieces'
SAMPLE_FILE = 'liuan-magnet-stripout-M17.csv'
MIN_ROWS = 35


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    wall_panel: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    coupling: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    material: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    shape_group: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    thickness_mm: float = Field(ge=1, le=45)
    width_mm: float = Field(ge=5, le=300)
    detachable: int = Field(ge=0, le=1)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    cut_distance: float = Field(0.26, ge=0.12, le=0.45)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows


RULE = {"metric": 'holdout_compatible_share', "operator": '>=', "threshold": 0.72,
        "success_action": 'release_magnet_sort_baskets', "fallback_action": 'check_mixed_connector_piece_cards'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
