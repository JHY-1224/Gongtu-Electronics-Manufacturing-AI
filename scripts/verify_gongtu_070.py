"""Validate 0.7.0 through real loopback HTTP services and Chrome using fixed DEMO records."""

import argparse
import hashlib
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import time
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from .import_decision_knowledge_drafts import submit
from .verify_demo_integration import ROOT, SINCE, UNTIL, authenticate, free_ports, receive, spawn, verify_browser

sys.path.insert(0, str(ROOT / "tests"))
from test_gongtu_052 import board
from test_gongtu_070 import decision_fixture, waveform_fixture

BASE = "/api/platform"
ORDER = "WO-DEMO-01"
WINDOW = {"since": SINCE, "until": UNTIL}
STUDY = "/decision"


def run(chrome=None, evidence_dir=None, *, expected_version="0.7.0", expected_migration=10):
    with ExitStack() as stack:
        directory = Path(stack.enter_context(TemporaryDirectory(prefix="gongtu-070-decision-")))
        workspace = directory / "workspace"
        ports = free_ports(3)
        urls = [f"http://127.0.0.1:{port}" for port in ports]
        fixture = directory / "decision.json"
        fixture.write_text(json.dumps(decision_fixture(), ensure_ascii=False, sort_keys=True))
        env = dict(os.environ, GONGTU_RUNTIME_DIR=str(workspace), GONGTU_MODEL_ROOT=str(directory / "unused-models"),
                   GONGTU_REQUIRE_LOGIN="1", GONGTU_WORKER="1", GONGTU_MES_URL=urls[0], GONGTU_EQUIPMENT_URL=urls[1],
                   HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        for source in ("MES", "EQUIPMENT"):
            for key in ("TOKEN", "REPLAY_TOKEN"):
                env[f"GONGTU_{source}_{key}"] = secrets.token_urlsafe(24)
        password = secrets.token_urlsafe(20)
        accounts = """
import sys
from gongtu.enterprise.schema import migrate
from gongtu.enterprise.security import Access
from gongtu.runtime import RUNTIME
from gongtu.store import Store
store = Store(RUNTIME / 'inspections.sqlite3')
migrate(store)
for name, role in [('demo-op', 'operator'), ('demo-viewer', 'viewer'), ('demo-qa', 'reviewer')]:
    Access(store).create_user(name, name, role, sys.stdin.readline().strip())
"""
        subprocess.run([sys.executable, "-B", "-c", accounts], cwd=ROOT, env=env, input=(password + "\n") * 3,
                       text=True, check=True, capture_output=True)

        def client(url=urls[2]):
            return stack.enter_context(httpx.Client(base_url=url, trust_env=False, timeout=30))

        for kind, port, url in zip(("mes", "equipment"), ports[:2], urls[:2], strict=True):
            log = directory / (kind + ".log")
            process = spawn(stack, [sys.executable, "-B", "-m", "gongtu.mock", kind, "--port", str(port),
                                    "--dataset", str(fixture)], env, log)
            assert receive(client(url), "/health", process, log)["environment"] == "demo"
        log = directory / "workbench.log"
        server = spawn(stack, [sys.executable, "-B", "-m", "gongtu", "--port", str(ports[2])], env, log)
        op, qa, viewer = client(), client(), client()
        version = receive(op, "/openapi.json", server, log)["info"]["version"]
        assert version == expected_version, (version, expected_version)
        assert op.get(BASE + STUDY + "/dashboard").status_code == 401
        for name, session in (("demo-op", op), ("demo-qa", qa), ("demo-viewer", viewer)):
            authenticate(session, name, password)

        def post(route, session=op, **body):
            return session.post(BASE + route, json=body).raise_for_status().json()

        def get(route, session=op, **params):
            return session.get(BASE + route, params=params).raise_for_status().json()

        timings = {}

        def measure(name, call):
            started = time.perf_counter()
            result = call()
            timings[name] = round((time.perf_counter() - started) * 1000, 2)
            return result

        imports = {
            "mes": post("/connections/mes/sync", as_of=UNTIL),
            "equipment": post("/connections/equipment/sync"),
        }
        drafts = submit(op)
        assert len(drafts) == 10 and all(row["state"] == "draft" and row["processing"] == "ready" for row in drafts)
        assert submit(op) == drafts
        print("services-and-sync", file=sys.stderr, flush=True)

        def publish(title, content, **metadata):
            body = {"space": "pcba", "title": title, "kind": "document", "source_ref": "0.7.0 固定验收合成材料"} | metadata
            uploaded = op.post(BASE + "/knowledge", data={"metadata": json.dumps(body)}, files={
                "file": ("decision-demo.txt", content.encode(), "text/plain"),
            }).raise_for_status().json()
            ident = uploaded["id"]
            for action in ("approve", "publish"):
                post(f"/knowledge/{ident}/versions/1/decision", qa, action=action,
                     expected_active=None, reason="验证隔离环境的来源和原文位置")
            return get(f"/knowledge/{ident}/versions/1")

        def register(step, equipment, feature, unit, lower, upper):
            recipe = f"DEMO-{step}-R1"
            document = publish(f"DEMO {step} 规格", f"DEMO {step} {feature} 下限 {lower} 上限 {upper} {unit}，仅模拟。",
                               process_ref=step, device_ref=equipment, product_model="CTRL-V1", recipe_revision=recipe)
            request = {"model_id": "CTRL-V1", "step": step, "equipment_id": equipment, "recipe_revision": recipe,
                       "feature": feature, "unit": unit, "lower": lower, "upper": upper, "expected_revision": 0,
                       "effective_from": SINCE, "spec_document_id": document["id"], "spec_version": 1,
                       "spec_locator": document["chunks"][0]["locator"], "environment": "demo", "review_reason": "模拟限值验收"}
            route = BASE + STUDY + "/process/windows"
            assert op.post(route, json=request).status_code == 403
            assert qa.post(route, json=request | {"recipe_revision": "WRONG"}).status_code == 409
            assert post(STUDY + "/process/windows", qa, **request)["revision"] == 1
            return document["id"]

        spi_guide = register("SPI", "SPI-01", "paste_volume", "%", "70", "120")
        register("REFLOW", "REFLOW-01", "peak_temperature", "degC", "200", "245")
        scope = WINDOW | {"work_order": ORDER}
        process = measure("process_100", lambda: get(STUDY + "/process", **scope))
        assert (process["population"]["boards"], process["pages"]) == (100, 4), process["population"]
        assert [process["first_pass"][key] for key in ("numerator", "denominator", "unknown", "failed")] == [97, 99, 1, 2]
        assert process["aoi_defects"] == [{"category": "solder_bridge", "confirmed_events": 2}]
        assert process["boards"][-1]["missing_stages"] == ["AOI"]
        control_batch = get(STUDY + "/process", **WINDOW, batch="BATCH-02", compare_batch="BATCH-01")
        assert control_batch["comparison_grain"] == "two_independent_batches_no_pooling"
        assert control_batch["first_pass"]["unknown"] == 1 and control_batch["comparison"]["population"]["boards"] == 100
        print("process-basis", file=sys.stderr, flush=True)

        def parameter(step, feature):
            return next(p for p in process["parameters"] if p["scope"]["step"] == step and p["scope"]["feature"] == feature)

        spi = parameter("SPI", "paste_volume")
        confirmed = {"BOARD-001", "BOARD-002"}
        flagged = {item["board_id"] for item in spi["anomalies"]}
        usable = {item["board_id"] for item in spi["trend"] if item["specification_result"] == "within_limits"} | flagged
        assert len(usable) == 100 and flagged == confirmed, spi["window_counts"]
        assert spi["specification"][0]["source"]["id"] == spi_guide
        assert spi["spc"]["status"] == "exploratory" and spi["capability"]["status"] == "withheld"
        peak = parameter("REFLOW", "peak_temperature")
        assert {item["board_id"] for item in peak["anomalies"]} == {"BOARD-001"}, peak["window_counts"]
        assert any(profile["result"]["peak_c"] == "260" for profile in process["reflow"] if profile["status"] == "measured")
        assert any(entry["scope"]["feature"] == "paste_height" for entry in process["parameters"])
        assert all(entry.get("causal_status") != "confirmed" for entry in process["associations"])

        vision = publish("AOI 已复判焊桥导读", "solder_bridge AOI 焊桥需核对同点原图与人工复判证据。", space="vision")
        visual = measure("visual_same_board", lambda: get(STUDY + "/visual", **scope, sn="SN-DEMO-001",
                                                           board_id="BOARD-001", control_sn="SN-DEMO-003"))
        assert any(item["id"] == vision["id"] and item["version"] == 1 and item["locator"] for item in visual["cases"])
        assert {row["defect_scope"] for row in visual["records"]} == {"visible_surface", "source_xray_field"}
        assert visual["control"]["board"]["sn"] == "SN-DEMO-003"
        scoped = next(row for row in visual["equipment_context"] if row["equipment_id"] == "AOI-01")
        assert [row["reference"]["id"] for row in scoped["readings"]] == ["DEMO-AOI-01-AT-PASSAGE"]
        assert not any(row["equipment_id"] == "VFD-01" for row in visual["equipment_context"])
        image_receipts, image_files = [], {}
        picked = [row for row in visual["records"] + visual["control"]["records"] if row.get("original_url")]
        assert len(picked) >= 3
        for row in picked:
            original = op.get(row["original_url"]).raise_for_status().content
            assert hashlib.sha256(original).hexdigest() == row["sha256"]
            assert viewer.get(row["preview_url"]).status_code == 200
            filename = row["source"]["id"] + ".png"
            image_files[filename] = original
            image_receipts.append({"stage": row["stage"], "record": row["source"]["id"], "sha256": row["sha256"],
                                   "file": "originals/" + filename})
        assert op.get(BASE + STUDY + "/visual", params=scope | {"sn": "SN-DEMO-001", "board_id": "BOARD-002"}).status_code == 404

        equipment = measure("equipment_motor", lambda: get(STUDY + "/equipment", equipment_id="MOTOR-01",
                            point_id="LINE_I", since="2026-12-10T01:16:00Z", until=UNTIL,
                            baseline_since=SINCE, baseline_until="2026-12-10T01:15:00Z", cadence_s="120", maintenance_ref="DEMO-MOTOR-R1"))
        current = equipment["points"]["LINE_I"]
        assert current["baseline"]["state"] == "unusual_vs_baseline" and current["quality"]["missing"] == 1
        assert current["limit"] is None and any(point["rate_per_second"] for point in current["points"])
        assert current["maintenance_comparison"]["state"] == "comparable"
        manual = publish("DEMO 变频器手册 TEST-R1", "DEMO-VFD-OV 模拟报警台账与来源规范。", space="electrical",
                         manufacturer="DEMO", equipment_model="DEMO-inverter", source_version="TEST-R1")
        card_body = {"title": "DEMO-VFD-OV 报警知识卡", "manufacturer": "DEMO", "equipment_model": "DEMO-inverter",
                     "alarm_code": "DEMO-VFD-OV", "description": "固定演示报警", "trigger": "模拟记录进入报警表",
                     "possible_causes": ["待复核日志与设备标识"], "checks": ["核对同设备、同时间运行记录"],
                     "manual_document_id": manual["id"], "manual_version": 1, "manual_locator": manual["chunks"][0]["locator"],
                     "applicable_version": "TEST-R1"}
        route = "/knowledge-center/alarm-cards"
        assert op.post(BASE + route, json=card_body | {"applicable_version": "WRONG"}).status_code == 422
        card = post(route, **card_body)
        for action in ("approve", "publish"):
            post(f"/knowledge/{card['id']}/versions/1/decision", qa, action=action, expected_active=None, reason="审核演示手册引用")
        inverter = get(STUDY + "/equipment", **WINDOW, equipment_id="VFD-01")
        assert any(item["id"] == card["id"] for item in inverter["applicable_alarm_knowledge"]["DEMO-VFD-OV"])
        assert {row["code"] for row in inverter["equipment_alarms"]} == {"DEMO-VFD-OV"}
        assert all(row["equipment_id"] == "VFD-01" for row in inverter["equipment_alarms"])
        missing = get(STUDY + "/equipment", **WINDOW, equipment_id="VFD-01", point_id="NO_DATA")
        assert missing["points"]["NO_DATA"]["statistics"]["count"] == 0

        ledger = "DEMO-WAVE-01"
        for asset in (ledger, "DEMO-WAVE-02"):
            post("/equipment", equipment_id=asset, equipment_type="motor", name=asset,
                 manufacturer="DEMO", model="LAB", factory="HD-01", line="SMT-L01")
        post(f"/equipment/{ledger}/points", point_id="wave", metric="vibration", unit="mm/s", value_kind="waveform")
        signal_api = f"{STUDY}/equipment/{ledger}/signals"
        wave = waveform_fixture()
        assert viewer.post(BASE + signal_api, json=wave).status_code == 403
        signal = post(signal_api, **wave)
        assert post(signal_api, **wave)["replayed"]
        assert op.post(BASE + signal_api, json=wave | {"samples": ["0"] * 128}).status_code == 409
        signal_path = signal_api + "/" + signal["id"]
        spectrum = measure("waveform_fft", lambda: get(signal_path + "/spectrum"))
        assert spectrum["peaks"][0]["frequency_hz"] == 16 and spectrum["original_sha256"] == signal["sha256"]
        assert op.get(BASE + f"{STUDY}/equipment/DEMO-WAVE-02/signals/{signal['id']}").status_code == 404
        print("equipment-and-spectrum", file=sys.stderr, flush=True)

        def report(run_id, key):
            started = time.monotonic()
            while time.monotonic() - started < 65:
                batch = get(f"/tasks/{run_id}")
                item = batch["items"][0]
                if item["state"] == "succeeded":
                    timings[key] = round((time.monotonic() - started) * 1000, 2)
                    return batch, item["result"]
                if item["state"] == "failed":
                    print("\n".join(log.read_text().splitlines()[-35:]), file=sys.stderr)
                    raise RuntimeError(item["error"])
                time.sleep(0.12)
            raise RuntimeError("专业诊断未在测试时窗内完成")

        def queue(scenario, title, **target):
            return post("/diagnostic-scenarios", scenario=scenario, request_key="decision-" + scenario,
                        question=title, **WINDOW, use_model=False, **target)["id"]

        full_id = queue("joint", "0.7.0 百板联合诊断", work_order=ORDER)
        full_batch, full = report(full_id, "joint_100")
        assert len(full_batch["query_batches"]) == 4 and full["product_count"] == 100
        assert full["causal_status"] == "independent_verification_required"
        assert full["contrary_evidence"] and full["draft"]["requires_human_approval"]
        required = {"inputs", "output", "sources", "state", "version", "elapsed_ms"}
        for receipt in full["professional_tools"]:
            assert required <= receipt.keys() and receipt["state"] == "executed", receipt.get("reason")
        assert all(row.get("requires_review") for row in full["possible_causes"])
        eq, eq_out = report(queue("equipment", "0.7.0 变频器专项", equipment_id="VFD-01"), "equipment_diagnostic")
        assert all(row["output"]["equipment"]["equipment_id"] == "VFD-01" for row in eq_out["professional_tools"])
        _, quality = report(queue("quality", "0.7.0 单板质量", sn="SN-DEMO-001"), "quality_diagnostic")
        assert quality["visual"]["original_verified"]
        assert any(row["tool"] == "同板视觉证据" and row["state"] == "executed" for row in quality["professional_tools"])
        reviewed = post(f"/diagnostics/{full_id}/reviews", qa, expected_revision=0,
                        decision="needs_evidence", note="DEMO 需补同板正常对照和晚到 AOI")
        original = reviewed["items"][0]["result"]
        assert original["human_review_status"] == "needs_evidence"
        assert get(f"/tasks/{full_id}", session=qa)["items"][0]["result"] == original
        print("joint-diagnostics-and-review", file=sys.stderr, flush=True)

        dashboard = measure("dashboard", lambda: get(STUDY + "/dashboard", **scope))
        assert dashboard["coverage"]["numerator"] == 100 and dashboard["production_coverage"]["denominator"] == 100
        assert any(item["id"] == full_id for item in dashboard["pending_diagnostics"])
        workflow = "/production/traceability/workflow"
        assert get(workflow, **board(100), diagnostic_run_id=full_id)["diagnosis"]["needs_revision"] is False

        def sync_followup():
            imports["mes_followup"] = post("/connections/mes/sync")
            updated = get(workflow, **board(100), diagnostic_run_id=full_id)["diagnosis"]
            assert updated["needs_revision"] and any(row["id"] == "AOI-100" for row in updated["new_evidence"])
            assert viewer.post(BASE + revision_route, json=board(100)).status_code == 403

        revision_route = f"/diagnostic-scenarios/{full_id}/revisions"

        def check_revision(revision):

            assert revision["report_revision"]["version"] == 2
            assert post(revision_route, **board(100))["id"] == revision["id"]
            revised, result = report(revision["id"], "revision_100")
            assert revised["report_revision"]["parent_run_id"] == full_id
            assert result["product_results"][-1]["missing_inspection_stages"] == []
            assert get(f"/tasks/{full_id}")["items"][0]["result"] == original
            return revision

        def browser_flow(call, evaluate, wait_for, click, page):
            def visible(value):
                wait_for("document.querySelector('#platform-content')?.innerText.includes(" + json.dumps(value) + ")")

            page("dashboard")
            for value in ("制造运营驾驶舱", "WO-DEMO-01", "97/99", "缺测板 1", "DEMO-VFD-OV"):
                visible(value)
            click("查看工序计算依据")
            for value in ("专业工艺分析", "高于规格上限", "同板回流工艺", "AOI"):
                visible(value)
            page("dashboard")
            click("分析 VFD-01")
            visible("DEMO-VFD-OV")
            page("dashboard")
            click("追溯 SN-DEMO-100")
            visible("同板产品追溯")
            visible("AOI · 暂无记录")
            assert evaluate("new URLSearchParams(location.hash.split('?')[1]).get('board_id')") == "BOARD-100"

            call("Page.navigate", url=urls[2] + "/#process?work_order_id=WO-DEMO-01&product_sn=SN-DEMO-001&board_id=BOARD-001")
            visible("同板产品追溯")
            click("同板视觉比较")
            evaluate("document.querySelector('#enterprise-form [name=control_sn]').value='SN-DEMO-003'")
            click("核对同板原件")
            for value in ("同板视觉比较 · SN-DEMO-001", "对照板 SN-DEMO-003", "可见表面", "X 射线覆盖区", "已发布相关案例", "同板过站时间内的设备运行记录"):
                visible(value)
            page("tasks")
            click("查看 0.7.0 百板联合诊断")
            for value in ("专业分析证据", "因果状态待独立核验", "工单共 100 板", "需要补证"):
                visible(value)
            evaluate(
                "[...document.querySelectorAll('summary')].find(item => item.textContent === '查看缺测板').click()")
            click("追溯 SN-DEMO-100")
            click("创建补证任务")
            evaluate("document.querySelector('#enterprise-form [name=note]').value='验收晚到 AOI 时补证'")
            click("提交补证")
            visible("AOI · 待补证")
            sync_followup()
            call("Page.reload")
            visible("AOI · 已有新增证据")
            click("返回原联合诊断")
            visible("同板新增证据")
            visible("有新增证据，建议重新诊断")
            click("用新增证据重新诊断")
            wait_for("new URLSearchParams(location.hash.split('?')[1]).get('diagnostic_run_id') !== " + json.dumps(full_id))
            run_id = evaluate("new URLSearchParams(location.hash.split('?')[1]).get('diagnostic_run_id')")
            assert run_id
            revision = check_revision(get("/tasks/" + run_id))
            call("Page.reload")
            visible("诊断报告 v2")
            visible("专业分析证据")
            return revision, ["dashboard_scope_and_count", "calculation_and_specification_drilldown", "vfd_alarm_drilldown",
                    "exact_missing_board_traceability", "visual_control_modalities_and_citation", "joint_evidence_and_review",
                    "missing_board_evidence_task", "late_evidence_and_report_history"]

        if chrome:
            revision, browser = verify_browser(stack, chrome, directory, env, urls[2], password, browser_flow)
        else:
            sync_followup()
            revision, browser = check_revision(post(revision_route, **board(100))), []

        with closing(sqlite3.connect((workspace / "inspections.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
            migration = db.execute("SELECT max(version) FROM enterprise_migrations").fetchone()[0]
            assert migration == expected_migration, (migration, expected_migration)
        citation = next(row for row in visual["cases"] if row["id"] == vision["id"])
        if evidence_dir:
            originals = evidence_dir / "originals"
            originals.mkdir(parents=True, exist_ok=True)
            for filename, raw in image_files.items():
                (originals / filename).write_bytes(raw)
            receipts = {
                "draft-intake.json": drafts,
                "search-citations.json": {"visual_case": citation, "vfd_card": inverter["applicable_alarm_knowledge"]},
                "diagnostic-audit.json": {"first_report_tools": original["professional_tools"], "review": original["human_review_status"],
                                          "revision": revision["report_revision"]},
            }
            for filename, contents in receipts.items():
                (evidence_dir / filename).write_text(json.dumps(contents, ensure_ascii=False, indent=2) + "\n")
        return {
            "version": version, "environment": "demo", "database": "temporary", "model_inference": False,
            "outcome": "passed", "services": 3, "fixture_revision": "20261211-decision-070-fixed-v1",
            "fixture_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
            "migration": migration, "integrity": "ok", "ready_unpublished_guides": len(drafts), "imports": {key: item["inserted"] for key, item in imports.items()},
            "elapsed_ms": timings, "first_pass_before_late_AOI": process["first_pass"], "query_pages": process["pages"],
            "qualification_fixture": {"scope": "DEMO SPI paste_volume",
                                       "true_positive": len(flagged & confirmed), "false_positive": len(flagged - confirmed),
                                       "false_negative": len(confirmed - flagged), "true_negative": len(usable - flagged - confirmed)},
            "peak_anomalies": [item["board_id"] for item in peak["anomalies"]], "motor_baseline": current["baseline"],
            "vision_equipment_context": [row["reference"]["id"] for row in scoped["readings"]],
            "vfd_knowledge_exact": True, "maintenance_comparison": current["maintenance_comparison"],
            "batch_comparison_boards": [control_batch["population"]["boards"], control_batch["comparison"]["population"]["boards"]],
            "spectrum_peak_hz": spectrum["peaks"][0]["frequency_hz"], "images": image_receipts,
            "knowledge_reference": {"version": 1, "locator": next(r["locator"] for r in visual["cases"] if r["id"] == vision["id"])},
            "run_ids": {"initial": full_id, "revised": revision["id"], "equipment": eq["id"]},
            "preserved_report_sha256": hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest(),
            "http_cases": ["normal_specification", "outside_specification", "spi_abnormal", "aoi_concentration",
                           "same_board_reflow", "motor_drift", "vfd_alarm", "missing_data", "cross_device_guard",
                           "coexistence_no_causality", "normal_visual_control", "100_board_joint", "knowledge_citation",
                           "human_review_and_followup", "immutable_revision"],
            "chrome_checks": browser,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", type=Path, help="run supervisor workflows in this real Chrome executable")
    parser.add_argument("--evidence-dir", type=Path, help="save verified DEMO originals, citations and report receipts")
    parser.add_argument("--expected-version", default="0.7.0")
    parser.add_argument("--expected-migration", type=int, default=10)
    args = parser.parse_args()
    print(json.dumps(run(args.chrome, args.evidence_dir, expected_version=args.expected_version,
                         expected_migration=args.expected_migration), ensure_ascii=False, indent=2))
