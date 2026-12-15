"""Read-only verification for the public v13 index and optional controlled data files."""
import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "docs/text-qa-v13"
VERSION = "pcba-text-qa-20261215-v13"
TRAIN = "inputs/text/train.messages.jsonl"
VALIDATION = "inputs/text/validation.messages.jsonl"
FILES = (TRAIN, VALIDATION, "probe.jsonl", "text-config.json", "pending.json")
FIELDS = ["id", "split", "topic", "action", "question_changed", "answer_changed"]
ACTIONS = {"改写": 46, "简化": 42, "补条件": 41, "替换": 25, "纠偏": 3, "保留": 67}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verify_public(directory=DATA):
    m = json.loads((directory / "manifest.json").read_bytes())
    require(m["version"] == VERSION and m["training_allowed"] is False, "版本或候选状态变化")
    require(set(m["files"]) == set(FILES) and all(re.fullmatch("[a-f0-9]{64}", h)
            for h in m["files"].values()), "受控文件清单变化")
    index = (directory / "review-index.tsv").read_bytes()
    require(sha(index) == m["index_sha256"], "逐条修订索引摘要不符")
    require(sha((directory / "text-config.json").read_bytes()) == m["files"]["text-config.json"], "参数摘要不符")
    reader = csv.DictReader(index.decode().splitlines(), delimiter="\t")
    require(reader.fieldnames == FIELDS, "索引字段不符")
    rows = list(reader)
    ids = {f"QA13-{prefix}{i:03}" for prefix, n in zip("TAB", [96, 18, 110]) for i in range(1, n + 1)}
    val = {f"QA11-V{i:03}" for i in range(1, 25)}
    require(len(rows) == 248 and {r["id"] for r in rows} == ids | val, "索引编号缺失或重复")
    for r in rows:
        held = r["id"] in val
        changed = [r["question_changed"], r["answer_changed"]]
        require(None not in r and set(changed) <= {"0", "1"} and ("1" in changed) == (r["action"] != "保留"),
                "改动标记与处理方式不一致")
        require(r["split"] == ("validation" if held else "train") and (not held or r["action"] == "保留"),
                "损失验证划分或内容变化")
    train = [r for r in rows if r["split"] == "train"]
    require(Counter(r["action"] for r in train) == ACTIONS == m["review"]["actions"], "修订数量不符")
    require(Counter(r["topic"] for r in train) == m["review"]["topics"] and len(m["review"]["topics"]) == 24,
            "主题数量不符")
    for field, total in [("question_changed", 100), ("answer_changed", 155)]:
        require(sum(int(r[field]) for r in train) == total, "修订字段统计不符")
    require((m["training_rows"], m["validation_only"], m["development_only"], m["minimum_correct"])
            == (224, 24, [120, 24], 142), "样本规模或目标变化")
    return m, rows


def verify_bundle(bundle, m, rows):
    root = bundle.resolve(strict=True)
    require({p.relative_to(root).as_posix() for p in (root/"inputs").rglob("*") if not p.is_dir() or p.is_symlink()}
            == {TRAIN, VALIDATION}, "模型输入目录出现额外文件或缺件")
    blobs = {}
    for name in FILES:
        path = root / name
        require(path.resolve(strict=True) == path and path.is_file(), f"文件类型异常 {name}")
        blobs[name] = path.read_bytes()
        require(sha(blobs[name]) == m["files"][name], f"内容摘要变化 {name}")
    for split, name in [("train", TRAIN), ("validation", VALIDATION)]:
        actual = [json.loads(line)["id"] for line in blobs[name].splitlines()]
        require(actual == [r["id"] for r in rows if r["split"] == split], f"行次序或编号不符 {split}")
    probes = list(map(json.loads, blobs["probe.jsonl"].splitlines()))
    require(len(probes) == 144 and all(set(r) == {"id","profile","system","user"} and r["profile"] == "direct"
                                      for r in probes), "开发题目录异常")
    state = json.loads(blobs["pending.json"])
    require(state["dataset_version"] == VERSION and state["training_allowed"] is False and
            state["split_sha256"] == {"train": m["files"][TRAIN], "validation": m["files"][VALIDATION]},
            "候选清单与输入不一致")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, help="本地受控数据根目录。省略时只检查公开清单和索引")
    args = parser.parse_args()
    manifest, index = verify_public()
    if args.bundle:
        verify_bundle(args.bundle, manifest, index)
    print(json.dumps(dict(version=VERSION, public_index_verified=len(index),
                          controlled_files_verified=len(FILES) if args.bundle else 0,
                          training_allowed=False, training_started=False)))
