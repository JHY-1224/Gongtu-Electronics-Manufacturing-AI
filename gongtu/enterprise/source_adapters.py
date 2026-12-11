"""HTTP connectors and normalization for versioned manufacturing evidence."""

import hashlib
import os
import re
import time
from dataclasses import dataclass, field
from datetime import timezone
from decimal import Decimal, DecimalException
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from pydantic import Field

from ..axi import check_box
from ..contracts import Contract, EventTime, Identity, Inspection
from ..media import MAX_IMAGE_BYTES, prepare_image
from ..mock.api import VERSION, WireRecord
from ..mock.fixtures import DEMO, GATEWAY, MES
from ..runtime import RuntimeFailure

Source = Literal["mes", "equipment"]
RESOURCES = {"mes": MES, "equipment": GATEWAY}
MAX_RESPONSE = 2 * 1024 * 1024
IMAGE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
POINT_UNITS = {
    "BUS_V": "V", "LINE_I": "A", "FAN_I": "A", "BOARD_TEMP": "degC", "FAN_TEMP": "degC", "TEMP": "degC",
    "POWER": "W", "LOAD": "%", "SPEED": "rpm", "VIBRATION": "mm/s", "FAN": "state", "MOTOR": "state", "ALARM": "state",
}
QUALITY = {"GOOD": "good", "MISSING": "missing", "BAD": "bad", "UNCERTAIN": "uncertain"}
FIELDS = {
    "factories": ("factory_id",), "workshops": ("factory_id", "workshop_id"),
    "lines": ("factory_id", "workshop_id", "line_id"), "stations": ("line_id", "station_id"),
    "equipment": ("equipment_id", "line_id", "station_id", "equipment_type"),
    "models": ("model_id",), "work-orders": ("work_order", "model_id", "line_id", "batch"),
    "products": ("sn", "board_id", "model_id", "work_order", "route_id", "line_id", "batch"),
    "bom": ("model_id", "revision"), "material-lots": ("material_lot", "part_id"),
    "process-routes": ("route_id", "revision"), "production-events": ("sn", "board_id", "work_order", "line_id",
        "process_event_id", "step", "equipment_id", "station_id", "route_id", "batch"),
    "quality-cases": ("sn", "board_id", "work_order", "inspection_id", "location", "state"),
    "repair-records": ("sn", "board_id", "work_order", "quality_case_id", "location", "work_order_ref"),
    "retest-records": ("sn", "board_id", "work_order", "repair_id", "location", "result"),
    "equipment/status": ("equipment_id", "line_id", "state"),
    "measurements": ("equipment_id", "line_id", "measurement_code", "unit", "quality_code"),
    "alarms": ("equipment_id", "line_id", "code", "severity"),
    "maintenance": ("equipment_id", "line_id", "work_order_ref"),
}


def utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class SourceConfig:
    url: str
    token: str = field(repr=False)
    replay_token: str = field(default="", repr=False)
    webhook_secret: str = field(default="", repr=False)

    def __post_init__(self):
        url = urlsplit(self.url)
        if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "::1"} or url.username is not None or
                url.port is None or url.path not in {"", "/"} or url.query or url.fragment):
            raise ValueError("演示连接仅接受显式指定端口的本机回环 HTTP 地址")
        if not self.token:
            raise ValueError("演示连接缺少只读令牌")
        object.__setattr__(self, "url", self.url.rstrip("/"))


def source_configs():
    result = {}
    for name in RESOURCES:
        prefix = f"GONGTU_{name.upper()}"
        if url := os.getenv(prefix + "_URL"):
            result[name] = SourceConfig(url, os.getenv(prefix + "_TOKEN", ""),
                                       os.getenv(prefix + "_REPLAY_TOKEN", ""), os.getenv(prefix + "_WEBHOOK_SECRET", ""))
    return result


class Evidence(Contract):
    source: Source
    resource: Identity
    source_record_id: Identity
    event_time: EventTime
    source_time: EventTime
    source_cursor: int = Field(gt=0)
    dataset_revision: Identity
    data_origin: Literal["synthetic"] = "synthetic"
    environment: Literal["demo"] = "demo"
    is_production: Literal[False] = False
    fields: dict[str, Any]


class SourceAdapter:
    def __init__(self, config, log, client_factory=httpx.Client):
        self.config, self.log, self.client_factory = config, log, client_factory

    def get(self, path, params=None, *, replay=False, limit=MAX_RESPONSE, operation=None, missing=None):
        token = self.config.replay_token if replay else self.config.token
        if not token:
            raise RuntimeFailure(422, "控制回放时间需要配置独立的回放令牌")
        transient = {408, 429, 500, 502, 503, 504}
        for attempt in range(1, 4):
            start = time.monotonic()
            status = None
            recovered = False
            try:
                with self.client_factory(timeout=4.0, trust_env=False, follow_redirects=False) as client:
                    with client.stream("GET", self.config.url + path, params=params,
                                       headers={"Authorization": "Bearer " + token}) as response:
                        status = response.status_code
                        if status == 200:
                            raw = bytearray()
                            for chunk in response.iter_bytes():
                                raw.extend(chunk)
                                if len(raw) > limit:
                                    raise RuntimeFailure(502, "上游响应超过联调限制")
                            recovered = True
                            return bytes(raw)
            except httpx.TransportError:
                status = None
            finally:
                self.log(operation or path, status, attempt, round((time.monotonic() - start) * 1000), recovered)
            if status == 404 and missing:
                raise RuntimeFailure(404, missing)
            if status is not None and status not in transient:
                break
            if attempt < 3:
                time.sleep(0.15 * attempt)
        raise RuntimeFailure(502, f"上游联调接口不可用（HTTP {status or '无响应'}）")

    def feed(self, cursor, as_of):
        import json

        params = {"cursor": cursor, "limit": 50}
        if as_of:
            params["as_of"] = utc(as_of)
        try:
            value = json.loads(self.get("/api/v1/changes", params, replay=bool(as_of)))
            if (not isinstance(value, dict) or any(value.get(key) != mark for key, mark in DEMO.items()) or
                    value.get("api_version") != VERSION or not isinstance(value.get("dataset_revision"), str) or
                    not value["dataset_revision"].strip() or len(value["dataset_revision"]) > 100 or
                    type(value.get("has_more")) is not bool or not isinstance(value.get("records"), list) or
                    type(value.get("next_cursor")) is not int or len(value["records"]) > 50):
                raise ValueError
            items = value["records"]
            if (value["next_cursor"] != cursor + len(items) or (value["has_more"] and not items) or
                    any(not isinstance(row, dict) or type(row.get("cursor")) is not int or row["cursor"] != seq
                        for seq, row in enumerate(items, cursor + 1))):
                raise ValueError
        except (UnicodeError, ValueError) as exc:
            raise RuntimeFailure(502, "上游合同版本、来源标识或同步游标无效") from exc
        return value

    def normalize(self, name, row, cursor, revision, aliases=None):
        record = WireRecord.model_validate(row)
        if record.resource not in RESOURCES[name] or any(getattr(record, key) != value for key, value in DEMO.items()):
            raise ValueError("记录来源或资源不符合演示合同")
        if record.source_time < record.event_time:
            raise ValueError("来源接收时间早于采样时间")
        fields = dict(record.fields)
        for canonical, upstream in (aliases or {}).get(record.resource, {}).items():
            if upstream not in fields or upstream == canonical:
                continue
            if canonical in fields and fields[canonical] != fields[upstream]:
                raise ValueError("映射字段与标准字段发生冲突")
            fields[canonical] = fields.pop(upstream)
        if record.resource.startswith("inspections/"):
            fields = InspectionAdapter.normalize(record, fields)
        if any(not isinstance(fields.get(key), str) or not fields[key].strip()
               for key in FIELDS.get(record.resource, ())):
            raise ValueError("缺少该业务资源要求的标识字段")
        if record.resource == "products":
            lots = fields.get("material_lots")
            if lots is None:
                fields["material_lots"] = []
            elif not isinstance(lots, list) or any(not isinstance(item, str) or not item.strip() for item in lots):
                raise ValueError("物料批次列表格式无效")
        if record.resource == "process-routes":
            steps = fields.get("steps")
            if not isinstance(steps, list) or not steps or any(not isinstance(step, str) or not step.strip() for step in steps):
                raise ValueError("工艺路线缺少明确工序")
        return Evidence(source=name, resource=record.resource, source_record_id=record.source_record_id,
                        event_time=record.event_time, source_time=record.source_time, fields=fields,
                        source_cursor=cursor, dataset_revision=revision)


class MESAdapter(SourceAdapter):
    """Normalize the MES contract without requiring database access."""


class EquipmentAdapter(SourceAdapter):
    """Translate gateway measurements into internal engineering units."""

    def normalize(self, name, row, cursor, revision, aliases=None):
        result = super().normalize(name, row, cursor, revision, aliases)
        if result.resource != "measurements":
            return result
        fields = result.fields
        code = fields.pop("measurement_code")
        wire_unit = fields.pop("unit")
        wire_quality = fields.pop("quality_code")
        reading = fields.pop("value", None)
        unit, quality = POINT_UNITS.get(code), QUALITY.get(wire_quality)
        if unit is None or quality is None or (quality == "missing") != (reading is None):
            raise ValueError("测量代码、质量码或缺失值不符合合同")
        if wire_unit not in {unit, {"A": "mA", "degC": "°C"}.get(unit)}:
            raise ValueError("设备单位与测量代码不匹配")
        if reading is not None:
            if not isinstance(reading, str) or len(reading) > 40 or "e" in reading.lower():
                raise ValueError("读数须为十进制字符串")
            try:
                value = Decimal(reading)
                if not value.is_finite() or abs(value) >= Decimal(10) ** 12:
                    raise ValueError("读数超出合同范围")
                value = value / 1000 if wire_unit == "mA" else value
            except DecimalException as exc:
                raise ValueError("读数无效") from exc
        fields.update(measurement_code=code, value=str(value) if reading is not None else None,
                      unit=unit, quality_code=quality, raw_value=reading, raw_unit=wire_unit,
                      late=(result.source_time - result.event_time).total_seconds() > 60)
        return result


class InspectionAdapter:
    @staticmethod
    def normalize(record, fields):
        required = ("stage", "sn", "board_id", "work_order", "line_id", "process_event_id",
                    "equipment_id", "station_id", "route_id", "batch", "side", "location", "machine_result")
        if any(not isinstance(fields.get(key), str) or not fields[key].strip() for key in required):
            raise ValueError("检测缺少规范化同板同点字段")
        resource_stages = {"spi": {"SPI"}, "aoi": {"AOI"}, "axi": {"AXI"}, "electrical": {"ICT", "FCT"}}
        if fields["stage"] not in resource_stages[record.resource.split("/")[-1]]:
            raise ValueError("检测类型和资源路径不一致")
        inspection = Inspection(source="mock-mes", event_id=record.source_record_id, board_id=fields["board_id"],
                                side=fields["side"], stage=fields["stage"], product_sn=fields["sn"],
                                location=fields["location"], lot=fields.get("batch"), work_order=fields["work_order"],
                                equipment_id=fields["equipment_id"], process=fields["process_event_id"],
                                inspected_at=record.event_time, machine_result=fields["machine_result"],
                                recipe_revision=fields.get("recipe_revision"), measurement=fields.get("measurement"),
                                measurements=fields.get("measurements", []))
        fields["measurement_checks"] = inspection.measurement_checks()
        if image := fields.get("image"):
            if (not isinstance(image, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(image.get("sha256", ""))) or
                    not IMAGE_ID.fullmatch(str(image.get("original_ref", ""))) or
                    type(image.get("width")) is not int or type(image.get("height")) is not int or
                    min(image["width"], image["height"]) < 1 or image["width"] * image["height"] > 18_000_000 or
                    not isinstance(image.get("boxes"), list) or len(image["boxes"]) > 50):
                raise ValueError("图像原件引用或尺寸无效")
            for item in image["boxes"]:
                if not isinstance(item, dict) or not isinstance(item.get("box"), list) or len(item["box"]) != 4 or any(type(x) is not int for x in item["box"]):
                    raise ValueError("定位框结构无效")
                check_box(item["box"], image["width"], image["height"])
        return fields

    @staticmethod
    def fetch(client, image):
        ident = image["original_ref"]
        raw = client.get("/api/v1/artifacts/" + quote(ident, safe=""), limit=MAX_IMAGE_BYTES,
                         operation="/api/v1/artifacts/{id}", missing="上游未找到检测记录关联的原图资产")
        if hashlib.sha256(raw).hexdigest() != image["sha256"]:
            raise RuntimeFailure(502, "原图下载与来源指纹不一致")
        try:
            preview, meta = prepare_image(raw, raw_orientation=True)
        except ValueError as exc:
            raise RuntimeFailure(502, "上游原图无法解码") from exc
        if (meta["width"], meta["height"]) != (image["width"], image["height"]):
            raise RuntimeFailure(502, "原图尺寸与定位坐标合同不一致")
        return raw, preview, meta["format"]
