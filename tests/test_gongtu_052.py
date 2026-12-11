"""Supervisor workflow regression with isolated SQLite and deterministic source replay."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor

from gongtu.enterprise.schema import migrate
import test_demo_integration as baseline
import test_gongtu_051 as v051

BASE = "/api/platform"
WORKFLOW = BASE + "/production/traceability"
TASKS = WORKFLOW + "/evidence-tasks"
LINKS = WORKFLOW + "/case-links"
INITIAL = "2026-12-10T01:45:00Z"
INTERMEDIATE = "2026-12-10T01:55:00Z"


def board(number):
    return dict(work_order_id="WO-DEMO-01", product_sn=f"SN-DEMO-{number:03}", board_id=f"BOARD-{number:03}")


def workflow_fixture(size=100):
    data = v051.work_order_fixture(size)
    records = data["records"]
    records["bom"].clear()
    for resource, target, source_time in (
        ("inspections/electrical", "FCT-001", "2026-12-10T01:50:00Z"),
        ("inspections/aoi", f"AOI-{size:03}", "2026-12-10T02:05:00Z"),
    ):
        next(row for row in records[resource] if row["source_record_id"] == target)["source_time"] = source_time
    return data


class SupervisorWorkflowTests(unittest.TestCase):
    setUp = baseline.WorkbenchDemoTests.setUp
    configure = baseline.WorkbenchDemoTests.configure
    ok = baseline.WorkbenchDemoTests.ok
    sync = baseline.WorkbenchDemoTests.sync
    run_scenario = baseline.WorkbenchDemoTests.run_scenario
    runner = v051.Issue051.runner

    def load(self, size=3):
        dataset = workflow_fixture(size)
        self.sources.client_factory = baseline.Transport(dataset).factory
        self.sync("mes", as_of=INITIAL)
        self.sync("equipment")

    def details(self, number, run=None):
        params = board(number) | ({"diagnostic_run_id": run} if run else {})
        return self.ok(self.op.get(WORKFLOW + "/workflow", params=params))

    def test_exact_board_sections_and_existing_case(self):
        self.load()
        run, report = self.run_scenario("joint", work_order="WO-DEMO-01")
        self.assertEqual(report["product_count"], 3)
        self.assertEqual({row["board_id"]: row["missing_inspection_stages"] for row in report["product_results"]},
                         {"BOARD-001": ["FCT"], "BOARD-002": [], "BOARD-003": ["AOI"]})
        details = self.details(1, run)
        sections = details["sections"]
        self.assertEqual(sections["bom"]["status"], "not_found")
        self.assertEqual(sections["repairs"]["mes"][0]["source_record_id"], "RW-1")
        self.assertEqual(sections["retests"]["mes"][0]["fields"]["result"], "pass")
        self.assertIn("accepted", {row["decision"] for row in sections["reviews"]["records"]})
        self.assertEqual(sections["inspections"]["FCT"]["status"], "not_found")
        self.assertEqual(sections["inspections"]["ICT"]["status"], "available")
        self.assertEqual(self.op.get(WORKFLOW + "/workflow", params=board(1) | {"board_id": "BOARD-003"}).status_code, 404)
        self.assertEqual(self.viewer.get(WORKFLOW + "/workflow", params=board(1) | {"diagnostic_run_id": run}).status_code, 404)
        self.assertEqual(self.viewer.get(WORKFLOW + "/workflow", params=board(1)).status_code, 200)
        case = {"case_source": "mes", "case_id": "QC-1"}
        self.assertEqual(self.op.post(LINKS, json=board(2) | case).status_code, 404)
        self.assertEqual(self.viewer.post(LINKS, json=board(1) | case).status_code, 403)
        self.ok(self.op.post(LINKS, json=board(1) | case | {"diagnostic_run_id": run}), 201)
        self.ok(self.op.post(LINKS, json=board(1) | case))
        updated = self.details(1)
        self.assertEqual(len(updated["case_links"]), 1)
        self.assertEqual(updated["sections"]["quality_cases"], sections["quality_cases"])

    def test_concurrent_evidence_requests_reuse_board_and_stage_across_entries(self):
        self.load()
        run, _ = self.run_scenario("joint", sn=board(3)["product_sn"])
        payload = board(3) | {"stage": "AOI", "note": "补齐同板 AOI"}
        self.assertEqual(self.viewer.post(TASKS, json=payload).status_code, 403)
        with ThreadPoolExecutor(max_workers=2) as threads:
            a = threads.submit(self.op.post, TASKS, json=payload)
            b = threads.submit(self.qa.post, TASKS, json=payload | {"diagnostic_run_id": run})
            responses = [a.result(), b.result()]
        self.assertEqual(sorted(response.status_code for response in responses), [200, 201])
        self.assertEqual(responses[0].json(), responses[1].json())
        tasks = self.details(3, run)["evidence_tasks"]
        self.assertEqual([(row["id"], row["status"]) for row in tasks],
                         [(responses[0].json()["id"], "awaiting_evidence")])
        self.sync("mes", as_of=INTERMEDIATE)
        self.assertEqual(self.details(3, run)["evidence_tasks"][0]["status"], "awaiting_evidence")
        self.sync("mes")
        task = self.details(3, run)["evidence_tasks"][0]
        self.assertEqual((task["status"], task["evidence"][0]["id"]), ("evidence_available", "AOI-003"))
        self.assertGreaterEqual(task["evidence"][0]["received_at"], task["created_at"])

    def test_evidence_assignment_handoff_deadline_and_independent_round_review(self):
        from datetime import datetime, timedelta, timezone

        self.load()
        task_id = self.ok(self.op.post(TASKS, json=board(3) | {"stage": "AOI", "note": "补齐同板 AOI"}), 201)["id"]
        route = BASE + "/production/evidence-work/" + task_id + "/actions"
        due = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

        def act(client, action, revision, expected=200, **details):
            payload = {"action": action, "expected_revision": revision, "request_key": f"{action}-{revision}",
                       "note": "班组实测", **details}
            return self.ok(client.post(route, json=payload), expected)

        act(self.viewer, "claim", 0, 403, due_at=due)
        act(self.qa, "assign", 0, 409, assignee="reviewer", reviewer="reviewer", due_at=due)
        assigned = act(self.qa, "assign", 0, assignee="operator", reviewer="reviewer", due_at=due)
        self.assertEqual(act(self.qa, "assign", 0, assignee="operator", reviewer="reviewer", due_at=due), assigned)
        act(self.qa, "assign", 0, 409, assignee="operator", due_at=due)
        act(self.admin, "claim", 1, 403)
        act(self.op, "claim", 1)
        act(self.op, "submit", 2, 409)
        act(self.op, "handoff", 2, assignee="admin")
        act(self.admin, "claim", 3)
        self.sync("mes")
        submit = act(self.admin, "submit", 4)
        self.assertEqual([item["id"] for item in submit["submitted_evidence"]], ["AOI-003"])
        act(self.admin, "accept", 5, 403)
        rejected = act(self.qa, "reject", 5, due_at=due)
        self.assertEqual((rejected["round"], rejected["state"]), (2, "assigned"))
        act(self.admin, "claim", 6)
        act(self.admin, "submit", 7, 409)
        with self.store.connect() as db:
            db.execute("UPDATE board_evidence_rounds SET due_at='2000-01-01T00:00:00.000000+00:00' "
                       "WHERE task_id=? AND round=2", (task_id,))
        act(self.qa, "remind", 7)
        status = self.details(3)["evidence_tasks"][0]["coordination"]
        self.assertTrue(status["overdue"])
        self.assertEqual(status["history"][0]["action"], "remind")
        self.assertEqual(status["prior_submissions"][0]["evidence"][0]["id"], "AOI-003")
        queue = BASE + "/production/evidence-work"
        self.assertEqual(self.ok(self.qa.get(queue, params={"mode": "overdue"}))["tasks"][0]["task_id"], task_id)
        self.assertEqual(self.ok(self.op.get(queue, params={"mode": "mine"}))["tasks"], [])

    def test_revision_preserves_report_and_owner_and_checks_exact_membership(self):
        self.load()
        run, original = self.run_scenario("joint", sn=board(3)["product_sn"])
        url = BASE + "/diagnostic-scenarios/" + run + "/revisions"
        self.assertEqual(self.op.post(url, json=board(2)).status_code, 404)
        self.assertEqual(self.op.post(url, json=board(3)).status_code, 409)
        self.sync("mes")
        updated = self.details(3, run)["diagnosis"]
        self.assertTrue(updated["needs_revision"])
        self.assertEqual([row["id"] for row in updated["new_evidence"]], ["AOI-003"])
        self.assertEqual(self.viewer.post(url, json=board(3)).status_code, 403)
        revised = self.ok(self.qa.post(url, json=board(3)), 202)
        self.assertEqual(self.ok(self.op.post(url, json=board(3)))["id"], revised["id"])
        self.assertEqual(revised["owner"], "operator")
        self.assertEqual(revised["report_revision"]["version"], 2)
        self.assertEqual(revised["report_revision"]["parent_run_id"], run)
        self.assertTrue(self.runner()[2].run_one())
        report = self.ok(self.op.get(BASE + "/tasks/" + revised["id"]))
        self.assertEqual(report["items"][0]["result"]["product_results"][0]["missing_inspection_stages"], [])
        self.assertFalse(self.details(3, revised["id"])["diagnosis"]["needs_revision"])
        self.assertEqual(self.ok(self.op.get(BASE + "/tasks/" + run))["items"][0]["result"], original)

    def test_historical_single_board_report_and_migration_are_readable(self):
        self.load()
        run, original = self.run_scenario("joint", sn=board(3)["product_sn"])
        original.pop("product_results")
        original["product_count"] = None
        with self.store.connect() as db:
            db.execute("UPDATE work_items SET result=? WHERE batch_id=?", (json.dumps(original), run))
            for name in ("board_evidence_actions", "board_evidence_rounds", "board_evidence_tasks",
                         "board_case_links", "diagnostic_report_revisions"):
                db.execute("DROP TABLE " + name)
            db.execute("ALTER TABLE source_records DROP COLUMN ingested_at")
            db.execute("DELETE FROM enterprise_migrations WHERE version IN (8,11)")
        migrate(self.store)
        migrate(self.store)
        self.assertEqual(self.details(3, run)["diagnosis"]["version"], 1)
        self.assertEqual(self.ok(self.op.get(BASE + "/tasks/" + run))["items"][0]["result"], original)
