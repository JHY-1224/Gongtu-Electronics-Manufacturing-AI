"""Deterministic manufacturing facts and synthetic inspection originals."""

import base64
import hashlib
import io
import random
from datetime import datetime, timedelta, timezone

from PIL import Image, ImageDraw

DEMO = {"data_origin": "synthetic", "environment": "demo", "is_production": False}
COMPANY = "华东精密电子制造有限公司"
SEED = 5318
START = datetime(2026, 12, 10, 1, tzinfo=timezone.utc)
MES = (
    "factories", "workshops", "lines", "stations", "equipment", "models", "products", "work-orders",
    "bom", "material-lots", "process-routes", "production-events", "inspections/spi", "inspections/aoi",
    "inspections/axi", "inspections/electrical", "quality-cases", "repair-records", "retest-records",
)
GATEWAY = ("equipment", "equipment/status", "measurements", "alarms", "maintenance")


def make_image(stage, ident):
    image = Image.new("RGB", (320, 200), "#12372d" if stage == "AOI" else "#343a40")
    draw = ImageDraw.Draw(image)
    for x in (102, 158, 214):
        draw.rounded_rectangle((x, 70, x + 24, 131), radius=4, fill="#d5bd86")
    draw.rectangle((111, 94, 174, 107), fill="#d5bd86")
    draw.text((16, 16), f"DEMO / {ident} / U12-2", fill="white")
    target = io.BytesIO()
    image.save(target, format="PNG")
    return target.getvalue()


def generate(seed=SEED):
    rng = random.Random(seed)
    tables = {name: [] for name in set(MES + GATEWAY)}
    images = {}

    def add(kind, ident, minute, *, source_minute=None, **fields):
        row = {"source_record_id": ident, "resource": kind, "event_time": (START + timedelta(minutes=minute)).isoformat(),
               "source_time": (START + timedelta(minutes=minute if source_minute is None else source_minute)).isoformat(),
               "fields": fields, **DEMO}
        tables[kind].append(row)
        return row

    def picture(ident, stage):
        raw = make_image(stage, ident)
        images[ident] = base64.b64encode(raw).decode("ascii")
        return {"original_ref": ident, "sha256": hashlib.sha256(raw).hexdigest(),
                "width": 320, "height": 200, "boxes": [{"box": [102, 88, 184, 115], "category": "solder_bridge"}]}

    line = {"factory_id": "HD-01", "workshop_id": "SMT-WS-01", "line_id": "SMT-L01"}
    add("factories", "HD-01", 0, factory_id="HD-01", name=COMPANY)
    add("workshops", "SMT-WS-01", 0, factory_id="HD-01", workshop_id="SMT-WS-01", name="装联车间")
    add("lines", "SMT-L01", 0, **line, name="SMT 一线")
    equipment = {
        "PRINTER-01": "printer", "SPI-01": "spi", "SMT-01": "placement", "REFLOW-01": "reflow_oven",
        "AOI-01": "aoi", "AXI-01": "xray", "ICT-01": "ict", "FCT-01": "fct", "MOTOR-01": "motor",
        "VFD-01": "inverter", "PANEL-01": "cabinet", "UPS-01": "ups",
    }
    for station, (device, kind) in enumerate(equipment.items(), 1):
        station_id = f"ST-{station:02}"
        add("stations", station_id, 0, **line, station_id=station_id, name=kind)
        add("equipment", device, 0, **line, station_id=station_id, equipment_id=device, equipment_type=kind,
            name=device, manufacturer="DEMO", model=f"DEMO-{kind}")
    add("models", "CTRL-V1", 0, model_id="CTRL-V1", name="控制主板")
    add("work-orders", "WO-DEMO-01", 1, **line, work_order="WO-DEMO-01", model_id="CTRL-V1", batch="BATCH-01")
    add("material-lots", "PASTE-01", 1, material_lot="PASTE-01", part_id="SOLDER-PASTE", batch="BATCH-01")
    add("material-lots", "IC-01", 1, material_lot="IC-01", part_id="CTRL-IC", batch="BATCH-01")
    add("bom", "BOM-01", 1, model_id="CTRL-V1", revision="DEMO-1",
        items=[{"part_id": "SOLDER-PASTE", "quantity": "1"}, {"part_id": "CTRL-IC", "quantity": "1"}])
    steps = ["PRINT", "SPI", "PLACE", "REFLOW", "AOI", "AXI", "ICT", "FCT"]
    devices = ["PRINTER-01", "SPI-01", "SMT-01", "REFLOW-01", "AOI-01", "AXI-01", "ICT-01", "FCT-01"]
    add("process-routes", "ROUTE-01", 1, route_id="ROUTE-01", revision="DEMO-1", steps=steps)
    for num in range(1, 4):
        sn = f"SN-DEMO-{num:03}"
        identity = dict(**line, sn=sn, board_id=f"BOARD-{num:03}", work_order="WO-DEMO-01", batch="BATCH-01")
        add("products", sn, 2, **identity, model_id="CTRL-V1", material_lots=["PASTE-01", "IC-01"], route_id="ROUTE-01")
        start = 20 + num
        for index, (step, device) in enumerate(zip(steps, devices, strict=True)):
            event = f"{step}-{num:03}"
            fields = dict(**identity, process_event_id=event, step=step, equipment_id=device, route_id="ROUTE-01",
                          station_id=f"ST-{index + 1:02}")
            add("production-events", event, start+index, **fields)
            if step == "REFLOW":
                for j, temp in enumerate((190, 230, 229, 191)):
                    add("measurements", f"BOARD-TEMP-{num}-{j}", start+index+j/10, **identity, equipment_id=device,
                        measurement_code="BOARD_TEMP", value=str(temp), unit="°C", quality_code="GOOD")
            if step not in ("SPI", "AOI", "AXI", "ICT", "FCT"):
                continue
            fail = num < 3 and step in {"SPI", "AOI", "AXI"}
            fields.update(stage=step, side="top", location="U12-2", machine_result="fail" if fail else "pass")
            if step == "SPI":
                fields.update(measurement={"feature": "paste_volume", "unit": "%", "value": "128" if fail else "104",
                                           "lower": "70", "upper": "120"})
            if fail and step in {"AOI", "AXI"}:
                fields.update(defect="solder_bridge", review="confirmed_defect", image=picture(event, step))
            resource = "electrical" if step in {"ICT", "FCT"} else step.lower()
            add("inspections/" + resource, event, start+index, **fields)
        if num < 3:
            add("quality-cases", f"QC-{num}", 33, **identity, inspection_id=f"AOI-{num:03}", defect="solder_bridge",
                location="U12-2", state="closed", review="accepted")
            add("repair-records", f"RW-{num}", 36, **identity, quality_case_id=f"QC-{num}", location="U12-2",
                work_order_ref=f"RW-{num}", evidence="DEMO 返修登记")
            add("retest-records", f"RT-{num}", 40, **identity, repair_id=f"RW-{num}", location="U12-2", result="pass")
    for device in equipment:
        add("equipment/status", device + "-NORMAL", 12, **line, equipment_id=device, state="running")
        for code, value, unit in [("BUS_V", 230, "V"), ("LINE_I", 3100, "mA"), ("TEMP", 37, "°C"),
                                  ("POWER", 1500, "W"), ("LOAD", 46, "%"), ("SPEED", 900, "rpm"),
                                  ("VIBRATION", 2, "mm/s"), ("FAN", 1, "state"), ("MOTOR", 1, "state"),
                                  ("ALARM", 0, "state")]:
            reading = value + rng.randrange(3) if code == "SPEED" else value
            add("measurements", f"{device}-{code}-0", 12, **line, equipment_id=device, measurement_code=code,
                value=str(reading), unit=unit, quality_code="GOOD")
    for minute, value in [(18, 2300), (22, 2400), (24, 4400), (26, 4700), (28, None), (30, 4600), (38, 2500)]:
        late = minute == 26
        row = add("measurements", f"RF-FAN-{minute}", minute, source_minute=36 if late else minute, **line,
                  equipment_id="REFLOW-01", measurement_code="FAN_I", value=str(value) if value is not None else None,
                  unit="mA", quality_code="GOOD" if value is not None else "MISSING")
        if minute == 24:
            tables["measurements"].append(row.copy())
        if value and value >= 4400:
            add("measurements", f"RF-T-{minute}", minute, **line, equipment_id="REFLOW-01", measurement_code="FAN_TEMP",
                value="75", unit="°C", quality_code="GOOD")
    add("equipment/status", "REFLOW-01-WARNING", 24, **line, equipment_id="REFLOW-01", state="warning")
    add("equipment/status", "REFLOW-01-RECOVERY", 38, **line, equipment_id="REFLOW-01", state="running")
    add("alarms", "RF-ALARM-01", 24, **line, equipment_id="REFLOW-01", code="DEMO-FAN-HIGH",
        description="演示回流焊风机电流高", severity="major")
    add("maintenance", "RF-HISTORY-01", -120, **line, equipment_id="REFLOW-01", confirmed=True,
        work_order_ref="MAINT-DEMO-01", outcome="演示历史记录：清理风道后回读电流，原因仍由现场确认")
    return {"dataset_revision": f"20261210-v1-seed-{seed}", "records": tables, "images": images, **DEMO}
