"""Request and quality-evidence contracts for one PCBA inspection event."""

import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, model_validator

Identity = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Stage = Literal["SPI", "AOI", "AXI", "ICT", "FCT"]
MachineResult = Literal["pass", "fail", "unknown"]
Side = Literal["top", "bottom"]
Remark = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


def timestamp(value):
    if isinstance(value, datetime) or (
        isinstance(value, str)
        and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})", value)
    ):
        return value
    raise ValueError("时间须为带时区的 ISO 8601 时间，例如 2026-12-10T09:14:00+08:00")


EventTime = Annotated[AwareDatetime, BeforeValidator(timestamp)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Measurement(Contract):
    feature: Identity
    unit: Identity
    value: Decimal = Field(allow_inf_nan=False, max_digits=18)
    lower: Decimal | None = Field(default=None, allow_inf_nan=False, max_digits=18)
    upper: Decimal | None = Field(default=None, allow_inf_nan=False, max_digits=18)

    @model_validator(mode="after")
    def ordered_limits(self):
        if self.lower is not None and self.upper is not None and self.lower > self.upper:
            raise ValueError("下限必须小于或等于上限")
        return self

    def evaluate(self) -> str:
        if self.lower is None and self.upper is None:
            return "no_limits"
        if self.lower is not None and self.value < self.lower:
            return "below_lower"
        if self.upper is not None and self.value > self.upper:
            return "above_upper"
        return "within_limits"


class Inspection(Contract):
    source: Identity
    event_id: Identity
    board_id: Identity
    lot: Identity | None = None
    stage: Stage
    side: Side
    location: Identity | None = None
    machine_result: MachineResult = "unknown"
    measurement: Measurement | None = None
    measurements: list[Measurement] = Field(default_factory=list, max_length=12)
    panel_id: Identity | None = None
    panel_position: Identity | None = None
    recipe_revision: Identity | None = None
    inspected_at: EventTime | None = None
    product_sn: Identity | None = None
    work_order: Identity | None = None
    equipment_id: Identity | None = None
    process: Identity | None = None

    @model_validator(mode="after")
    def consistent_measurements_and_panel(self):
        if self.measurement and self.measurements:
            raise ValueError("单项与多项测量只能提交一种")
        if len({m.feature for m in self.measurements}) != len(self.measurements):
            raise ValueError("同一事件的测量项名称必须唯一")
        if bool(self.panel_id) != bool(self.panel_position):
            raise ValueError("拼板号与拼板位必须同时提供")
        return self

    def measurement_checks(self):
        measurements = [self.measurement] if self.measurement else self.measurements
        return [item.model_dump(mode="json") | {"result": item.evaluate()} for item in measurements]


class Review(Contract):
    board_id: Identity
    event_id: Identity
    side: Literal["top", "bottom"]
    location: Identity | None = None
    reviewer: Identity
    decision: Literal["confirmed_defect", "false_call", "reinspect"]
    note: Remark
    expected_revision: int = Field(ge=0)


class WorkflowAction(Contract):
    board_id: Identity
    lot: Identity
    side: Side
    location: Identity
    expected_revision: int = Field(ge=0, strict=True)
    evidence_ref: Identity
    note: Remark


class AOIEvidence(WorkflowAction):
    source: Identity
    event_id: Identity
    observed_at: EventTime
    machine_result: MachineResult
    reviewer: Identity


class AOIReview(AOIEvidence):
    decision: Literal["confirmed_defect", "false_call", "reinspect"]


class Rework(WorkflowAction):
    work_order: Identity
    operator: Identity
    completed_at: EventTime


class Retest(AOIEvidence):
    coverage_complete: bool = Field(strict=True)
    decision: Literal["pass", "fail", "inconclusive"]

    @model_validator(mode="after")
    def sufficient_evidence(self):
        if self.decision != "inconclusive" and not self.coverage_complete:
            raise ValueError("覆盖不完整时，复测结论须为证据不足")
        if self.decision == "pass" and self.machine_result != "pass":
            raise ValueError("复测通过须有同点 AOI 设备通过记录")
        return self
