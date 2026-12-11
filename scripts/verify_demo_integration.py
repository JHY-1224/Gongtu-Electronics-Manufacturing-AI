"""Run and verify three independent loopback services using only temporary data."""

import argparse
import hashlib
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from gongtu.enterprise.schema import MIGRATIONS

ROOT = Path(__file__).resolve().parents[1]
SINCE = "2026-12-10T01:10:00Z"
UNTIL = "2026-12-10T01:45:00Z"


def free_ports(count):
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(count)]
        for listener in sockets:
            listener.bind(("127.0.0.1", 0))
        return [listener.getsockname()[1] for listener in sockets]


def close(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def spawn(stack, argv, env, log):
    output = stack.enter_context(log.open("wb"))
    process = subprocess.Popen(argv, stdout=output, stderr=subprocess.STDOUT, env=env, cwd=ROOT)
    stack.callback(close, process)
    return process


def receive(client, path, process, log):
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError(log.read_text(errors="replace")[-3000:])
        try:
            response = client.get(path)
            if response.status_code == 200:
                return response.json()
        except httpx.TransportError:
            pass
        time.sleep(0.12)
    raise RuntimeError(f"服务未按时启动：{path}")


def authenticate(client, name, password):
    client.post("/api/platform/session", json={"username": name, "password": password}).raise_for_status()



def verify_browser(stack, chrome, directory, env, url, password, exercise=None):
    from websockets.sync.client import connect

    profile = directory / "chrome"
    process = spawn(stack, [str(chrome), "--headless=new", "--no-first-run", "--no-default-browser-check",
                            "--disable-background-networking", "--disable-component-update",
                            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
                            "--no-proxy-server", "--disable-extensions", "--remote-debugging-port=0",
                            "--user-data-dir=" + str(profile), "about:blank"], env, directory / "chrome.log")
    address = profile / "DevToolsActivePort"
    for _ in range(80):
        if address.is_file():
            break
        if process.poll() is not None:
            raise RuntimeError("临时 Chrome 未启动")
        time.sleep(0.1)
    else:
        raise RuntimeError("临时 Chrome 未就绪")
    port = int(address.read_text().splitlines()[0])
    with httpx.Client(trust_env=False) as client:
        tabs = client.get(f"http://127.0.0.1:{port}/json/list").raise_for_status().json()
    tab = next(tab for tab in tabs if tab["type"] == "page")
    with connect(tab["webSocketDebuggerUrl"], open_timeout=5) as channel:
        sequence = 0

        def call(method, **params):
            nonlocal sequence
            sequence += 1
            channel.send(json.dumps({"id": sequence, "method": method, "params": params}))
            while True:
                message = json.loads(channel.recv(timeout=5))
                if message.get("id") == sequence:
                    if "error" in message:
                        raise RuntimeError(message["error"])
                    return message["result"]

        def evaluate(expression):
            value = call("Runtime.evaluate", expression=expression, returnByValue=True)
            if "exceptionDetails" in value:
                raise RuntimeError(value["exceptionDetails"].get("text"))
            return value["result"].get("value")

        def wait_for(expression):
            for _ in range(70):
                if evaluate(expression):
                    return
                time.sleep(0.14)
            raise RuntimeError("浏览器验收条件未达成：" + expression + " · " + str(
                evaluate("[location.href, document.title, document.body?.innerText.slice(0,180)]")))

        def click_label(label):
            selector = "[...document.querySelectorAll('button')].find(b => !b.disabled && b.offsetParent && b.textContent.includes(" + json.dumps(label) + "))"
            wait_for("Boolean(" + selector + ")")
            evaluate(selector + ".click()")

        def page(name):
            evaluate("document.querySelector('[data-page=" + name + "]').click()")

        navigation = call("Page.navigate", url=url + "/#integrations")
        if navigation.get("errorText"):
            raise RuntimeError("浏览器无法连接回环入口：" + navigation["errorText"])
        click_label("登录工作台")
        wait_for("Boolean(document.querySelector('[name=username]'))")
        evaluate("document.querySelector('[name=username]').value='demo-op';"
                 "document.querySelector('[name=password]').value=" + json.dumps(password) + ";"
                 "document.querySelector('#enterprise-submit').click()")
        wait_for("document.querySelector('#platform-content')?.innerText.includes('企业数据连接中心')")
        if exercise:
            return exercise(call, evaluate, wait_for, click_label, page)
        page("process")
        click_label("DEMO 产品追溯")
        evaluate("document.querySelector('#enterprise-submit').click()")
        wait_for("document.querySelector('#platform-content')?.innerText.includes('SN-DEMO-001')")
        page("equipment")
        click_label("DEMO 网关历史")
        evaluate("document.querySelector('#enterprise-submit').click()")
        wait_for("Boolean(document.querySelector('#platform-content canvas'))")
        page("tasks")
        click_label("查看 演示验证 joint")
        wait_for("document.querySelector('#platform-content')?.innerText.includes('同批产品缺陷')")
    return ["connections", "production_traceability", "gateway_history_plot", "joint_diagnostic"]


def run(args):
    ports = free_ports(3)
    bases = [f"http://127.0.0.1:{port}" for port in ports]
    with ExitStack() as stack:
        directory = Path(stack.enter_context(TemporaryDirectory(prefix="gongtu-phase3-stack-")))
        run_dir = directory / "workspace"
        env = dict(os.environ, GONGTU_RUNTIME_DIR=str(run_dir), GONGTU_REQUIRE_LOGIN="1", GONGTU_WORKER="1",
                   HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1")
        for kind, base in zip(("MES", "EQUIPMENT"), bases):
            env[f"GONGTU_{kind}_URL"] = base
            for key in ("TOKEN", "REPLAY_TOKEN", "WEBHOOK_SECRET"):
                env[f"GONGTU_{kind}_{key}"] = secrets.token_urlsafe(24)
        if args.weights:
            env["GONGTU_MODEL_ROOT"] = str(args.weights.resolve())
        password = secrets.token_urlsafe(20)
        # Use the same store migration and account service as CLI provisioning.
        accounts = """
import sys
from pathlib import Path
from gongtu.enterprise.schema import migrate
from gongtu.enterprise.security import Access
from gongtu.runtime import RUNTIME
from gongtu.store import Store
store = Store(RUNTIME / 'inspections.sqlite3')
migrate(store)
for username, role in [('demo-op', 'operator'), ('demo-qa', 'reviewer')]:
    Access(store).create_user(username, username, role, sys.stdin.readline().strip())
"""
        subprocess.run([sys.executable, "-B", "-c", accounts], cwd=ROOT, env=env,
                       input=(password + "\n") * 2, text=True, check=True, capture_output=True)
        openapi = {}
        for kind, base, port in zip(("mes", "equipment"), bases, ports):
            log = directory / (kind + ".log")
            proc = spawn(stack, [sys.executable, "-B", "-m", "gongtu.mock", kind, "--port", str(port)], env, log)
            with httpx.Client(base_url=base, timeout=2, trust_env=False) as client:
                health = receive(client, "/health", proc, log)
                assert health["environment"] == "demo" and health["is_production"] is False
                openapi[kind] = len(client.get("/openapi.json").raise_for_status().json()["paths"])
        log = directory / "workbench.log"
        app = spawn(stack, [sys.executable, "-B", "-m", "gongtu", "--port", str(ports[2])], env, log)
        op = stack.enter_context(httpx.Client(base_url=bases[2], timeout=12, trust_env=False))
        qa = stack.enter_context(httpx.Client(base_url=bases[2], timeout=12, trust_env=False))
        openapi["workbench"] = len(receive(op, "/openapi.json", app, log)["paths"])
        assert op.get("/api/inspections").status_code == 401
        authenticate(op, "demo-op", password)
        authenticate(qa, "demo-qa", password)
        assert op.get("/").raise_for_status().status_code == 200
        assert op.get("/assets/enterprise.js").raise_for_status().headers["content-type"].startswith("text/javascript")

        base_path = "/api/platform"
        def post(client, route, **body):
            return client.post(base_path + route, json=body).raise_for_status().json()

        meta = json.dumps({"space": "pcba", "title": "DEMO 风机焊桥 SOP", "source_ref": "DEMO smoke inputs"})
        upload = op.post(base_path + "/knowledge", data={"metadata": meta}, files={
            "file": ("demo-sop.txt", "回流风机报警与焊桥。复核 SPI、AOI、板温和异常设备历史。".encode())
        }).raise_for_status().json()
        for action in ("approve", "publish"):
            post(qa, f"/knowledge/{upload['id']}/versions/1/decision", action=action, expected_active=None, reason="演示来源审核")

        mes = post(op, "/connections/mes/sync")
        checkpoint = post(op, "/connections/equipment/sync", as_of="2026-12-10T01:34:00Z")
        gateway = post(op, "/connections/equipment/sync")
        assert checkpoint["duplicate"] == 1 and gateway["late"] == 1
        assert not post(op, "/connections/equipment/sync")["inserted"]
        trace = op.get(base_path + "/production/traceability", params={"sn": "SN-DEMO-001", "since": SINCE, "until": UNTIL}
                       ).raise_for_status().json()["traces"][0]
        assert {row["fields"]["stage"] for row in trace["inspections"]} == {"SPI", "AOI", "AXI", "ICT", "FCT"}
        expected = next(row["fields"]["image"]["sha256"] for row in trace["inspections"] if row["fields"]["stage"] == "AOI")
        image = op.get(base_path + "/source-image/aoi/AOI-001").raise_for_status()
        assert hashlib.sha256(image.content).hexdigest() == expected

        summaries = {}
        for scenario in ("quality", "equipment", "joint"):
            evidence = {"equipment_id": "REFLOW-01"} if scenario == "equipment" else {"sn": "SN-DEMO-001"}
            job = post(op, "/diagnostic-scenarios", request_key="smoke-" + scenario, scenario=scenario,
                       question=f"演示验证 {scenario}：焊桥、回流风机、SOP 证据", since=SINCE, until=UNTIL,
                       use_model=args.real_model and scenario == "quality", **evidence)
            ident = job["id"]
            until = time.monotonic() + 155
            while time.monotonic() < until:
                item = op.get(base_path + "/tasks/" + ident).raise_for_status().json()["items"][0]
                if item["state"] == "failed":
                    raise RuntimeError(f"{scenario} 任务失败：{item['error']}")
                if item["state"] == "succeeded":
                    break
                time.sleep(0.4)
            else:
                raise RuntimeError(f"{scenario} 未在测试窗口内完成")
            result = item["result"]
            assert result["environment"] == "demo" and result["draft"]["state"] == "draft"
            assert any(source.get("id") == upload["id"] for source in result["sources"])
            if scenario == "quality":
                assert result["visual"]["original_verified"] and result["process_profile"]["peak_c"] == "230"
                assert not args.real_model or result["model_run"]
            if scenario == "equipment":
                assert result["risk"] == "warning"
            if scenario == "joint":
                assert result["cohort"] and result["contrary_evidence"]
            reviewed = post(qa, f"/diagnostics/{ident}/reviews", expected_revision=0, decision="needs_evidence", note="联调审阅")
            assert reviewed["items"][0]["result"]["human_review_status"] == "needs_evidence"
            summaries[scenario] = {"evidence": len(result["sources"]), "risk": result["risk"],
                                   "model": result["model_run"], "review": "needs_evidence",
                                   "process_profile": result["process_profile"], "cohort": result["cohort"]}
        browser = verify_browser(stack, args.chrome, directory, env, bases[2], password) if args.chrome else []
        with closing(sqlite3.connect((run_dir / "inspections.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
            assert db.execute("SELECT max(version) FROM enterprise_migrations").fetchone() == (max(MIGRATIONS),)
            assert db.execute("SELECT count(*) FROM inspections").fetchone() == (0,)
        return {"environment": "demo", "database": "temporary", "openapi_paths": openapi, "mes_import": mes["inserted"],
                "gateway_import": checkpoint["inserted"] + gateway["inserted"], "gateway_duplicates": checkpoint["duplicate"],
                "gateway_late": gateway["late"], "aoi_sha256_verified": True, "sqlite_quick_check": "ok",
                "scenarios": summaries, "browser": browser}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real-model", action="store_true")
    parser.add_argument("--weights", type=Path)
    parser.add_argument("--chrome", type=Path, help="optional Chrome binary for isolated browser verification")
    args = parser.parse_args()
    print(json.dumps(run(args), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
