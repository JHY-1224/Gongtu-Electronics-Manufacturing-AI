"""Transitions for one SPI pad's review, rework and AOI retest."""

from datetime import datetime

from .contracts import Rework

FIRST_STATE = "awaiting_aoi"
NEXT_STATES = {
    ("aoi-review", "confirmed_defect"): "awaiting_rework",
    ("aoi-review", "false_call"): "dismissed",
    ("aoi-review", "reinspect"): "awaiting_aoi",
    ("rework", None): "awaiting_retest",
    ("retest", "pass"): "verified",
    ("retest", "fail"): "awaiting_rework",
    ("retest", "inconclusive"): "awaiting_retest",
}
REQUIRED_STATES = {
    "aoi-review": "awaiting_aoi",
    "rework": "awaiting_rework",
    "retest": "awaiting_retest",
}


class Conflict(Exception):
    """An identity, state, or expected revision conflicts with stored evidence."""


def state_after(step, body):
    return NEXT_STATES[step, body.get("decision")]


def validate_transition(step, action, initial, previous_step, previous):
    current = state_after(previous_step, previous) if previous else FIRST_STATE
    if current != REQUIRED_STATES[step]:
        raise Conflict("当前闭环状态不允许此操作，请刷新并核对上一条证据")
    identity = ("board_id", "lot", "side", "location")
    if any(initial[key] != getattr(action, key) for key in identity):
        raise Conflict("板号、批次、板面或位号与 SPI 初检不一致")
    previous_time = (
        previous.get("completed_at", previous.get("observed_at"))
        if previous else initial["inspected_at"]
    )
    occurred = action.completed_at if isinstance(action, Rework) else action.observed_at
    if occurred <= datetime.fromisoformat(previous_time):
        raise Conflict("本次证据时间须晚于上一条有效工序记录，请检查设备时区与时间")
