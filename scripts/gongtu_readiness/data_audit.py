"""Inventory frozen candidate data and keep formal training splits blocked until eligible."""

import argparse
import hashlib
import json
import re
import unicodedata
import wave
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from PIL import Image

from .model_files import DATA, PROJECT, digest

TEXT = Path("exports/pcba-curated-20261210-v1")
VISION = Path("exports/pcba-curated-20261210-v2")
SPEECH = (
    (Path("."), "candidates/asr/review_queue.jsonl", "public_general_mandarin"),
    (Path("batches/pcba-expansion-20261210-v2"), "candidates/asr/review_queue.jsonl", "public_general_mandarin"),
    (Path("batches/pcba-simulated-speech-20261210-v1"), "asr_manifest.jsonl", "synthetic_domain"),
)
SPLITS = ("train", "validation", "locked_test")
STEMS = dict(zip(SPLITS, ("train", "validation", "locked-test"), strict=True))
VERSION = "gongtu-080-readiness-20261211-r1"


def rows(path):
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def checked_path(parent, relative):
    path = (parent / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(parent.resolve()) or not path.is_file():
        raise ValueError(f"找不到范围内的证据文件 {relative}")
    return path


def normalize(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def check_identity(index, key, split):
    if key:
        index[key].add(split)


def overlap(index):
    return {key: sorted(splits) for key, splits in index.items() if len(splits) > 1}


def spec_file(project, file, n):
    return {"path": file.relative_to(project).as_posix(), "sha256": digest(file), "rows": n}


def text_audit(project, data):
    meta = {row["id"]: row for row in rows(data / TEXT / "provenance/text.jsonl")}
    groups, sources, prompts, ids = (defaultdict(set) for _ in range(4))
    duplicate_prompts, normalized_answers, counts, kind_counts = Counter(), Counter(), {}, Counter()
    license_counts, mismatch_ids, numeric_checked, reviews = Counter(), [], 0, 0
    for split, stem in STEMS.items():
        path = data / TEXT / "text" / f"{stem}.messages.jsonl"
        split_rows = rows(path)
        counts[split] = spec_file(project, path, len(split_rows))
        for row in split_rows:
            ident = row["id"]
            record = meta[ident]
            messages = row["messages"]
            if [item.get("role") for item in messages] != ["system", "user", "assistant"] or not all(
                isinstance(item.get("content"), str) and item["content"].strip() for item in messages
            ) or record["split"] != ("test" if split == "locked_test" else split):
                raise ValueError(f"文本角色、内容或分组不符: {ident}")
            dup = normalize(messages[1]["content"])
            check_identity(prompts, dup, split)
            check_identity(ids, ident, split)
            duplicate_prompts[dup] += 1
            normalized_answers[normalize(messages[2]["content"])] += 1
            check_identity(groups, record["case_group"], split)
            check_identity(sources, record["provenance"].get("source_id"), split)
            kind_counts[record["kind"]] += 1
            license_counts[record["provenance"].get("license") or "unrecorded"] += 1
            reviews += record["expert_reviewed"] is True
            reference = record["provenance"].get("truth", {}).get("result")
            if reference is None:
                continue
            numeric_checked += 1
            assistant = unicodedata.normalize("NFKC", messages[2]["content"])
            numbers = re.findall(r"[-+]?[0-9]+(?:\.[0-9]+)?", assistant)
            if Decimal(str(reference)) not in map(Decimal, numbers):
                mismatch_ids.append(ident)
    if set(ids) != set(meta):
        raise ValueError("文字对话和溯源样本不一一对应")
    return {
        "candidate_splits": counts, "approved_splits": dict.fromkeys(SPLITS, 0), "reviewed_rows": reviews,
        "source_kinds": dict(kind_counts), "licenses": dict(license_counts), "case_group_overlap": overlap(groups),
        "publisher_or_generation_source_overlap": overlap(sources), "exact_prompt_split_overlaps": len(overlap(prompts)),
        "id_split_overlap": overlap(ids), "exact_duplicate_prompt_rows": sum(v - 1 for v in duplicate_prompts.values()),
        "repeated_answer_rows": sum(v - 1 for v in normalized_answers.values()), "reference_numbers_checked": numeric_checked,
        "numeric_answer_value_mismatch_ids": mismatch_ids,
        "semantic_validation": "source facts and independent expert review still outstanding",
    }


def vision_audit(project, data):
    package = data / VISION
    meta = {row["id"]: row for row in rows(package / "provenance/vision.jsonl")}
    groups, publishers, objects, pixels = (defaultdict(set) for _ in range(4))
    counts, licenses, tasks, dimensions = {}, Counter(), Counter(), []
    original_bytes, reviewed, annotated = 0, 0, 0
    for split, stem in STEMS.items():
        path = package / "vision" / f"{stem}.jsonl"
        split_rows = rows(path)
        counts[split] = spec_file(project, path, len(split_rows))
        for row in split_rows:
            ref = meta[row["id"]]
            expected_split = "test" if split == "locked_test" else split
            if (row["source_group"] != ref["group"] or row["split"] != ref["split"] or
                    row["split"] != expected_split or not row["question"].strip() or not row["answer"].strip()):
                raise ValueError(f"视觉样本与溯源未对齐: {row['id']}")
            if len(row["images"]) != 1:
                raise ValueError(f"预期单全幅图像: {row['id']}")
            item = row["images"][0]
            image = checked_path(package / "vision", item["path"])
            original = checked_path(package / "vision", ref["original_path"])
            original_bytes += original.stat().st_size
            if digest(original) != ref["original_sha256"] or digest(image) != item["sha256"]:
                raise ValueError(f"视觉原件或预览哈希错误: {row['id']}")
            with Image.open(image) as decoded:
                decoded.load()
                dimensions.append(decoded.size)
            check_identity(groups, ref["group"], split)
            check_identity(publishers, ref["source"], split)
            check_identity(objects, ref["original_sha256"], split)
            check_identity(pixels, ref["original_pixel_sha256"], split)
            licenses[ref["source_license"]] += 1
            tasks[ref["task"]] += 1
            reviewed += row.get("expert_reviewed") is True
            annotated += isinstance(ref.get("label"), dict) and bool(ref["label"])
    if len(dimensions) != len(meta):
        raise ValueError("视觉样本与溯源计数不同")
    return {
        "candidate_splits": counts, "approved_splits": dict.fromkeys(SPLITS, 0), "reviewed_rows": reviewed,
        "images_decoded": len(dimensions), "source_annotation_rows": annotated,
        "image_shape_min": [min(v) for v in zip(*dimensions)], "image_shape_max": [max(v) for v in zip(*dimensions)],
        "original_bytes": original_bytes, "tasks": dict(tasks), "licenses": dict(licenses), "group_overlap": overlap(groups),
        "original_sha_overlap": overlap(objects), "original_pixel_overlap": overlap(pixels),
        "publisher_overlap": overlap(publishers), "physical_factory_spi_and_axi": 0,
    }


def audio_audit(project, data):
    groups, actual_ids, raw, pcm = (defaultdict(set) for _ in range(4))
    media, source_files, reviews, speaker_counts, rates = Counter(), [], Counter(), Counter(), Counter()
    duration, approved, missing_industry_terms = 0.0, 0, 0
    for base, filename, category in SPEECH:
        source = data / base / filename
        entries = rows(source)
        source_files.append(spec_file(project, source, len(entries)) | {"scope": category})
        for row in entries:
            path = checked_path(data / base, row["audio"])
            actual = digest(path)
            if actual != row["audio_sha256"] or not row["text"].strip():
                raise ValueError(f"语音文件或转写不完整: {row['id']}")
            with wave.open(str(path), "rb") as audio:
                rate = audio.getframerate()
                frames = audio.readframes(audio.getnframes())
                length = audio.getnframes() / rate
                if (rate != 16000 or audio.getnchannels() != 1 or audio.getsampwidth() != 2 or not frames or
                        abs(length - row["duration_s"]) > .001):
                    raise ValueError(f"音频编码或时长不符: {row['id']}")
            pcm_hash = hashlib.sha256(frames).hexdigest()
            if row.get("pcm_sha256", pcm_hash) != pcm_hash:
                raise ValueError(f"PCM 校验失败: {row['id']}")
            partition = row["split"] or "unassigned"
            check_identity(groups, row["source_group"], partition)
            check_identity(raw, actual, partition)
            check_identity(pcm, pcm_hash, partition)
            check_identity(actual_ids, row["id"], partition)
            media[category] += 1
            speaker_counts[row["source_group"]] += 1
            reviews[row["transcript_review"]] += 1
            rates[rate] += 1
            duration += length
            approved += row.get("training_approved") is True
            missing_industry_terms += not row.get("domain_terms")
    return {
        "candidate_splits": dict.fromkeys(SPLITS, 0), "approved_splits": dict.fromkeys(SPLITS, 0),
        "unassigned_audio": sum(media.values()), "approved": approved, "duration_seconds": round(duration, 3),
        "media": dict(media), "speaker_or_synthetic_voice_groups": dict(speaker_counts),
        "sample_rates": dict(rates), "transcript_review": dict(reviews), "missing_domain_term_tags": missing_industry_terms,
        "source_manifests": source_files, "exact_container_duplicates": sum(media.values()) - len(raw),
        "pcm_duplicates": sum(media.values()) - len(pcm), "distinct_ids": len(actual_ids),
        "group_overlap": overlap(groups), "byte_overlap": overlap(raw), "pcm_overlap": overlap(pcm),
        "split_check_basis": "all samples unassigned, no formal split exists",
    }


def write_result(project, out):
    data = project / DATA
    result = {"text": text_audit(project, data), "vision": vision_audit(project, data), "asr": audio_audit(project, data)}
    out.mkdir(parents=True, exist_ok=True)
    manifest = {
        "version": VERSION, "status": "candidate_audit_only", "training_allowed": False,
        "locked_test_policy": "keep existing blind inputs and reference answers separate, use once for approved final acceptance",
        "models": {model: {"candidate_splits": r["candidate_splits"], "approved_splits": r["approved_splits"]}
                   for model, r in result.items()},
    }
    license_summary = {
        "text": result["text"]["licenses"], "vision": result["vision"]["licenses"],
        "asr": {"public_AISHELL": "Apache-2.0, publisher transcripts pending listening verification",
                "synthetic": "project script with synthetic audio, intended for engineering only; voice/model rights subject to intended use"},
        "source_audit": "docs/ELECTRONICS_MANUFACTURING_LICENSE_AUDIT.md",
    }
    descriptions = {
        "text": "Internal reference and exercise dataset. Requires source-family isolation and expert adjudication.",
        "vision": "Four published optical sources, four tasks. Source annotations present; plant SPI/AXI and expert sign-off pending.",
        "asr": "Unassigned public Mandarin and synthetic domain candidates. No signed field speech and no locked gold.",
    }
    card = {"version": VERSION, "purpose": "internal engineering", "limitations": descriptions,
            "dataset_policy": "Preserve provenance and all originals. Confirm project-level approval for the specific training and distribution use."}
    for filename, payload in (("dataset-manifest.json", manifest), ("dataset-card.json", card),
                              ("dataset-license-inventory.json", license_summary), ("data-quality.json", result)):
        (out / filename).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return {"version": VERSION, "text": result["text"]["candidate_splits"], "vision": result["vision"]["candidate_splits"],
            "asr_unassigned": result["asr"]["unassigned_audio"], "eligible_for_training": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=PROJECT)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(write_result(args.project.resolve(), args.out), ensure_ascii=False, indent=2))
