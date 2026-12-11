"""Upload the original 0.7.0 guidance through the existing knowledge review queue."""

import argparse
import json
from getpass import getpass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "platform/decision-knowledge-drafts.json"


def submit(client):
    bundle = json.loads(BUNDLE.read_text())
    uploaded = []
    for draft in bundle["drafts"]:
        metadata = {
            "space": draft["space"], "title": draft["title"], "source_ref": f"工途智答自编导读 · {draft['key']}",
            "source_system": "gongtu-guidance", "source_version": bundle["revision"], "acquired_date": bundle["fixed_date"],
            "kind": "document", "license": bundle["rights"],
        }
        if draft["process_ref"]:
            metadata["process_ref"] = draft["process_ref"]
        references = "\n".join(f"- [参考资料 {i}]({url})" for i, url in enumerate(draft["references"], 1))
        content = (f"# {draft['title']}\n\n{draft['paragraph']}\n\n"
                   f"## 资料出处\n\n{references}\n\n{bundle['rights']}\n")
        result = client.post("/api/platform/knowledge", data={"metadata": json.dumps(metadata)}, files={
            "file": (f"gongtu-070-{draft['key']}.md", content.encode(), "text/markdown"),
        }).raise_for_status().json()
        version = result["versions"][-1]
        uploaded.append({"key": draft["key"], "id": result["id"], "version": version["version"],
                         "state": version["state"], "sha256": version["sha256"],
                         "processing": version["processing"]["status"]})
    return uploaded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="loopback address of a separately configured workspace")
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    origin = urlsplit(args.url)
    if (origin.scheme not in {"http", "https"} or origin.hostname not in {"127.0.0.1", "::1", "localhost"} or
            origin.path not in {"", "/"} or origin.username or origin.password or origin.query or origin.fragment):
        parser.error("请输入回环工作台地址")
    with httpx.Client(base_url=args.url, trust_env=False, timeout=30) as client:
        response = client.post("/api/platform/session", json={"username": args.username, "password": getpass()})
        response.raise_for_status()
        print(json.dumps(submit(client), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
