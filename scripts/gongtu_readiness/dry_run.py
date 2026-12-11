"""Run CPU-only training input checks one modality at a time. No model is loaded."""

import argparse
import contextlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from .data_audit import SPEECH, TEXT, VISION, checked_path, rows
from .model_files import DATA, PROJECT, TARGETS, digest, official_metadata, official_pins

PLAN = Path("platform/gongtu-080-training-plan.json")
OFFLINE = {"CUDA_VISIBLE_DEVICES": "", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
           "HF_HUB_DISABLE_TELEMETRY": "1", "PYTHONDONTWRITEBYTECODE": "1", "TOKENIZERS_PARALLELISM": "false"}


def length_summary(lengths):
    return {"rows": len(lengths), "min_tokens": min(lengths), "median_tokens": statistics.median(lengths),
            "max_tokens": max(lengths)}


def legacy_run(script, arguments):
    result = subprocess.run([sys.executable, "-B", str(script), *map(str, arguments), "--dry-run"],
                            env=os.environ | OFFLINE, check=True, text=True, capture_output=True)
    value = json.loads(result.stdout)
    return {"entry_sha256": digest(script), "train_rows": value["train_rows"],
            "validation_rows_in_legacy_input": value["validation_rows"], "reported_gpu_tested": value.get("gpu_tested"),
            "formal_training_called": False, "warnings": len(result.stderr.splitlines())}


def text_check(project, base, legacy, output, settings):
    sys.path.insert(0, str(legacy / "day1"))
    from pipeline import AssistantCollator, audit_text_labels, native_tokenizer, tokenize_example

    train_dir = project / DATA / TEXT / "text"
    tokenizer = native_tokenizer(base)
    budget = settings["preflight_token_limit"]
    counts = {}
    first_pair = None
    for split in ("train", "validation"):
        sizes = []
        shortest, longest = None, None
        for row in rows(train_dir / f"{split}.messages.jsonl"):
            example = tokenize_example(tokenizer, row["messages"], budget)
            evidence = audit_text_labels(tokenizer, row["messages"], example)
            sizes.append(evidence["input_tokens"])
            if shortest is None or len(example["input_ids"]) < len(shortest["input_ids"]):
                shortest = example
            if longest is None or len(example["input_ids"]) > len(longest["input_ids"]):
                longest = example
        counts[split] = length_summary(sizes) | {"assistant_eos_checked": len(sizes)}
        if split == "train":
            first_pair = (shortest, longest)

    collator_status = "passed"
    try:
        collator = AssistantCollator(tokenizer.pad_token_id)
        batch = collator(list(first_pair))
        first_len = len(first_pair[0]["input_ids"])
        if not batch["labels"][0, first_len:].eq(-100).all().item():
            raise ValueError("Pad mask mismatch")
    except ImportError as error:
        collator_status = f"unavailable: {type(error).__name__}"

    prepared = legacy / "day1/3-train/1-train.py"
    with tempfile.TemporaryDirectory(dir=output) as directory:
        config = Path(directory) / "config.json"
        config.write_text(json.dumps({"model_dir": str(base), "max_length": budget, "purpose": "CPU dry run only"}))
        result = legacy_run(prepared, ["--config", config, "--prepared-dir", train_dir, "--model-dir", base,
                                      "--output-root", output])
    return {"splits": counts, "legacy_entry": result, "CPU_collator": collator_status,
            "tokenizer": type(tokenizer).__name__, "eos_token_id": tokenizer.eos_token_id}


def vision_check(project, base, legacy, output, settings):
    from PIL import Image
    from transformers import AutoImageProcessor, AutoTokenizer

    sys.path.insert(0, str(legacy / "day1/multimodal"))
    from dataset import load_records

    train_dir = project / DATA / VISION / "vision"
    result = legacy_run(legacy / "day1/multimodal/train_vl.py",
                        ["--model-dir", base, "--data", train_dir / "train.jsonl", "--output-root", output,
                         "--max-length", settings["preflight_token_limit"], "--allow-unreviewed"])

    tokenizer = AutoTokenizer.from_pretrained(base, local_files_only=True, trust_remote_code=False)
    if not tokenizer.chat_template:
        tokenizer.chat_template = json.loads((base / "chat_template.json").read_text())["chat_template"]
    processor = AutoImageProcessor.from_pretrained(base, backend="pil", local_files_only=True, trust_remote_code=False)
    merge_size = processor.merge_size
    pixels = settings["cpu_dry_run_image_pixels"]
    image_size = {"shortest_edge": pixels["min"], "longest_edge": pixels["max"]}
    output_stats = {}
    for split in ("train", "validation"):
        sizes, image_tokens = [], []
        for row in load_records(train_dir / f"{split}.jsonl", allow_unreviewed=True):
            path = row["_paths"][0]
            with Image.open(path) as image:
                encoded = processor(images=image.convert("RGB"), return_tensors="np", size=image_size)
            grid = encoded["image_grid_thw"][0]
            tokens = int(grid.prod()) // (merge_size ** 2)
            image_tokens.append(tokens)
            messages = [
                {"role": "system", "content": [{"type": "text", "text": row["system"]}]},
                {"role": "user", "content": [{"type": "image"}, {"type": "text", "text": row["question"]}]},
            ]
            if not row.get("image_first"):
                messages[-1]["content"].reverse()
            prefix = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
            full = tokenizer.apply_chat_template(messages + [{"role": "assistant", "content": row["answer"]}],
                                                 tokenize=False, add_generation_prompt=False)
            if full.count("<|image_pad|>") != 1:
                raise ValueError("视觉标记数量错误")
            pad = "<|image_pad|>" * tokens
            prefix_ids = tokenizer.encode(prefix.replace("<|image_pad|>", pad), add_special_tokens=False)
            ids = tokenizer.encode(full.replace("<|image_pad|>", pad), add_special_tokens=False)
            if (len(ids) > settings["preflight_token_limit"] or ids[:len(prefix_ids)] != prefix_ids or
                    tokenizer.eos_token_id not in ids[len(prefix_ids):]):
                raise ValueError(f"原生视觉答案、EOS 或序列长度异常: {row['id']} ({len(ids)} tokens)")
            sizes.append(len(ids))
        output_stats[split] = length_summary(sizes) | {"max_image_tokens": max(image_tokens),
                                                        "assistant_eos_checked": len(sizes)}
    return {"legacy_entry": result, "splits": output_stats, "processor": type(processor).__name__,
            "scope": "CPU official still-image Processor plus native chat; CUDA Unsloth collator pending"}


def asr_check(project, base, settings):
    import numpy as np
    from transformers import AutoFeatureExtractor, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(base, local_files_only=True, trust_remote_code=False)
    template = json.loads((base / "chat_template.json").read_text())["chat_template"]
    processor = AutoFeatureExtractor.from_pretrained(base, local_files_only=True, trust_remote_code=False)
    rate = settings["preflight_sample_rate"]
    sizes, features = [], []
    for parent, name, _ in SPEECH:
        directory = project / DATA / parent
        for row in rows(directory / name):
            path = checked_path(directory, row["audio"])
            with wave.open(str(path), "rb") as audio:
                if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (rate, 1, 2):
                    raise ValueError("ASR 输入与官方特征提取器契约不符")
                samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(np.float32) / 32768
            prefix = tokenizer.apply_chat_template(
                [{"role": "user", "content": [{"type": "audio"}]}], chat_template=template,
                tokenize=False, add_generation_prompt=True)
            if not prefix or "<|audio_pad|>" not in prefix:
                raise ValueError("原生 ASR 音频标记缺失")
            label = "language Chinese<asr_text>" + row["text"]
            ids = tokenizer.encode(label, add_special_tokens=False)
            result = processor(samples, sampling_rate=rate, padding=False, return_tensors="np")
            frames = result["input_features"]
            if not ids or frames.shape[1] != processor.feature_size or not np.isfinite(frames).all():
                raise ValueError(f"ASR 音频或参考文本处理失败: {row['id']}")
            sizes.append(len(ids) + 1)
            features.append(frames.shape[-1])
    return {"unassigned_candidate_labels": length_summary(sizes), "mel_feature_frames_range": [min(features), max(features)],
            "feature_extractor": type(processor).__name__, "eos_token_id": tokenizer.eos_token_id,
            "official_qwen_asr_sft_entry": "awaiting approved split and target qwen-asr environment"}


def run(args):
    project = args.project.resolve()
    stage_plan = args.plan or PROJECT / PLAN
    config = json.loads(stage_plan.read_text())
    if config["training_allowed"] or not config["output_policy"]["unique_run_id"] or config["output_policy"]["automatic_merge"]:
        raise ValueError("预检配置只能在独立输出目录运行")
    role = args.role
    settings = config[role]
    pin = official_pins(project)[role]
    receipt = official_metadata(role, args.metadata / pin["model_id"].split("/")[-1], pin)
    base = args.metadata / pin["model_id"].split("/")[-1]
    if (not receipt["architecture"]["verified"] or not receipt["architecture"]["weight_index_matches_pinned_shards"]
            or receipt["unexpected_weight_or_adapter_files"]):
        raise ValueError("已固定基座的架构或索引不符")
    if settings["expected_architecture"] != TARGETS[role][2]:
        raise ValueError("训练计划架构和对应基座不符")
    if not args.output_root.is_dir() or not os.access(args.output_root, os.W_OK | os.X_OK):
        raise ValueError("输出根目录必须存在且可写")
    runtime = project / ".runtime"
    output_root = args.output_root.resolve()
    protected = (project / DATA, runtime / "models", runtime / "releases", args.metadata.resolve())
    if output_root in {project, runtime} or any(output_root.is_relative_to(path) for path in protected):
        raise ValueError("预检需独立输出根目录")
    for site in args.extra_site:
        sys.path.append(str(site.resolve()))
    os.environ.update(OFFLINE)
    with tempfile.TemporaryDirectory(prefix=f"gongtu-{role}-dry-", dir=args.output_root) as folder:
        target = Path(folder)
        # Prevent third-party diagnostics from mixing with the JSON receipt.
        with contextlib.redirect_stdout(sys.stderr):
            if role == "text":
                checks = text_check(project, base, args.legacy_root, target, settings)
            elif role == "vision":
                checks = vision_check(project, base, args.legacy_root, target, settings)
            else:
                checks = asr_check(project, base, settings)
    return {"role": role, "status": "cpu_dry_run_passed", "model_id": receipt["model_id"],
            "revision": receipt["revision"], "architecture": receipt["architecture"], "checks": checks,
            "plan_sha256": digest(stage_plan), "settings": settings, "output_isolation_checked": True,
            "locked_test_opened_for_processing": False, "cuda_training_started": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=TARGETS)
    parser.add_argument("--project", type=Path, default=PROJECT)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--legacy-root", type=Path)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--extra-site", type=Path, action="append", default=[])
    args = parser.parse_args()
    if args.role != "asr" and not args.legacy_root:
        parser.error("文字、视觉要求指定现有原训练项目路径")
    print(json.dumps(run(args), ensure_ascii=False, indent=2))
