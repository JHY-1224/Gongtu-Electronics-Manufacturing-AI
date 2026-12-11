"""Verify exact base revisions and local inference variants without loading weights."""

import argparse
import hashlib
import json
import re
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
DATA = Path("data/electronics-manufacturing")
OFFICIAL = DATA / "manifests/model_revisions.json"
TARGETS = {
    "text": ("Qwen/Qwen3.5-9B", "qwen3_5", "Qwen3_5ForConditionalGeneration", 4096),
    "vision": ("Qwen/Qwen3-VL-8B-Instruct", "qwen3_vl", "Qwen3VLForConditionalGeneration", 4096),
    "asr": ("Qwen/Qwen3-ASR-1.7B", "qwen3_asr", "Qwen3ASRForConditionalGeneration", None),
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def hash_file(path, entry):
    size = path.stat().st_size
    if size != entry["bytes"]:
        return {"state": "size_mismatch", "expected_bytes": entry["bytes"], "bytes": size}
    actual = digest(path)
    pin = entry.get("upstream_sha256") or entry.get("sha256")
    result = {"sha256": actual, "bytes": size, "state": "verified"}
    if pin:
        verified = actual == pin
        result["pin_kind"] = "sha256"
    else:
        git = entry.get("git_blob_id") or entry.get("git_blob")
        # The published manifest uses Git's object framing for non-LFS files.
        verified = bool(git and hashlib.sha1(f"blob {size}\0".encode() + path.read_bytes()).hexdigest() == git)
        result["pin_kind"] = "git_blob"
    if not verified:
        result["state"] = "digest_mismatch"
    return result


def check_files(folder, files):
    checks = {}
    for entry in files:
        name = entry.get("path") or entry["name"]
        if name != Path(name).name:
            raise ValueError("模型清单路径须为顶层文件名")
        target = folder / name
        checks[name] = hash_file(target, entry) if target.is_file() else {"state": "missing"}
    return checks


def official_pins(project=PROJECT):
    manifest = json.loads((project / OFFICIAL).read_text())
    pins = {}
    for role, (identifier, *_) in TARGETS.items():
        model = next(row for row in manifest["models"] if row["model_id"] == identifier)
        if model["role"] != "selected_base" or not re.fullmatch(r"[0-9a-f]{40}", model["revision"]):
            raise ValueError(f"无官方固定版本: {identifier}")
        pins[role] = model
    return pins


def verify_architecture(role, folder, checks):
    if checks.get("config.json", {}).get("state") != "verified":
        return {"verified": False, "reason": "verified config unavailable"}
    config = json.loads((folder / "config.json").read_text())
    _, kind, architecture, width = TARGETS[role]
    inner = config.get("text_config", config)
    if role == "asr":
        inner = config.get("thinker_config", {}).get("text_config", {})
    hidden = inner.get("hidden_size")
    match = (config.get("model_type") == kind and architecture in config.get("architectures", []) and
             (width is None or hidden == width))
    index_name = "model.safetensors.index.json"
    weights = {name for name in checks if name.endswith(".safetensors")}
    if checks.get(index_name, {}).get("state") == "verified":
        entries = json.loads((folder / index_name).read_text())["weight_map"]
        index_match = set(entries.values()) == weights
    else:
        index_match = None
    return {"verified": match, "model_type": config.get("model_type"), "architectures": config.get("architectures"),
            "hidden_size": hidden, "weight_index_matches_pinned_shards": index_match,
            "quantization_config_present": bool(config.get("quantization_config"))}


def official_metadata(role, folder, pin):
    checks = check_files(folder, pin["files"])
    architecture = verify_architecture(role, folder, checks)
    weights = [entry for name, entry in checks.items() if name.endswith(".safetensors")]
    unexpected = sorted(path.name for path in folder.iterdir()
                        if path.is_file() and ((path.name.endswith(".safetensors") and path.name not in checks)
                                               or path.name.startswith("adapter_"))) if folder.is_dir() else []
    return {"model_id": pin["model_id"], "revision": pin["revision"], "license": pin["license"],
            "source": pin["source"], "weight_shards": len(weights),
            "actual_weight_shards_verified": sum(row["state"] == "verified" for row in weights),
            "all_pinned_files_verified": all(row["state"] == "verified" for row in checks.values()),
            "unexpected_weight_or_adapter_files": unexpected, "architecture": architecture, "files": checks}


def audit(project, metadata, runtime, asr_home):
    official = {role: official_metadata(role, metadata / pin["model_id"].split("/")[-1], pin)
                for role, pin in official_pins(project).items()}
    variants = [(role, runtime / role, pin) for role, pin in
                json.loads((project / "platform/model-pins.json").read_text()).items()]
    if asr_home and (asr_home / "models.json").is_file():
        pin = json.loads((asr_home / "models.json").read_text())["qwen-asr"]
        variants.append(("asr", Path(pin["path"]), pin))
    local = {}
    for role, folder, pin in variants:
        files = check_files(folder, pin["files"])
        local[role] = {"model_id": pin["repo"], "revision": pin["revision"], "files": files,
                       "passed": all(row["state"] == "verified" for row in files.values())}
    return {"official": official, "mac_inference_variants": local}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=PROJECT)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--runtime-models", type=Path)
    parser.add_argument("--asr-home", type=Path)
    parser.add_argument("--official-only", action="store_true", help="verify official snapshots only")
    args = parser.parse_args()
    if args.official_only:
        official = {role: official_metadata(role, args.metadata / pin["model_id"].split("/")[-1], pin)
                    for role, pin in official_pins(args.project).items()}
        print(json.dumps(official, ensure_ascii=False, indent=2))
        complete = all(result["all_pinned_files_verified"] and result["architecture"]["verified"] and
                       result["architecture"]["weight_index_matches_pinned_shards"] and
                       not result["unexpected_weight_or_adapter_files"] for result in official.values())
        raise SystemExit(0 if complete else 1)
    model_root = args.runtime_models or args.project / ".runtime/models"
    print(json.dumps(audit(args.project, args.metadata, model_root, args.asr_home), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
