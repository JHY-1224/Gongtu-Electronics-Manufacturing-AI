"""Verify all three 0.5.1 fixes over independent HTTP services and Chrome."""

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

from .verify_demo_integration import ROOT, SINCE, UNTIL, authenticate, free_ports, receive, spawn, verify_browser

sys.path.insert(0, str(ROOT / "tests"))
from test_gongtu_051 import alternative_aoi, mapped_fixture, work_order_fixture


def run(chrome):
    mes_port, equipment_port, app_port = free_ports(3)
    mes_url, equipment_url, app_url = (f"http://127.0.0.1:{port}" for port in (mes_port, equipment_port, app_port))
    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory(prefix="gongtu-051-http-")))
        ledger = root / "ledger"
        dataset = mapped_fixture(alternative_aoi(work_order_fixture(100, missing_aoi=True)))
        dataset["records"]["bom"][0]["fields"]["items"] = None
        dataset_path = root / "source.json"
        dataset_path.write_text(json.dumps(dataset, ensure_ascii=False))
        expected = {row["source_record_id"]: row["fields"]["VendorImage"]["sha256"] for stage in ("aoi", "axi")
                    for row in dataset["records"]["inspections/" + stage] if "VendorImage" in row["fields"]}
        env = dict(os.environ, GONGTU_RUNTIME_DIR=str(ledger), GONGTU_MODEL_ROOT=str(root / "unused-models"),
                   GONGTU_REQUIRE_LOGIN="1", GONGTU_WORKER="1", GONGTU_MES_URL=mes_url,
                   GONGTU_EQUIPMENT_URL=equipment_url)
        for name in ("MES", "EQUIPMENT"):
            for key in ("TOKEN", "REPLAY_TOKEN"):
                env[f"GONGTU_{name}_{key}"] = secrets.token_urlsafe(24)
        password = secrets.token_urlsafe(20)
        setup = """
import sys
from gongtu.runtime import RUNTIME
from gongtu.store import Store
from gongtu.enterprise.schema import migrate
from gongtu.enterprise.security import Access
store = Store(RUNTIME / 'inspections.sqlite3')
migrate(store)
Access(store).create_user('demo-op', '隔离验收管理员', 'admin', sys.stdin.readline().strip())
"""
        subprocess.run([sys.executable, "-B", "-c", setup], cwd=ROOT, env=env, input=password + "\n", text=True,
                       check=True, capture_output=True)

        def client(url):
            return stack.enter_context(httpx.Client(base_url=url, trust_env=False, timeout=20))

        for name, port, url in (("mes", mes_port, mes_url), ("equipment", equipment_port, equipment_url)):
            log = root / f"{name}.log"
            process = spawn(stack, [sys.executable, "-B", "-m", "gongtu.mock", name, "--port", str(port),
                                    "--dataset", str(dataset_path)], env, log)
            health = receive(client(url), "/health", process, log)
            assert health["environment"] == "demo"
        app = client(app_url)
        logfile = root / "workbench.log"
        process = spawn(stack, [sys.executable, "-B", "-m", "gongtu", "--port", str(app_port)], env, logfile)
        schema = receive(app, "/openapi.json", process, logfile)
        assert schema["info"]["version"] == "0.5.1"
        prefix = "/api/platform"
        denied = app.get(prefix + "/source-image/aoi/AOI-001").status_code
        assert denied == 401
        authenticate(app, "demo-op", password)

        def post(route, **body):
            return app.post(prefix + route, json=body).raise_for_status().json()

        post("/connections/mes/mappings", expected_version=0,
             aliases={"inspections/aoi": {"image": "VendorImage"}, "inspections/axi": {"image": "VendorImage"}})
        imported = {name: post(f"/connections/{name}/sync")["inserted"] for name in ("mes", "equipment")}
        durations = []
        trace = prefix + "/production/traceability"
        snapshot, retrieved = None, []
        for number in range(1, 5):
            start = time.perf_counter()
            params = {"work_order": "WO-DEMO-01", "since": SINCE, "until": UNTIL, "page": number}
            if snapshot is not None:
                params["snapshot"] = snapshot
            result = app.get(trace, params=params).raise_for_status().json()
            durations.append(round((time.perf_counter() - start) * 1000, 2))
            snapshot = result["snapshot"]
            assert result["total"] == 100 and len(result["traces"]) == 25
            assert all(row["bom_status"] == "empty" for row in result["traces"])
            retrieved.extend(row["product"]["source_record_id"] for row in result["traces"])
        assert len(set(retrieved)) == 100

        for ident, digest in expected.items():
            stage = ident.split("-")[0].lower()
            base = prefix + f"/source-image/{stage}/{ident}"
            original = app.get(base).raise_for_status()
            preview = app.get(base, params={"preview": True}).raise_for_status()
            assert hashlib.sha256(original.content).hexdigest() == digest
            assert original.headers["content-type"] == preview.headers["content-type"] == "image/png"
            assert preview.content.startswith(b"\x89PNG")

        measured = {}
        for name, scope in (("whole", {"work_order": "WO-DEMO-01"}), ("targeted", {"sn": "SN-DEMO-001"})):
            started = time.perf_counter()
            plan = post("/diagnostic-scenarios", request_key="verify-051-" + name, scenario="joint",
                        question="0.5.1验收 " + name, since=SINCE, until=UNTIL, **scope)
            while time.perf_counter() - started < 60:
                payload = app.get(prefix + "/tasks/" + plan["id"]).raise_for_status().json()
                item = payload["items"][0]
                if item["state"] in {"succeeded", "failed"}:
                    break
                time.sleep(.1)
            assert item["state"] == "succeeded", item
            report = item["result"]
            if name == "whole":
                assert report["product_count"] == 100
                assert sum(len(row["coverage"]) for row in payload["query_batches"]) == 100
                assert any(row["sn"] == "SN-DEMO-100" and row["inspection_count"] == 4 for row in report["product_results"])
            else:
                assert report["cohort"] and report["visual"]["original_verified"]
                assert sum(len(row["coverage"]) for row in payload["query_batches"]) == 2
            measured[name] = {"elapsed_ms": round((time.perf_counter()-started)*1000, 2),
                              "attempts": item["attempts"], "pages": len(payload["query_batches"]),
                              "covered": sum(len(row["coverage"]) for row in payload["query_batches"]),
                              "product_count": report["product_count"]}

        def browser_workflow(call, evaluate, wait_for, click_label, page):
            downloads = root / "downloads"
            downloads.mkdir()
            call("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(downloads))
            page("process")
            click_label("DEMO 产品追溯")
            evaluate("document.querySelector('#enterprise-form [name=sn]').value=''; "
                     "document.querySelector('#enterprise-form [name=work_order]').value='WO-DEMO-01'; "
                     "document.querySelector('#enterprise-submit').click()")
            text = "document.querySelector('#platform-content')?.innerText"
            wait_for(text + ".includes('第 1 页 · 共 100 板')")
            wait_for(text + ".includes('暂无 BOM')")
            evaluate("document.querySelector('a[download][href$=\"/aoi/AOI-001\"]').click()")
            for _ in range(100):
                downloaded = [file for file in downloads.iterdir() if not file.name.endswith(".crdownload")]
                if downloaded:
                    break
                time.sleep(.1)
            assert len(downloaded) == 1 and hashlib.sha256(downloaded[0].read_bytes()).hexdigest() == expected["AOI-001"]
            for number in (2, 3, 4):
                click_label("下一页")
                wait_for(text + f".includes('第 {number} 页 · 共 100 板')")
            wait_for(text + ".includes('SN-DEMO-100')")
            page("tasks")
            click_label("查看 0.5.1验收 whole")
            wait_for(text + ".includes('工单共 100 板 · 1 板缺检测记录')")
            wait_for(text + ".includes('已完成 4 个查询批次 · 已覆盖 100 板')")
            evaluate("[...document.querySelectorAll('#platform-content summary')].find("
                     "item => item.textContent === '查看缺测板').click()")
            wait_for(text + ".includes('BOARD-100 · 缺 AOI')")
            page("process")
            click_label("DEMO 产品追溯")
            evaluate("document.querySelector('#enterprise-form [name=sn]').value='SN-DEMO-100'; "
                     "document.querySelector('#enterprise-submit').click()")
            wait_for(text + ".includes('第 1 页 · 共 1 板')")
            wait_for(text + ".includes('窗口内缺少已关联的 AOI 记录')")
            wait_for(text + ".includes('AXI · U12-2')")
            return ["BOM_empty_with_records", "mapped_AOI_download_sha256", "four_trace_pages", "work_order_100_report",
                    "locate_missing_AOI_board", "follow_up_on_precise_SN"]

        browser = verify_browser(stack, chrome, root, env, app_url, password, exercise=browser_workflow)
        with closing(sqlite3.connect((ledger / "inspections.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
            assert db.execute("SELECT max(version) FROM enterprise_migrations").fetchone() == (7,)
        return {"version": schema["info"]["version"], "database": "temporary", "migration": 7, "imports": imported,
                "trace_page_ms": durations, "trace_distinct_products": len(set(retrieved)),
                "assets_verified": sorted(expected), "anonymous_asset_status": denied, "diagnosis": measured, "browser": browser}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().chrome), ensure_ascii=False, indent=2))
