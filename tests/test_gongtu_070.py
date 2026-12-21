"""Deterministic fixtures and checks for the 0.7.0 decision workspace."""

import base64
import hashlib
import math
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from random import Random
from unittest.mock import Mock

from pydantic import ValidationError

from gongtu.enterprise.decision_equipment import EquipmentAnalysis, Waveform, examine, timed_signal
from gongtu.enterprise.decision_math import correlation, individuals_chart, rate
from gongtu.enterprise.decision_process import ProcessQuery, verified_capability
from gongtu.mock.fixtures import make_image
from test_demo_integration import START, STOP
from test_gongtu_051 import work_order_fixture


def decision_fixture():
    data = work_order_fixture(100)
    data["dataset_revision"] = "20261211-decision-070-fixed-v1"
    records = data["records"]
    for row in records["production-events"]:
        fields = row["fields"]
        if fields["step"] in {"SPI", "REFLOW"}:
            fields["recipe_revision"] = f'DEMO-{fields["step"]}-R1'
    for row in records["inspections/spi"]:
        fields = row["fields"]
        board = int(fields["board_id"][-3:])
        time = datetime.fromisoformat(row["event_time"]) + timedelta(milliseconds=board)
        row.update(event_time=time.isoformat(), source_time=time.isoformat())
        fields["recipe_revision"] = "DEMO-SPI-R1"
        fields["measurements"] = [fields.pop("measurement") | {"value": str(128 if board <= 2 else 97 + board % 9)}]
        fields["measurements"].extend({"feature": feature, "value": value, "unit": unit} for feature, value, unit in (
            ("paste_area", str(96 + board % 5), "%"), ("paste_height", str(101 + board % 7), "µm"),
            ("offset_x", "0.02", "mm"), ("offset_y", "0.01", "mm"),
        ))
    aoi = {row["source_record_id"]: row for row in records["inspections/aoi"]}
    control = make_image("AOI", "AOI-003")
    data["images"]["AOI-003"] = base64.b64encode(control).decode()
    aoi["AOI-003"]["fields"]["image"] = {"original_ref": "AOI-003", "width": 320, "height": 200,
                                         "sha256": hashlib.sha256(control).hexdigest(), "boxes": []}
    aoi["AOI-100"]["source_time"] = "2026-12-10T02:05:00+00:00"
    order = records["work-orders"][0]
    records["work-orders"].append(order | {
        "source_record_id": "WO-DEMO-02", "event_time": "2026-12-10T01:00:30+00:00",
        "fields": order["fields"] | {"work_order": "WO-DEMO-02", "batch": "BATCH-02"},
    })
    board = records["products"][0]
    records["products"].append(board | {
        "source_record_id": "SN-CTRL-001",
        "fields": board["fields"] | {"sn": "SN-CTRL-001", "board_id": "CTRL-001", "work_order": "WO-DEMO-02", "batch": "BATCH-02"},
    })
    measured = {row["source_record_id"]: row for row in records["measurements"]}
    measured["BOARD-TEMP-1-1"]["fields"]["value"] = "260"
    motor = measured["MOTOR-01-LINE_I-0"]
    for device in ("AOI-01", "VFD-01"):
        reading = measured[f"{device}-LINE_I-0"]
        records["measurements"].append(reading | {
            "source_record_id": f"DEMO-{device}-AT-PASSAGE",
            "event_time": "2026-12-10T01:25:00+00:00", "source_time": "2026-12-10T01:25:00+00:00",
        })
    records["measurements"].remove(motor)
    for i, value in enumerate((3000, 3010, 2980, 3000, 3030, 3020, 2990, 3010,
                               3940, 4090, 4220, None, 4800, 5100, 5310, 5600)):
        when = datetime.fromisoformat(START) + timedelta(seconds=i * 30 if i < 8 else 360 + (i - 8) * 120)
        fields = motor["fields"] | {"value": None if value is None else str(value),
                                    "quality_code": "MISSING" if value is None else "GOOD"}
        records["measurements"].append(motor | {"source_record_id": f"DEMO-MOTOR-I-{i:02}",
                                                "event_time": when.isoformat(), "source_time": when.isoformat(),
                                                "fields": fields})
    maintenance = records["maintenance"][0]
    records["maintenance"].append(maintenance | {
        "source_record_id": "DEMO-MOTOR-REPAIR", "event_time": "2026-12-10T01:23:00+00:00",
        "source_time": "2026-12-10T01:23:00+00:00",
        "fields": maintenance["fields"] | {"equipment_id": "MOTOR-01", "work_order_ref": "DEMO-MOTOR-R1",
                                            "outcome": "模拟维修锚点，前后负荷仍须核验"},
    })
    vfd = next(row for row in records["equipment"] if row["source_record_id"] == "VFD-01")
    vfd["fields"]["firmware_version"] = "TEST-R1"
    alarm = records["alarms"][0]
    records["alarms"].append(alarm | {"source_record_id": "DEMO-VFD-OV-01",
                                     "fields": alarm["fields"] | {"equipment_id": "VFD-01", "code": "DEMO-VFD-OV",
                                                                   "description": "DEMO 变频器报警"}})
    return data


def waveform_fixture():
    return {
        "point_id": "wave", "kind": "waveform", "source": "demo-recorder", "event_id": "fft-demo-1",
        "occurred_at": START, "received_at": "2026-12-10T01:10:02Z", "unit": "mm/s", "quality": "good",
        "source_ref": "固定合成正弦控制组，无现场设备安全结论", "sample_rate_hz": "128",
        "offsets_s": [f"{i / 128:.8f}" for i in range(128)],
        "samples": [f"{3 * math.sin(2 * math.pi * 16 * i / 128):.8f}" for i in range(128)],
    }


class DecisionMathTests(unittest.TestCase):
    def test_waveform_spectrum_peak_and_rms(self):
        wave = waveform_fixture()
        equipment = EquipmentAnalysis(Mock(), {}, None, None)
        equipment.get_signal = Mock(return_value={
            "body": wave, "kind": "waveform", "point_id": "wave",
            "occurred_at": START, "digest": "demo",
        })
        result = equipment.spectrum("DEMO-WAVE-01", "fft-demo-1")
        self.assertEqual(result["peaks"][0]["frequency_hz"], 16)
        self.assertAlmostEqual(result["peaks"][0]["amplitude"], 3, places=4)
        self.assertAlmostEqual(result["rms"], 3 / math.sqrt(2))

    def test_capability_shapiro_and_independent_boards(self):
        rng = Random(0)
        values = [Decimal(str(rng.gauss(100, 1))) for _ in range(60)]
        points = [{"board_id": str(i), "value": value} for i, value in enumerate(values)]
        chart = individuals_chart(values)
        review = {"revision": 3, "body": {"lower": 95, "upper": 105, "capability_basis": "DEMO"}}
        result = verified_capability(points, chart, review)
        self.assertEqual(result["status"], "calculated")
        self.assertEqual(result["window_revision"], 3)
        self.assertAlmostEqual(result["shapiro_p"], 0.85697446, places=5)
        self.assertAlmostEqual(result["cp"], 1.32568071)
        self.assertAlmostEqual(result["cpk"], 1.32394094)
        points[-1]["board_id"] = points[0]["board_id"]
        self.assertEqual(verified_capability(points, chart, review)["status"], "withheld")

    def test_denominators_and_controls(self):
        self.assertIsNone(rate(0, 0, 4)["ratio"])
        self.assertEqual(rate(97, 99, 1), {"numerator": 97, "denominator": 99, "unknown": 1, "ratio": 97 / 99})
        self.assertIsNone(correlation([(1, 5), (2, 5), (3, 5)])["pearson_r"])
        self.assertEqual(correlation([(Decimal(x), Decimal(y)) for x, y in ((1, 2), (2, 4), (3, 6))])["pearson_r"], 1)

    def test_control_limits_use_moving_range_and_respect_explicit_gaps(self):
        result = individuals_chart([Decimal(value) if value is not None else None for value in (1, 3, 5, None, 10, 12, 14)])
        self.assertEqual((result["n"], result["pairs"], result["center"]), (6, 4, 7.5))
        self.assertIsNone(result["moving_ranges"][4])
        self.assertNotEqual(result["upper"], 14)
        self.assertEqual(verified_capability([], result, None)["status"], "withheld")

    def test_same_timestamp_duplicates_conflicts_and_unit_are_reported(self):
        readings = [{"time": f"2026-12-10T01:10:0{i}+00:00", "unit": unit, "quality": "good",
                     "value": value, "reference": {"id": str(n)}}
                    for n, (i, value, unit) in enumerate([(0, "2", "A"), (0, "2", "A"), (1, "4", "mA"),
                                                         (2, "10", "A"), (2, "11", "A"), (3, "6", "A")])]
        normalized, _ = timed_signal(readings, "A")
        self.assertEqual([row["value"] for row in normalized], [Decimal(2), None, None, Decimal(6)])
        _, indicators = examine(normalized, 3, None, Decimal(5), Decimal(1))
        self.assertEqual(indicators["outside"], 1)
        self.assertEqual(indicators["longest_violation_run"], 1)

    def test_waveform_rejects_irregular_samples_and_early_receipt(self):
        good = waveform_fixture()
        self.assertEqual(len(Waveform.model_validate(good).samples), 128)
        irregular = good["offsets_s"].copy()
        irregular[8] = "0.07"
        for patch in ({"offsets_s": irregular}, {"received_at": START}, {"sample_rate_hz": "120"}):
            with self.assertRaises(ValidationError):
                Waveform.model_validate(good | patch)

    def test_process_query_rejects_missing_or_ambiguous_selection(self):
        for scope in ({}, {"sn": "SN-DEMO-001", "compare_work_order": "B"}, {"work_order": "A", "compare_work_order": "A"}):
            with self.assertRaises(ValidationError):
                ProcessQuery(since=START, until=STOP, **scope)
