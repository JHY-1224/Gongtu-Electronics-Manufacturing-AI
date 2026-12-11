"""Convert normalized SPI device exports to immutable, per-pad events."""

import csv
from io import StringIO

from pydantic import ValidationError

from .contracts import Inspection, Measurement

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 2000
EVENT_FIELDS = (
    "source", "event_id", "board_id", "lot", "side", "location", "panel_id",
    "panel_position", "recipe_revision", "inspected_at", "machine_result",
)
MEASURE_FIELDS = ("feature", "unit", "value", "lower", "upper")
COLUMNS = (*EVENT_FIELDS, *MEASURE_FIELDS)
OPTIONAL = {"panel_id", "panel_position", "lower", "upper"}


class InvalidExport(ValueError):
    """An SPI export does not match the documented normalized CSV contract."""


def parse_export(original: bytes) -> list[Inspection]:
    try:
        content = original.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidExport("SPI 导出须为 UTF-8 CSV，可带 BOM") from exc
    if "\x00" in content:
        raise InvalidExport("SPI 导出包含空字节")
    events = {}
    reader = csv.DictReader(StringIO(content, newline=""), strict=True)
    try:
        names = [name.strip() for name in reader.fieldnames or []]
        if len(names) != len(COLUMNS) or set(names) != set(COLUMNS):
            raise InvalidExport("CSV 表头与 SPI 导入模板不一致")
        reader.fieldnames = names
        for count, raw in enumerate(reader, 1):
            if count > MAX_ROWS:
                raise InvalidExport(f"单文件支持至多 {MAX_ROWS} 条测量")
            if None in raw or any(value is None for value in raw.values()):
                raise InvalidExport("列数与模板不一致")
            values = {key: value.strip() for key, value in raw.items()}
            missing = [key for key in COLUMNS if not values[key] and key not in OPTIONAL]
            if missing:
                raise InvalidExport("必填字段为空：" + "、".join(missing))
            fields = {key: values[key] or None for key in EVENT_FIELDS}
            fields["stage"] = "SPI"
            item = Inspection.model_validate(fields)
            measure = Measurement.model_validate({key: values[key] or None for key in MEASURE_FIELDS})
            key = (item.source, item.event_id)
            if key not in events:
                events[key] = (item, {})
            prior, measurements = events[key]
            if item != prior:
                raise InvalidExport("同一来源和事件号的板号、点位或设备元数据不一致")
            if measure.feature in measurements and measure != measurements[measure.feature]:
                raise InvalidExport("同一事件的同名测量项有不同数据")
            measurements[measure.feature] = measure
            if len(measurements) > 12:
                raise InvalidExport("一个焊盘事件至多包含 12 种测量项")
    except (csv.Error, ValidationError, InvalidExport) as exc:
        details = "、".join(error["msg"] for error in exc.errors()) if isinstance(exc, ValidationError) else str(exc)
        raise InvalidExport(f"CSV 第 {max(reader.line_num, 1)} 行：{details}") from exc
    if not events:
        raise InvalidExport("CSV 没有测量数据")
    return [
        entry.model_copy(update={"measurements": sorted(measures.values(), key=lambda item: item.feature)})
        for entry, measures in events.values()
    ]
