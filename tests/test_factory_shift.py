import json
import tempfile
import unittest
from pathlib import Path

from gongtu.mock.fixtures import make_image
from scripts.factory_shift import check_shift
from scripts.gongtu_readiness.model_files import digest


def example_shift(directory):
    original = directory / "aoi.png"
    original.write_bytes(make_image("AOI", "SHIFT-1"))
    board = {"factory_id": "DEMO-FACTORY", "line_id": "LINE-1", "work_order_id": "WO-1", "product_sn": "SN-1", "board_id": "BOARD-1"}
    events = []

    def add(kind, actor, **fields):
        ident = f"event-{len(events) + 1}"
        events.append(board | {"id": ident, "actor": actor, "kind": kind,
                              "time": f"2026-12-11T09:{len(events)+1:02}:00+08:00", **fields})
        return ident

    aoi = add("inspection", "op", stage="AOI", original={"path": "aoi.png", "sha256": digest(original)})
    add("review", "qa", ref=aoi)
    hold = add("hold", "qa")
    repair = add("repair", "op")
    retest = add("retest", "op", ref=repair, result="pass")
    add("release", "supervisor", ref=hold, retest_ref=retest)
    add("access_denied", "other-line", http_status=403)

    def person(ident, roles, line="LINE-1"):
        return {"id": ident, "lines": [line], "roles": roles}

    return {"data_origin": "synthetic", "authorization_ref": "DEMO-ONLY", "factory_id": "DEMO-FACTORY",
            "since": "2026-12-11T08:00:00+08:00", "until": "2026-12-11T16:00:00+08:00",
            "authorized_lines": ["LINE-1"], "boards": [board | {"required_stages": ["AOI"]}], "events": events,
            "people": [person("op", ["operator"]), person("qa", ["reviewer", "quality"]),
                       person("supervisor", ["release"]), person("other-line", ["operator"], "LINE-2")]}


class FactoryShiftTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.shift = example_shift(self.directory)

    def check(self):
        (self.directory / "shift.json").write_text(json.dumps(self.shift), encoding="utf-8")
        return check_shift(self.directory)

    def test_complete_offline_flow_does_not_claim_live_signoff(self):
        result = self.check()
        self.assertTrue(result["declared_export_complete"])
        self.assertFalse(result["production_signoff"])
        self.assertEqual(result["live_system_calls"], 0)
        self.assertEqual(result["cross_line_denial_receipts"], 1)

    def test_failed_retest_and_cross_line_release_are_rejected(self):
        retest = next(row for row in self.shift["events"] if row["kind"] == "retest")
        retest["result"] = "fail"
        with self.assertRaisesRegex(ValueError, "通过的复测"):
            self.check()
        retest["result"] = "pass"
        self.shift["people"][2]["lines"] = ["LINE-2"]
        with self.assertRaisesRegex(ValueError, "当前产线"):
            self.check()
