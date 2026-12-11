"""Validate a review bundle or a portable train/validation tree with local CPU components."""

import argparse
import json
import os
import re
import statistics
import wave
from pathlib import Path

import numpy as np
from PIL import Image

from .data_audit import checked_path, rows
from .dry_run import OFFLINE
from .model_files import PROJECT, digest, official_metadata, official_pins


def summary(lengths):
    return {"rows": len(lengths), "min": min(lengths), "median": statistics.median(lengths), "max": max(lengths)}


def verify_model(project, metadata, role):
    pin = official_pins(project)[role]
    root = metadata / pin["model_id"].split("/")[-1]
    result = official_metadata(role, root, pin)
    if not result["architecture"]["verified"] or result["unexpected_weight_or_adapter_files"]:
        raise ValueError(f"固定处理器元数据不可用：{role}")
    return root, pin["revision"]


def text_example(tokenizer, messages, budget):
    if [row["role"] for row in messages] != ["system", "user", "assistant"] or any(
            not isinstance(row["content"], str) or not row["content"].strip() for row in messages):
        raise ValueError("文字样本须包含一轮 system/user/assistant 非空消息")
    prefix = tokenizer.apply_chat_template(messages[:-1], add_generation_prompt=True, tokenize=False, enable_thinking=False)
    rendered = tokenizer.apply_chat_template(messages, add_generation_prompt=False, tokenize=False, enable_thinking=False)
    prefix_ids = tokenizer.encode(prefix, add_special_tokens=False)
    ids = tokenizer.encode(rendered, add_special_tokens=False)
    target = ids[len(prefix_ids):]
    ends = [index for index, token in enumerate(target) if token == tokenizer.eos_token_id]
    if ids[:len(prefix_ids)] != prefix_ids or len(ids) > budget or len(ends) != 1 or ends[0] == 0:
        raise ValueError("答案边界、长度或监督 EOS 不符")
    if tokenizer.decode(target[ends[0] + 1:]).strip():
        raise ValueError("EOS 后存在非空白文本")
    return {"input_ids": ids, "labels": [-100] * len(prefix_ids) + target[:ends[0] + 1] +
            [-100] * (len(target) - ends[0] - 1), "attention_mask": [1] * len(ids)}


def split_rows(bundle, role, slot, portable):
    if portable:
        filename = f"{slot}.messages.jsonl" if role == "text" else f"{slot}.jsonl"
        return rows(bundle / role / filename)
    return rows(bundle / "candidate" / f"{role}-{slot}-review.jsonl")


def text_check(root, bundle, portable):
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(root, local_files_only=True, trust_remote_code=False)
    stats = {}
    for slot in ("train", "validation"):
        lengths = []
        for row in split_rows(bundle, "text", slot, portable):
            record = text_example(tokenizer, row["messages"], 4096)
            lengths.append(len(record["input_ids"]))
        stats[slot] = summary(lengths)
    return stats


def vision_check(project, root, bundle, portable):
    from transformers import AutoImageProcessor, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(root, local_files_only=True, trust_remote_code=False)
    if not tokenizer.chat_template:
        tokenizer.chat_template = json.loads((root / "chat_template.json").read_text())["chat_template"]
    processor = AutoImageProcessor.from_pretrained(root, backend="pil", local_files_only=True, trust_remote_code=False)
    stats = {}
    for slot in ("train", "validation"):
        lengths, tokens_by_image, option_checks = [], [], 0
        for row in split_rows(bundle, "vision", slot, portable):
            answer = row["answer"] if portable else row["reference"]
            if row.get("topic") == "publisher_solder_roi":
                options = dict(re.findall(r"([ABC])[｜|]([^；;。]+)", row["question"]))
                letter, separator, answer = row["reference"].partition("。")
                if not separator or set(options) != {"A", "B", "C"} or not answer.startswith(options.get(letter, "§")):
                    raise ValueError(f"视觉候选的选项与答案文字不一致：{row['id']}")
                option_checks += 1
            path = checked_path(bundle / "vision" if portable else project, row["images"][0]["path"])
            if portable and digest(path) != row["images"][0]["sha256"]:
                raise ValueError(f"视觉媒体摘要变化：{row['id']}")
            with Image.open(path) as image:
                processed = processor(images=image.convert("RGB"), return_tensors="np",
                                      size={"shortest_edge": 65536, "longest_edge": 1572864})
            grid = processed["image_grid_thw"][0]
            image_tokens = int(grid.prod()) // (processor.merge_size ** 2)
            tokens_by_image.append(image_tokens)
            content = [{"type": "image"}, {"type": "text", "text": row["question"]}]
            if not row["image_first"]:
                content.reverse()
            prompt = [
                {"role": "system", "content": [{"type": "text", "text": row["system"]}]},
                {"role": "user", "content": content},
            ]
            before = tokenizer.apply_chat_template(prompt, tokenize=False, add_generation_prompt=True)
            after = tokenizer.apply_chat_template(prompt + [{"role": "assistant", "content": answer}],
                                                  tokenize=False, add_generation_prompt=False)
            if before.count("<|image_pad|>") != 1 or after.count("<|image_pad|>") != 1:
                raise ValueError(f"视觉占位错误：{row['id']}")
            slots = "<|image_pad|>" * image_tokens
            prefix = tokenizer.encode(before.replace("<|image_pad|>", slots), add_special_tokens=False)
            sequence = tokenizer.encode(after.replace("<|image_pad|>", slots), add_special_tokens=False)
            if (len(sequence) > 4096 or sequence[:len(prefix)] != prefix or
                    tokenizer.eos_token_id not in sequence[len(prefix):]):
                raise ValueError(f"视觉前缀、答案 EOS 或总长度未通过：{row['id']}")
            lengths.append(len(sequence))
        stats[slot] = summary(lengths) | {"image_tokens_max": max(tokens_by_image), "multiple_choice_consistency_checked": option_checks}
    return stats


def audio_check(project, root, bundle, portable):
    from transformers import AutoFeatureExtractor, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(root, local_files_only=True, trust_remote_code=False)
    feature_extractor = AutoFeatureExtractor.from_pretrained(root, local_files_only=True, trust_remote_code=False)
    stats = {}
    for slot in ("train", "validation"):
        frame_lengths, token_lengths = [], []
        for row in split_rows(bundle, "asr", slot, portable):
            audio = checked_path(bundle / "asr", row["audio"]) if portable else checked_path(project, row["audio"]["path"])
            with wave.open(str(audio), "rb") as original:
                fr = original.getframerate()
                if (fr, original.getnchannels(), original.getsampwidth()) != (16000, 1, 2):
                    raise ValueError(f"语音参数不符：{row['id']}")
                signal = np.frombuffer(original.readframes(original.getnframes()), dtype="<i2").astype(np.float32)
            frame = feature_extractor(signal / 32768, sampling_rate=fr, padding=False, return_tensors="np")
            values = frame["input_features"]
            if not np.isfinite(values).all() or values.shape[1] != feature_extractor.feature_size:
                raise ValueError(f"ASR 特征不符：{row['id']}")
            transcript = row["text"] if portable else "language Chinese<asr_text>" + row["reference"]
            if not transcript.startswith("language Chinese<asr_text>") or not transcript.split("<asr_text>", 1)[1].strip():
                raise ValueError(f"音频缺少明确的中文参考稿：{row['id']}")
            target = tokenizer.encode(transcript, add_special_tokens=False)
            if not target:
                raise ValueError(f"ASR 参考稿无法编码：{row['id']}")
            frame_lengths.append(values.shape[-1])
            token_lengths.append(len(target))
        stats[slot] = {"mel_frames": summary(frame_lengths), "reference_tokens": summary(token_lengths)}
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--project", type=Path, default=PROJECT)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--portable", action="store_true", help="bundle 指向独立 trainer-inputs 目录")
    parser.add_argument("--legacy-dir", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.environ.update(OFFLINE)

    result = {}
    for role in ("text", "vision", "asr"):
        base, revision = verify_model(args.project.resolve(), args.metadata, role)
        if role == "text":
            receipt = text_check(base, args.bundle, args.portable)
        elif role == "vision":
            receipt = vision_check(args.project.resolve(), base, args.bundle, args.portable)
        else:
            receipt = audio_check(args.project.resolve(), base, args.bundle, args.portable)
        result[role] = {"model_revision": revision, "candidate_results": receipt}
    print(json.dumps({"status": "cpu_candidate_preflight_passed", "locked_inputs_processed": False,
                      "training_started": False, "results": result}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
