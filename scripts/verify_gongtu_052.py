"""Exercise the 0.5.2 supervisor workflow in isolated HTTP services and real Chrome."""

import argparse
import base64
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
from urllib.parse import urlencode

import httpx

from .verify_demo_integration import ROOT, SINCE, UNTIL, authenticate, free_ports, receive, spawn, verify_browser

sys.path.insert(0, str(ROOT / "tests"))
from test_gongtu_052 import BASE, INITIAL, INTERMEDIATE, TASKS, LINKS, WORKFLOW, board, workflow_fixture
from test_inspection_workflow import AOI, SPI, export


def run(chrome, *, expected_version="0.5.2", expected_migration=8):
    with ExitStack() as stack:
        directory = Path(stack.enter_context(TemporaryDirectory(prefix="gongtu-052-workflow-")))
        ports = free_ports(3)
        mes_url, equipment_url, app_url = [f"http://127.0.0.1:{port}" for port in ports]
        workspace = directory / "workspace"
        dataset = workflow_fixture()
        fixture = directory / "source.json"
        fixture.write_text(json.dumps(dataset, ensure_ascii=False))
        env = dict(os.environ, GONGTU_RUNTIME_DIR=str(workspace), GONGTU_MODEL_ROOT=str(directory / "unused-models"),
                   GONGTU_REQUIRE_LOGIN="1", GONGTU_WORKER="1", GONGTU_MES_URL=mes_url,
                   GONGTU_EQUIPMENT_URL=equipment_url, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        for source in ("MES", "EQUIPMENT"):
            for key in ("TOKEN", "REPLAY_TOKEN"):
                env[f"GONGTU_{source}_{key}"] = secrets.token_urlsafe(24)
        password = secrets.token_urlsafe(20)
        setup = """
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
        subprocess.run([sys.executable, "-B", "-c", setup], cwd=ROOT, env=env, input=(password + "\n") * 3,
                       text=True, check=True, capture_output=True)

        def client(url=app_url):
            return stack.enter_context(httpx.Client(base_url=url, trust_env=False, timeout=25))

        for kind, url, port in zip(("mes", "equipment"), (mes_url, equipment_url), ports[:2], strict=True):
            logfile = directory / (kind + ".log")
            process = spawn(stack, [sys.executable, "-B", "-m", "gongtu.mock", kind, "--port", str(port),
                                    "--dataset", str(fixture)], env, logfile)
            assert receive(client(url), "/health", process, logfile)["environment"] == "demo"
        logfile = directory / "workbench.log"
        process = spawn(stack, [sys.executable, "-B", "-m", "gongtu", "--port", str(ports[2])], env, logfile)
        op = client()
        version = receive(op, "/openapi.json", process, logfile)["info"]["version"]
        assert version == expected_version, (version, expected_version)
        assert op.get(WORKFLOW + "/workflow", params=board(1)).status_code == 401
        authenticate(op, "demo-op", password)
        viewer = client()
        authenticate(viewer, "demo-viewer", password)

        def post(route, **body):
            return op.post(BASE + route, json=body).raise_for_status().json()

        def detail(identity, run_id=None):
            return op.get(WORKFLOW + "/workflow", params=identity | (
                {"diagnostic_run_id": run_id} if run_id else {})).raise_for_status().json()

        receipts = {"initial_mes": post("/connections/mes/sync", as_of=INITIAL)["inserted"],
                    "gateway": post("/connections/equipment/sync")["inserted"]}
        timings = {}

        def report(ident, label):
            started = time.monotonic()
            while time.monotonic() - started < 60:
                batch = op.get(f"{BASE}/tasks/{ident}").raise_for_status().json()
                item = batch["items"][0]
                if item["state"] == "succeeded":
                    timings[label] = round((time.monotonic() - started) * 1000)
                    return batch, item["result"]
                if item["state"] == "failed":
                    raise RuntimeError(item["error"])
                time.sleep(.1)
            raise RuntimeError("诊断未按时完成")

        def queue_run(key, question):
            return post("/diagnostic-scenarios", request_key=key, scenario="joint", question=question,
                        since=SINCE, until=UNTIL, work_order="WO-DEMO-01")["id"]

        multi = queue_run("supervisor-multi", "验收多板缺测")
        batch, prior_multi = report(multi, "multi")
        assert len(batch["query_batches"]) == 4
        assert prior_multi["product_count"] == 100
        assert [(item["board_id"], item["missing_inspection_stages"]) for item in prior_multi["product_results"]
                if item["missing_inspection_stages"]] == [("BOARD-001", ["FCT"]), ("BOARD-100", ["AOI"])]
        checks = []

        def exercise(call, evaluate, wait_for, click, page):
            def visible(value):
                wait_for("document.querySelector('#platform-content').innerText.includes(" + json.dumps(value) + ")")

            def fill(form, values):
                evaluate("for (const [key, value] of Object.entries(" + json.dumps(values) +
                         ")) document.querySelector(" + json.dumps(form) + ").elements[key].value = value")

            def login_as(username, role):
                evaluate("document.querySelector('#staff-session').click()")
                click("退出")
                wait_for("document.querySelector('#staff-session').textContent === '登录'")
                evaluate("document.querySelector('#staff-session').click()")
                fill("#enterprise-form", {"username": username, "password": password})
                evaluate("document.querySelector('#enterprise-submit').click()")
                wait_for("document.querySelector('#staff-session').textContent.includes(" + json.dumps(role) + ")")

            def current_run():
                return evaluate("new URLSearchParams(location.hash.split('?')[1]).get('diagnostic_run_id')")

            def missing():
                evaluate("[...document.querySelectorAll('summary')].find(el => el.textContent==='查看缺测板').click()")

            def new_task(stage):
                click("创建补证任务")
                fill("#enterprise-form", {"stage": stage, "note": "等待同板原始工序证据"})
                click("提交补证")
                visible(stage + " · 待补证")

            def select_file(selector, name, datatype, content):
                data = base64.b64encode(content).decode()
                evaluate("(() => { const files = new DataTransfer(); files.items.add(new File([Uint8Array.from(atob(" +
                         json.dumps(data) + "), char => char.charCodeAt(0))], " + json.dumps(name) +
                         ", {type:" + json.dumps(datatype) + "})); document.querySelector(" +
                         json.dumps(selector) + ").files = files.files; })()")

            def from_url():
                return evaluate("Object.fromEntries(new URLSearchParams(location.hash.split('?')[1]))")

            page("tasks")
            click("查看 验收多板缺测")
            visible("工单共 100 板 · 已覆盖 100 板 · 2 板缺检测记录")
            missing()
            visible("BOARD-001 · 缺 FCT")
            visible("BOARD-100 · 缺 AOI")
            click("追溯 SN-DEMO-001")
            visible("同板产品追溯")
            assert from_url() == board(1) | {"diagnostic_run_id": multi}
            for value in ("FCT · 暂无记录", "BOM 未配置", "QC-1", "RW-1", "RT-1", "人工审核状态", "处置时间线"):
                visible(value)
            click("关联案件 QC-1")
            visible("已关联")
            assert op.post(LINKS, json=board(1) | {"case_source": "mes", "case_id": "QC-1"}).status_code == 200
            assert len(detail(board(1))["case_links"]) == 1
            checks.extend(["100-board-order", "multi-board-missing", "bom-not-configured", "existing-quality-case",
                           "existing-repair-retest-review", "same-board-case-link-dedup"])
            for resource in ("AOI-001", "AXI-001"):
                selector = f'a[download][href$="/{resource}"]'
                href = evaluate("document.querySelector(" + json.dumps(selector) + ").getAttribute('href')")
                raw = op.get(href).raise_for_status().content
                source = "inspections/" + resource.split("-")[0].lower()
                expected = next(row["fields"]["image"]["sha256"] for row in dataset["records"][source]
                                if row["source_record_id"] == resource)
                assert hashlib.sha256(raw).hexdigest() == expected
            checks.append("mes-aoi-axi-original-sha256")

            click("返回原联合诊断")
            visible("同板新增证据")
            assert current_run() == multi
            receipts["intermediate_mes"] = post("/connections/mes/sync", as_of=INTERMEDIATE)["inserted"]
            single = queue_run("supervisor-single", "验收单板缺测")
            _, prior_single = report(single, "single")
            page("tasks")
            click("查看 验收单板缺测")
            visible("工单共 100 板 · 已覆盖 100 板 · 1 板缺检测记录")
            missing()
            click("追溯 SN-DEMO-100")
            visible("AOI · 暂无记录")
            assert from_url() == board(100) | {"diagnostic_run_id": single}
            new_task("AOI")
            initial_id = detail(board(100), single)["evidence_tasks"][0]["id"]
            call("Page.reload")
            visible("AOI · 待补证")
            assert from_url() == board(100) | {"diagnostic_run_id": single}
            page("process")
            click("DEMO 产品追溯")
            fill("#enterprise-form", {"sn": "SN-DEMO-100"})
            click("查询追溯")
            click("打开同板追溯 SN-DEMO-100")
            assert from_url() == board(100)
            new_task("AOI")
            assert [item["id"] for item in detail(board(100))["evidence_tasks"]] == [initial_id]
            checks.extend(["one-board-missing-aoi", "exact-deep-link-and-reload", "evidence-request-cross-entry-dedup",
                           "return-to-original-run"])

            call("Page.navigate", url=app_url + "/#process?" + urlencode(board(100) | {"diagnostic_run_id": single}))
            visible("AOI · 待补证")
            receipts["final_mes"] = post("/connections/mes/sync")["inserted"]
            assert post("/connections/mes/sync")["inserted"] == 0
            click("刷新")
            visible("AOI · 已有新增证据")
            visible("有新增证据，建议重新诊断")
            visible("来源 mes")
            visible("AOI-100")
            click("返回原联合诊断")
            visible("同板新增证据")
            visible("AOI-100")
            click("用新增证据重新诊断")
            wait_for("new URLSearchParams(location.hash.split('?')[1]).get('diagnostic_run_id') !== " + json.dumps(single))
            revised = current_run()
            revised_batch, revised_result = report(revised, "revision")
            click("刷新状态")
            visible("诊断报告 v2")
            visible("0 板缺检测记录")
            assert revised_batch["report_revision"]["parent_run_id"] == single
            assert revised_batch["report_revision"]["evidence"][0]["id"] == "AOI-100"
            assert revised_result["product_count"] == 100
            original = op.get(f"{BASE}/tasks/{single}").raise_for_status().json()
            assert original["items"][0]["result"] == prior_single
            replay = op.post(f"{BASE}/diagnostic-scenarios/{single}/revisions", json=board(100))
            assert replay.status_code == 200 and replay.json()["id"] == revised
            evaluate("[...document.querySelectorAll('summary')].find(el => el.textContent==='报告版本历史').click()")
            click("查看 v1")
            visible("1 板缺检测记录")
            checks.append("late-evidence-version-2-retains-original-report")

            page("inspection")
            click("导入 SPI")
            select_file("#spi-form [name=file]", "spi.csv", "text/csv", export(SPI))
            click("校验并导入")
            wait_for("document.querySelector('#ledger-message').innerText.includes('SPI 导入完成')")
            login_as("demo-qa", "审阅")
            page("inspection")
            click(SPI["board_id"])
            click("登记AOI 人工复判")
            fill("#workflow-form", {key: str(value) for key, value in AOI.items() if key not in
                                    {"expected_revision"}})
            click("保存证据")
            wait_for("document.querySelector('#detail-content').innerText.includes('待返修')")
            click("关联 AXI 原图")
            fill("#axi-import-form", {"board_id": SPI["board_id"], "source": "WORKFLOW-AXI",
                                      "event_id": "WORKFLOW-AXI-01", "image_id": "WORKFLOW-FRAME-01"})
            content = base64.b64decode(dataset["images"]["AXI-001"])
            select_file("#axi-import-form [name=file]", "axi.png", "image/png", content)
            click("导入并关联")
            wait_for("document.querySelector('#ledger-message').innerText.includes('AXI 原图已关联')")
            original = op.get(evaluate("document.querySelector('#axi-original').getAttribute('href')")).raise_for_status()
            assert original.content == content
            checks.extend(["legacy-spi-import", "legacy-aoi-review", "legacy-axi-original-roundtrip"])

            if expected_migration >= 11:
                def evidence_action(label, values, expected):
                    selector = "[...document.querySelectorAll('#platform-content button')].find(b => b.textContent === " + json.dumps(label) + ")"
                    wait_for("Boolean(" + selector + ")")
                    evaluate(selector + ".click()")
                    wait_for("document.querySelector('#enterprise-dialog').open && Boolean(document.querySelector('#enterprise-form [name=note]'))")
                    fill("#enterprise-form", values)
                    assert evaluate("document.querySelector('#enterprise-form').checkValidity()"), evaluate(
                        "Array.from(document.querySelector('#enterprise-form').elements, e => [e.name,e.value,e.required])")
                    wait_for("!document.querySelector('#enterprise-submit').disabled")
                    evaluate("document.querySelector('#enterprise-submit').click()")
                    wait_for("!document.querySelector('#enterprise-dialog').open || !document.querySelector('#enterprise-form .form-message').hidden")
                    assert not evaluate("document.querySelector('#enterprise-dialog').open"), evaluate(
                        "document.querySelector('#enterprise-form .form-message').textContent")
                    visible(expected)

                login_as("demo-qa", "审阅")
                page("dashboard")
                click("异常补证工作队列")
                visible("待分派")
                click("进入同板处置")
                visible("AOI · 已有新增证据")
                evidence_action("指派", {"assignee": "demo-op", "reviewer": "demo-qa",
                                         "due_at": "2099-12-12T17:00:00+08:00", "note": "分派给当前班组"}, "待认领")
                login_as("demo-op", "操作")
                call("Page.navigate", url=app_url + "/#process?" + urlencode(board(100)))
                visible("待认领")
                evidence_action("认领", {"note": "已接手并核对原件"}, "处理中")
                evidence_action("提交本轮证据", {"note": "提交同板 AOI 原件"}, "待验收")
                login_as("demo-qa", "审阅")
                call("Page.navigate", url=app_url + "/#process?" + urlencode(board(100)))
                visible("待验收")
                evidence_action("验收通过", {"note": "同板原件完整，完成本轮补证验收"}, "已验收")
                checks.extend(["supervisor-evidence-queue-and-assignment", "operator-claim-and-submit",
                               "independent-evidence-acceptance"])

            login_as("demo-viewer", "查阅")
            call("Page.navigate", url=app_url + "/#process?" + urlencode(board(1)))
            visible("QC-1")
            assert not evaluate("[...document.querySelectorAll('#platform-content button')].some(b => "
                                "b.textContent.includes('创建补证任务') || b.textContent.includes('关联案件'))")
            response = call("Runtime.evaluate", awaitPromise=True, returnByValue=True, expression=
                            f"fetch({json.dumps(TASKS)}, {{method:'POST', headers:{{'Content-Type':'application/json'}},"
                            f"body: JSON.stringify({json.dumps(board(1) | {'stage': 'FCT', 'note': 'denied'})})}}).then(r=>r.status)")
            assert response["result"]["value"] == 403
            denied = call("Runtime.evaluate", awaitPromise=True, returnByValue=True, expression=
                          "fetch('/api/platform/quality/cases/close', {method:'POST',"
                          "headers:{'Content-Type':'application/json'},body:JSON.stringify({inspection_id:'denied',"
                          "evidence_ref:'denied',conclusion:'denied'})}).then(r=>r.status)")
            assert denied["result"]["value"] == 403
            call("Page.navigate", url=app_url + "/#process?" + urlencode(board(1) | {"diagnostic_run_id": multi}))
            wait_for("document.querySelector('#platform-status').innerText.includes('未找到可访问的诊断任务')")
            checks.append("viewer-read-only-and-private-run-denied")
            assert viewer.post(TASKS, json=board(1) | {"stage": "FCT", "note": "denied"}).status_code == 403
            return {"checks": checks, "missing_boards": [2, 1, 0], "reports": [multi, single, revised], "revision": 2}

        browser = verify_browser(stack, chrome, directory, env, app_url, password, exercise)
        with closing(sqlite3.connect((workspace / "inspections.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            migration = db.execute("SELECT max(version) FROM enterprise_migrations").fetchone()[0]
            assert migration == expected_migration, (migration, expected_migration)
            assert db.execute("SELECT count(*) FROM board_evidence_tasks").fetchone() == (1,)
            assert db.execute("SELECT count(*) FROM diagnostic_report_revisions").fetchone() == (1,)
        return {"version": version, "environment": "demo", "database": "temporary", "sqlite_migration": migration,
                "http_services": 3, "source_receipts": receipts, "diagnosis_wait_ms": timings, "browser": browser}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", type=Path, required=True)
    parser.add_argument("--expected-version", default="0.5.2")
    parser.add_argument("--expected-migration", type=int, default=8)
    args = parser.parse_args()
    print(json.dumps(run(args.chrome, expected_version=args.expected_version,
                         expected_migration=args.expected_migration), ensure_ascii=False, indent=2))
