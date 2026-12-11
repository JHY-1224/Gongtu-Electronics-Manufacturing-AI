"""Verify the supervisor's knowledge-center path with Chrome and isolated loopback services."""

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

import httpx

from .verify_demo_integration import ROOT, authenticate, free_ports, receive, spawn, verify_browser

BASE = "/api/platform"
CENTER = BASE + "/knowledge-center"


def run(chrome, evidence_dir, *, expected_version="0.6.0", expected_migration=9):
    evidence_dir.mkdir(parents=True, exist_ok=False)
    ports = free_ports(3)
    mes_url, gateway_url, url = (f"http://127.0.0.1:{port}" for port in ports)
    with ExitStack() as stack:
        directory = Path(stack.enter_context(TemporaryDirectory(prefix="gongtu-060-browser-")))
        env = dict(os.environ, GONGTU_RUNTIME_DIR=str(directory / "ledger"),
                   GONGTU_MODEL_ROOT=str(directory / "unused-models"), GONGTU_REQUIRE_LOGIN="1", GONGTU_WORKER="1",
                   GONGTU_MES_URL=mes_url, GONGTU_EQUIPMENT_URL=gateway_url)
        for kind in ("MES", "EQUIPMENT"):
            for credential in ("TOKEN", "REPLAY_TOKEN"):
                env[f"GONGTU_{kind}_{credential}"] = secrets.token_urlsafe(24)
        password = secrets.token_urlsafe(20)
        setup = """
import sys
from gongtu.enterprise.schema import migrate
from gongtu.enterprise.security import Access
from gongtu.runtime import RUNTIME
from gongtu.store import Store
store = Store(RUNTIME / 'inspections.sqlite3')
migrate(store)
for name, role in [('demo-op','operator'), ('demo-qa','reviewer'), ('demo-view','viewer')]:
    Access(store).create_user(name, name, role, sys.stdin.readline().strip())
"""
        subprocess.run([sys.executable, "-B", "-c", setup], cwd=ROOT, env=env, input=(password + "\n") * 3,
                       text=True, check=True, capture_output=True)

        def client(base=url):
            return stack.enter_context(httpx.Client(base_url=base, timeout=25, trust_env=False))

        for index, (kind, base) in enumerate((("mes", mes_url), ("equipment", gateway_url))):
            log = directory / (kind + ".log")
            process = spawn(stack, [sys.executable, "-B", "-m", "gongtu.mock", kind, "--port", str(ports[index])], env, log)
            assert receive(client(base), "/health", process, log)["environment"] == "demo"
        starter = """
import sys
import uvicorn
sys.path.insert(0, 'tests')
from gongtu.app import create_app
from gongtu.runtime import LocalRuntime
from test_gongtu_060 import KnowledgeRuntime
class BrowserRuntime(LocalRuntime):
    def __init__(self):
        super().__init__()
        self.test_runtime = KnowledgeRuntime()
    def ask(self, *args, **kwargs):
        return self.test_runtime.ask(*args, **kwargs)
uvicorn.run(create_app(BrowserRuntime()), host='127.0.0.1', port=int(sys.argv[1]))
"""
        log = directory / "workbench.log"
        process = spawn(stack, [sys.executable, "-B", "-c", starter, str(ports[2])], env, log)
        op = client()
        version = receive(op, "/openapi.json", process, log)["info"]["version"]
        assert version == expected_version, (version, expected_version)
        viewer = client()
        authenticate(op, "demo-op", password)
        authenticate(viewer, "demo-view", password)
        synced = {kind: op.post(f"{BASE}/connections/{kind}/sync", json={}).raise_for_status().json()["inserted"]
                  for kind in ("mes", "equipment")}
        checks = []
        doc_title = "演练 SPI 锡膏首件手册"
        case_title = "演练 AOI 同板外观案例"
        body = "SPI 锡膏首件 SOP 060。确认板号、工单、位号和锡膏体积原始读数。".encode()

        def get_doc(actor, title):
            data = actor.get(BASE + "/knowledge").raise_for_status().json()
            return next(row for row in data["documents"] if row["title"] == title)

        def exercise(call, evaluate, wait_for, click, page):
            def visible(value):
                wait_for("document.querySelector('#platform-content').innerText.includes(" + json.dumps(value) + ")")

            def fill(values):
                evaluate("for (const [key, value] of Object.entries(" + json.dumps(values) +
                         ")) document.querySelector('#enterprise-form').elements[key].value = value")

            def file_input(field, name, data):
                encoded = base64.b64encode(data).decode()
                evaluate("(() => { const list = new DataTransfer(); list.items.add(new File([Uint8Array.from(atob(" +
                         json.dumps(encoded) + "), c => c.charCodeAt(0))], " + json.dumps(name) +
                         ")); document.querySelector('#enterprise-form').elements[" + json.dumps(field) + "].files = list.files; })()")

            def login_as(username, role):
                evaluate("document.querySelector('#staff-session').click()")
                click("退出")
                wait_for("document.querySelector('#staff-session').textContent === '登录'")
                evaluate("document.querySelector('#staff-session').click()")
                fill({"username": username, "password": password})
                evaluate("document.querySelector('#enterprise-submit').click()")
                wait_for("document.querySelector('#staff-session').textContent.includes(" + json.dumps(role) + ")")
                page("knowledge")
                visible("主管工作队列")

            def decision(button):
                selector = "[...document.querySelectorAll('#platform-content button')].find(b => b.textContent === " + json.dumps(button) + ")"
                wait_for("Boolean(" + selector + ")")
                evaluate(selector + ".click()")
                fill({"reason": "逐项核对可见原件与审核依据"})
                evaluate("document.querySelector('#enterprise-submit').click()")

            page("knowledge")
            visible("主管工作队列")
            click("上传专业文档")
            fill({"space": "pcba", "title": doc_title, "source_ref": "DEMO-SOP-060", "source_version": "R1",
                  "published_date": "2026-12-10", "acquired_date": "2026-12-11", "license": "合成演练",
                  "process_ref": "SPI", "source_system": "TEST-OPS"})
            file_input("file", "sop-060.txt", body)
            click("归档并排队解析")
            visible(doc_title)
            doc = get_doc(op, doc_title)
            doc_route = f"{BASE}/knowledge/{doc['id']}/versions/1"
            for _ in range(50):
                data = op.get(doc_route).raise_for_status().json()
                if data["chunks"]:
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("文档解析未完成")
            click("刷新解析状态")
            visible("提取方式 plain_text")
            assert not viewer.get(BASE + "/knowledge/search", params={"q": "SPI 锡膏首件"}).raise_for_status().json()["results"]
            checks.extend(["supervisor_workload", "document_intake_background_parse", "unpublished_search_isolation"])

            click("从 MES 收图")
            fill({"capture_day": "2026-12-10", "line_id": "SMT-L01"})
            click("读取已同步原件")
            visible("已收 4/4")
            batches = op.get(CENTER + "/visual-batches").raise_for_status().json()["batches"]
            batch_id = batches[0]["id"]
            for _ in range(50):
                items = op.get(CENTER + "/visual-batches/" + batch_id).raise_for_status().json()["items"]
                if all(row["state"] == "succeeded" for row in items):
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("测试模型未生成识读")
            click("打开 AOI-001")
            visible("模型观察 · 待人工核对")
            picture = next(row for row in items if row["metadata"]["image_id"] == "AOI-001")
            image_route = CENTER + "/images/" + picture["id"]
            evidence = op.get(image_route + "/original").raise_for_status().content
            assert hashlib.sha256(evidence).hexdigest() == picture["metadata"]["original_sha256"]
            assert viewer.get(image_route + "/original").status_code == 404
            assert not evaluate("[...document.querySelectorAll('#platform-content button')].some(b=>b.textContent==='生成视觉案例草稿')")
            checks.extend(["mes_one_click_intake", "raw_image_sha256", "model_observations_not_publishable"])

            login_as("demo-qa", "审阅")
            click("待复判图片")
            click("打开 AOI-001")
            click("登记人工复判")
            fill({"decision": "confirmed", "confirmed_facts": "演练原图中可见局部浅色连线", "note": "人工核验原图并保留不确定信息"})
            click("提交复判")
            visible("复判 v1 · 已确认")
            click("专业空间")
            click("待审核或发布文档")
            click("打开文档")
            visible(doc_title)
            decision("通过审核")
            visible("已审核")
            decision("发布")
            visible("已发布")
            checks.append("independent_document_and_image_review")

            login_as("demo-op", "操作")
            click("图片档案")
            click("打开 AOI-001")
            click("生成视觉案例草稿")
            fill({"title": case_title})
            click("生成草稿")
            visible(case_title)
            case = get_doc(op, case_title)
            login_as("demo-qa", "审阅")
            click("待审核或发布文档")
            click("打开文档")
            visible(case_title)
            decision("通过审核")
            decision("发布")
            visible("已发布")
            checks.append("reviewed_image_promotion_and_release")

            login_as("demo-view", "查阅")
            click("检索已发布知识")
            fill({"q": "SPI 锡膏", "mode": "full_text", "process_ref": "SPI", "source_system": "TEST-OPS"})
            evaluate("document.querySelector('#enterprise-submit').click()")
            visible("DEMO-SOP-060")
            click("查看来源")
            visible(doc_title)
            click("按图检索")
            file_input("image", "aoi-001.png", evidence)
            fill({"line_id": "SMT-L01"})
            click("查找相似外观")
            visible("AOI-001")
            click("查看已发布案例")
            visible(case_title)
            click("设备运行和报警")
            fill({"kind": "alarm", "equipment_model": "DEMO-reflow_oven",
                  "since": "2026-12-10T01:10:00Z", "until": "2026-12-10T01:45:00Z"})
            click("查询结构化记录")
            visible("DEMO-FAN-HIGH")
            checks.extend(["full_text_and_original_citation", "published_appearance_search", "structured_alarm_model_window"])
            viewer_search = viewer.get(BASE + "/knowledge/search", params={
                "q": "SPI 锡膏", "mode": "full_text", "source_system": "TEST-OPS"
            }).raise_for_status().json()
            assert viewer_search["results"][0]["id"] == doc["id"]
            assert viewer.get(doc_route + "/original").raise_for_status().content == body
            case_route = f"{BASE}/knowledge/{case['id']}/versions/1"
            doc_archive = op.get(doc_route).raise_for_status().json()
            case_archive = op.get(case_route).raise_for_status().json()
            image_archive = op.get(image_route).raise_for_status().json()
            for name, payload in (("published-document", doc_archive), ("published-visual-case", case_archive),
                                  ("image-review-history", image_archive), ("search-citations", viewer_search)):
                (evidence_dir / (name + ".json")).write_text(json.dumps(payload, ensure_ascii=False, indent=2))
            (evidence_dir / "mes-aoi-001.png").write_bytes(evidence)
            (evidence_dir / "sop-060.txt").write_bytes(body)
            return checks

        browser = verify_browser(stack, chrome, directory, env, url, password, exercise)
        with closing(sqlite3.connect((directory / "ledger/inspections.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            migration, = db.execute("SELECT max(version) FROM enterprise_migrations").fetchone()
            assert migration == expected_migration, (migration, expected_migration)
        return {"version": version, "model": "controlled test responder", "database": "temporary", "http_services": 3,
                "sources_synced": synced, "browser": browser, "migration": migration}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--expected-version", default="0.6.0")
    parser.add_argument("--expected-migration", type=int, default=9)
    args = parser.parse_args()
    print(json.dumps(run(args.chrome, args.evidence, expected_version=args.expected_version,
                         expected_migration=args.expected_migration), ensure_ascii=False, indent=2))
