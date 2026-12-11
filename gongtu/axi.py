"""AXI image identity, original-raster boxes, and base-model grounding."""

import re
from typing import Annotated, Literal

from pydantic import Field, RootModel, StringConstraints, ValidationError, model_validator

from .contracts import Contract, Identity, Inspection, Remark, Side

Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Pixel = Annotated[int, Field(ge=0, strict=True)]
Box = tuple[Pixel, Pixel, Pixel, Pixel]
Category = Literal["void", "bridge", "insufficient_solder", "suspected_open", "other"]
AXI_METADATA = ("image_id", "view", "image_scope", "provenance", "source_ref")


class AXIImport(Inspection):
    stage: Literal["AXI"] = "AXI"
    location: Identity
    image_id: Identity
    view: Literal["top_down", "oblique", "cross_section", "unspecified"]
    image_scope: Literal["whole_board", "local_field"]
    provenance: Literal["device_export", "research_sample"]
    source_ref: Identity | None = None

    @model_validator(mode="after")
    def require_sample_reference(self):
        if self.provenance == "research_sample" and not self.source_ref:
            raise ValueError("研究样例须注明数据出处")
        return self


class AXIImageIdentity(Contract):
    board_id: Identity
    side: Side
    location: Identity
    image_sha256: Digest


class AXILocation(AXIImageIdentity):
    origin: Literal["device", "manual"]
    origin_ref: Identity
    category: Category
    box: Box
    note: Remark


class AXIReview(AXIImageIdentity):
    reviewer: Identity
    decision: Literal["confirmed_defect", "false_call", "reinspect"]
    note: Remark
    expected_revision: int = Field(ge=0, strict=True)


class ModelBox(Contract):
    category: Category
    bbox_2d: Box
    note: Annotated[str, StringConstraints(min_length=1, max_length=240)]


class ModelBoxes(RootModel):
    root: Annotated[list[ModelBox], Field(max_length=4)]


class InvalidBox(ValueError):
    """A box is degenerate or falls outside its declared raster."""


def check_box(box, width, height):
    x1, y1, x2, y2 = box
    if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
        raise InvalidBox("定位框须正向且完全位于原图边界内")


GROUNDING_SYSTEM = (
    "你对单张电子装联 X 射线图做可疑区域定位。仅描述图中可见的对比异常，"
    "把候选当作待人审线索，不能用它证明缺陷、标准阈值、空洞率或放行。"
)
GROUNDING_PROMPT = (
    "在这张原方向全幅预览中找至多 4 个可见可疑焊点区域。单个位置无法区分缺陷与投影时，"
    "如仍有可见异常，category 用 other，note 写明观察和不确定性；没有可疑区域返回 []。"
    "只输出 JSON 数组。每项给 category（void、bridge、insufficient_solder、suspected_open 或 other）、"
    "bbox_2d（归一化到 0 至 1000 的整数 [x1,y1,x2,y2]，左上起点）、note（简短中文）。"
)


def model_locations(result, width, height):
    if result.get("finish_reason") == "length":
        raise InvalidBox("基座定位回复被截断，未保存候选")
    response = result["answer"].strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", response, re.DOTALL | re.IGNORECASE)
    try:
        parsed = ModelBoxes.model_validate_json(fence[1] if fence else response)
        locations = []
        for item in parsed.root:
            x1, y1, x2, y2 = item.bbox_2d
            check_box(item.bbox_2d, 1000, 1000)
            box = [x1 * width // 1000, y1 * height // 1000,
                   (x2 * width + 999) // 1000, (y2 * height + 999) // 1000]
            locations.append({
                "category": item.category, "box": box, "note": item.note,
                "origin": "base_model", "origin_ref": result["model"],
                "model_revision": result.get("revision"), "normalized_box": list(item.bbox_2d),
            })
        return locations
    except (ValidationError, InvalidBox) as error:
        raise InvalidBox("基座定位回复的格式或坐标无效，未保存候选") from error
