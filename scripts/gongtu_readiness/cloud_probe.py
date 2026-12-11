"""Read-only Linux environment probe. Read package metadata without importing GPU frameworks."""

import argparse
import ast
import importlib.metadata as metadata
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
from pathlib import Path

PACKAGES = ("torch", "torchvision", "transformers", "unsloth", "unsloth_zoo", "trl", "peft",
            "vllm", "bitsandbytes", "accelerate", "datasets", "qwen-asr", "safetensors")
ENV_NAMES = ("CUDA_VISIBLE_DEVICES", "CUDA_HOME", "LD_LIBRARY_PATH", "VIRTUAL_ENV", "CONDA_PREFIX",
             "HF_HOME", "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "VLLM_WORKER_MULTIPROC_METHOD")


def command(program, *args):
    if not shutil.which(program):
        return {"state": "missing"}
    try:
        result = subprocess.run([program, *args], capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        return {"state": "timeout"}
    return {"state": "ok" if not result.returncode else "error", "exit_code": result.returncode,
            "output": result.stdout.strip() if not result.returncode else ""}


def versions():
    result = {}
    for name in PACKAGES:
        try:
            item = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            result[name] = None
            continue
        value = {"version": item.version}
        if name == "torch":
            file = item.locate_file("torch/version.py")
            if file.is_file():
                for node in ast.parse(file.read_text()).body:
                    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "cuda":
                        if isinstance(node.value, ast.Constant):
                            value["built_with_cuda"] = node.value.value
        result[name] = value
    return result


def storage(paths):
    result = []
    for path in paths:
        entry = {"path": str(path), "exists": path.is_dir()}
        if path.is_dir():
            bits = path.stat().st_mode
            usage = shutil.disk_usage(path)
            entry.update(readable=os.access(path, os.R_OK | os.X_OK), writable=os.access(path, os.W_OK | os.X_OK),
                         permissions=oct(stat.S_IMODE(bits)), free_bytes=usage.free, total_bytes=usage.total,
                         top_level_items=sum(1 for _ in path.iterdir()))
        result.append(entry)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, action="append", default=[])
    parser.add_argument("--data-dir", type=Path, action="append", default=[])
    parser.add_argument("--output-root", type=Path, action="append", default=[])
    args = parser.parse_args()
    devices = command("nvidia-smi", "--query-gpu=index,name,driver_version,memory.total,memory.used,memory.free",
                      "--format=csv")
    running = command("nvidia-smi", "--query-compute-apps=gpu_uuid,pid,process_name,used_memory", "--format=csv")
    if running.get("output"):
        # The query can expose an existing process path; keep only the basename.
        lines = running["output"].splitlines()
        for i, row in enumerate(lines[1:], 1):
            fields = row.split(", ")
            if len(fields) == 4:
                fields[2] = Path(fields[2]).name
                lines[i] = ", ".join(fields)
        running["output"] = "\n".join(lines)
    print(json.dumps({"os": platform.system(), "machine": platform.machine(), "python": sys.version.split()[0],
                      "environment_kind": "venv" if sys.base_prefix != sys.prefix else "active interpreter",
                      "gpu": devices, "compute_processes": running, "nvcc": command("nvcc", "--version"),
                      "packages": versions(), "env_variable_presence": {name: name in os.environ for name in ENV_NAMES},
                      "model_dirs": storage(args.model_dir), "data_dirs": storage(args.data_dir),
                      "output_dirs": storage(args.output_root),
                      "method": "read only, no framework import, CUDA device context or service startup"},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
