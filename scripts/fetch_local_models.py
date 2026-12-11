"""Download the pinned public MLX baselines and validate every downloaded file."""

import argparse
import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def valid(path, entry):
    if not path.is_file() or path.stat().st_size != entry["bytes"]:
        return False
    if entry["sha256"]:
        kind, expected, prefix = "sha256", entry["sha256"], b""
    else:
        kind, expected = "sha1", entry["git_blob"]
        prefix = f"blob {entry['bytes']}\0".encode()
    digest = hashlib.new(kind, prefix)
    with path.open("rb") as handle:
        while chunk := handle.read(8 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest() == expected


def download(target, info, spec):
    partial = target.with_suffix(target.suffix + ".part")
    url = f"https://huggingface.co/{spec['repo']}/resolve/{spec['revision']}/{quote(info['name'])}"
    for attempt in range(1, 4):
        try:
            offset = partial.stat().st_size if partial.exists() else 0
            if offset > info["bytes"]:
                raise ValueError(f"临时文件大于预设长度：{partial}")
            if offset < info["bytes"]:
                headers = {"Accept-Encoding": "identity", "User-Agent": "gongtu-model-bootstrap/1.0"}
                if offset:
                    headers["Range"] = f"bytes={offset}-"
                request = Request(url, headers=headers)
                with urlopen(request, timeout=45) as response:
                    if offset and (
                        response.status != 206
                        or not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-")
                    ):
                        raise ValueError("服务器没有确认续传范围")
                    with partial.open("ab" if offset else "wb") as handle:
                        while chunk := response.read(2 * 1024 * 1024):
                            offset += len(chunk)
                            if offset > info["bytes"]:
                                raise ValueError("文件响应超过预设长度")
                            handle.write(chunk)
            if not valid(partial, info):
                raise ValueError(f"文件长度或摘要不匹配：{partial}")
            partial.replace(target)
            return
        except (OSError, ValueError) as error:
            if attempt == 3:
                raise
            print(f"{target.name} 第 {attempt} 次获取失败：{error}", flush=True)
            time.sleep(attempt)


def prepare(mode, pin, weights, verify_only):
    folder = weights / mode
    if not verify_only:
        folder.mkdir(parents=True, exist_ok=True)
    for entry in pin["files"]:
        if Path(entry["name"]).name != entry["name"]:
            raise ValueError("模型清单文件名越界")
        target = folder / entry["name"]
        if not valid(target, entry):
            if verify_only or target.exists():
                raise ValueError(f"模型文件缺失或不符合固定摘要：{target}")
            download(target, entry, pin)
        print(f"{mode} {entry['name']} 已校验", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, default=Path(
        os.getenv("GONGTU_MODEL_ROOT", ROOT / ".runtime/models"),
    ))
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    pins = json.loads((ROOT / "platform/model-pins.json").read_text())
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [
            pool.submit(prepare, name, pin, args.weights.expanduser().resolve(), args.verify_only)
            for name, pin in pins.items()
        ]
        for task in tasks:
            task.result()


if __name__ == "__main__":
    main()
