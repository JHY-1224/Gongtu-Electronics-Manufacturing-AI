"""Standalone Qwen text and vision LoRA entry with a separate CPU dry run."""

import argparse
import json
import math
import os
from pathlib import Path
from uuid import uuid4

from PIL import Image

from .candidate_preflight import split_rows, text_check, text_example, verify_model, vision_check
from .data_audit import checked_path
from .dry_run import OFFLINE
from .model_files import PROJECT, digest, official_metadata, official_pins


def signed_inputs(root, role, approval_path):
    approval = json.loads(approval_path.read_text(encoding="utf-8"))
    if (approval.get("training_allowed") is not True or approval.get("role") != role or
            not all(isinstance(approval.get(key), str) and approval[key].strip()
                    for key in ("dataset_version", "review_record", "rights_record"))):
        raise ValueError("训练需要该模态准确版本的正式内容与权利批准记录")
    manifest = approval["split_sha256"]
    if set(manifest) != {"train", "validation"}:
        raise ValueError("正式训练目录仅接受 train 与 validation 的批准摘要")
    result, seen_ids, sources, pictures = {}, set(), {}, {}
    for slot in ("train", "validation"):
        filename = f"{slot}.messages.jsonl" if role == "text" else f"{slot}.jsonl"
        if digest(checked_path(root / role, filename)) != manifest[slot]:
            raise ValueError(f"获批数据摘要变化：{slot}")
        result[slot] = split_rows(root, role, slot, True)
        for row in result[slot]:
            if row["id"] in seen_ids:
                raise ValueError("训练与验证出现重复样本 ID")
            seen_ids.add(row["id"])
            if role == "vision":
                family = row["source_group"].split("/", 1)[0]
                image, = row["images"]
                if (row["expert_reviewed"] is not True or row["split"] != slot or
                        sources.setdefault(family, slot) != slot or pictures.setdefault(image["sha256"], slot) != slot):
                    raise ValueError("视觉划分、来源或专家审核未通过")
    return result, approval


class VisionCollator:
    def __init__(self, processor, directory):
        self.processor = processor
        self.directory = directory

    def __call__(self, examples):
        row, = examples
        item, = row["images"]
        original = checked_path(self.directory, item["path"])
        if digest(original) != item["sha256"]:
            raise ValueError("视觉训练时媒体摘要发生变化")
        with Image.open(original) as source:
            image = source.convert("RGB")
        content = [{"type": "image"}, {"type": "text", "text": row["question"]}]
        if not row["image_first"]:
            content.reverse()
        prompt = [{"role": "system", "content": [{"type": "text", "text": row["system"]}]},
                  {"role": "user", "content": content}]
        answer = {"role": "assistant", "content": [{"type": "text", "text": row["answer"]}]}
        tokenizer = self.processor.tokenizer
        prefix = tokenizer.apply_chat_template(prompt, tokenize=False, add_generation_prompt=True)
        completed = tokenizer.apply_chat_template(prompt + [answer], tokenize=False, add_generation_prompt=False)
        pixels = {"shortest_edge": 65536, "longest_edge": 1572864}
        before = self.processor(text=prefix, images=image, size=pixels, return_tensors="pt")["input_ids"][0]
        features = self.processor(text=completed, images=image, size=pixels, return_tensors="pt")
        inputs = features["input_ids"][0]
        target = inputs[len(before):]
        eos = (target == tokenizer.eos_token_id).nonzero().flatten().tolist()
        if len(inputs) > 4096 or not before.equal(inputs[:len(before)]) or len(eos) != 1 or eos[0] == 0:
            raise ValueError("视觉原生序列长度、前缀或 EOS 不符")
        labels = features["input_ids"].clone()
        labels[0, :len(before)] = -100
        labels[0, len(before) + eos[0] + 1:] = -100
        return dict(features) | {"labels": labels}


def run(args):
    os.environ.update({key: value for key, value in OFFLINE.items() if key != "CUDA_VISIBLE_DEVICES"})
    root, revision = verify_model(PROJECT, args.metadata, args.role)
    if args.dry_run:
        preflight = (text_check(root, args.inputs, True) if args.role == "text" else
                     vision_check(PROJECT, root, args.inputs, True))
        return {"status": "cpu_dry_run_passed", "role": args.role, "revision": revision,
                "splits": preflight, "training_started": False}

    if not args.approval or not args.config or not args.output_root:
        raise ValueError("正式运行须提供批准记录、训练配置和独立输出根目录")
    data, approval = signed_inputs(args.inputs, args.role, args.approval)
    pin = official_pins()[args.role]
    verification = official_metadata(args.role, root, pin)
    if (not verification["all_pinned_files_verified"] or not verification["architecture"]["weight_index_matches_pinned_shards"] or
            verification["actual_weight_shards_verified"] != verification["weight_shards"]):
        raise ValueError("正式训练前须逐件验证官方权重及分片索引")

    config = json.loads(args.config.read_text(encoding="utf-8"))
    if (not 1 <= config["rank"] <= 64 or not 1 <= config["alpha"] <= 128 or
            not 0 < config["learning_rate"] <= 0.01 or not 0 < config["epochs"] <= 20 or
            not 1 <= config["accumulation"] <= 128 or not 0 <= config["dropout"] < 1):
        raise ValueError("LoRA 配置值超出当前训练入口范围")
    output = args.output_root.resolve(strict=True)
    if (output == PROJECT or output.is_relative_to(args.metadata.resolve()) or
            output.is_relative_to(args.inputs.resolve()) or output.is_relative_to(PROJECT / "data")):
        raise ValueError("输出目录不能位于基座和输入目录")

    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import (AutoModelForCausalLM, AutoModelForImageTextToText, AutoProcessor, AutoTokenizer,
                              Trainer, TrainingArguments, default_data_collator)

    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise RuntimeError("此入口须在支持 BF16 的 NVIDIA CUDA 环境执行")
    run_dir = output / (args.role + "-" + uuid4().hex)
    run_dir.mkdir()
    receipt = {"status": "initializing", "role": args.role, "run_id": run_dir.name, "revision": revision,
               "model_id": pin["model_id"], "data_approval": approval, "config": config,
               "base_file_digests": {name: row["sha256"] for name, row in verification["files"].items()},
               "samples": {slot: len(rows) for slot, rows in data.items()}, "smoke_only": args.smoke}
    manifest = run_dir / "run.json"

    def record(state, **fields):
        receipt.update(status=state, **fields)
        temporary = manifest.with_suffix(".tmp")
        temporary.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(manifest)

    record("initializing")
    try:
        vision = args.role == "vision"
        loader = AutoModelForImageTextToText if vision else AutoModelForCausalLM
        model = loader.from_pretrained(root, local_files_only=True, trust_remote_code=False, dtype=torch.bfloat16)
        model.config.use_cache = False
        targets = [name for name, layer in model.named_modules()
                   if isinstance(layer, torch.nn.Linear) and name.rsplit(".", 1)[-1] in {"q_proj", "v_proj"}
                   and (not vision or "language_model" in name.split("."))]
        if not targets:
            raise RuntimeError("找不到当前架构的语言注意力 LoRA 目标层")
        model.enable_input_require_grads()
        model = get_peft_model(model, LoraConfig(r=config["rank"], lora_alpha=config["alpha"],
                               lora_dropout=config["dropout"], target_modules=targets, bias="none", task_type="CAUSAL_LM"))
        if vision:
            processor = AutoProcessor.from_pretrained(root, local_files_only=True, trust_remote_code=False)
            collator = VisionCollator(processor, args.inputs / "vision")
        else:
            tokenizer = AutoTokenizer.from_pretrained(root, local_files_only=True, trust_remote_code=False)
            data = {slot: [text_example(tokenizer, row["messages"], 4096) for row in rows] for slot, rows in data.items()}
            collator = default_data_collator
        collator(data["train"][:1])
        trainer = Trainer(model=model, train_dataset=data["train"], eval_dataset=data["validation"], data_collator=collator,
                          args=TrainingArguments(output_dir=str(run_dir / "checkpoints"), bf16=True,
                              per_device_train_batch_size=1, per_device_eval_batch_size=1,
                              gradient_accumulation_steps=1 if args.smoke else config["accumulation"],
                              num_train_epochs=config["epochs"], max_steps=1 if args.smoke else -1,
                              learning_rate=config["learning_rate"], seed=config["seed"], gradient_checkpointing=True,
                              remove_unused_columns=False, prediction_loss_only=True, label_names=["labels"],
                              eval_strategy="no" if args.smoke else "epoch", save_strategy="no" if args.smoke else "epoch",
                              logging_steps=1, report_to=[]))
        record("training", lora_targets=targets)
        result = trainer.train()
        if not math.isfinite(result.training_loss):
            raise RuntimeError("训练损失非有限值")
        validation = {} if args.smoke else trainer.evaluate()
        if validation and not math.isfinite(validation["eval_loss"]):
            raise RuntimeError("验证损失非有限值")
        model.save_pretrained(run_dir / "adapter", safe_serialization=True, save_embedding_layers=False)
        adapter = {path.name: digest(path) for path in (run_dir / "adapter").iterdir() if path.is_file()}
        (run_dir / "trainer-log.json").write_text(json.dumps(trainer.state.log_history, indent=2) + "\n")
        record("completed", steps=result.global_step, loss=result.training_loss, validation=validation, adapter_sha256=adapter)
    except BaseException as error:
        record("failed", error_type=type(error).__name__, error=str(error)[:1800])
        raise
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("text", "vision"))
    for path_argument in ("inputs", "metadata", "approval", "config", "output-root"):
        parser.add_argument("--" + path_argument, type=Path, required=path_argument in {"inputs", "metadata"})
    exclusive = parser.add_mutually_exclusive_group(required=True)
    exclusive.add_argument("--dry-run", action="store_true")
    exclusive.add_argument("--smoke", action="store_true")
    exclusive.add_argument("--train", action="store_true")
    print(json.dumps(run(parser.parse_args()), ensure_ascii=False, indent=2))
