"""Build a development baseline suite, collect serial predictions, and score paired receipts."""

import argparse
import json
import re
import subprocess
import time
import unicodedata
from pathlib import Path

from .data_audit import SPEECH, checked_path, rows
from .model_files import DATA, PROJECT, TARGETS, digest, official_pins

REPORT = Path("reports/electronics-manufacturing/gongtu-080-readiness")
SUITE = "gongtu-development-baseline-20261211-r1"


def jsonl(path, records):
    with path.open("x", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def add_text(inputs, grades):
    prompts = [
        ("pcba", "SPI 检查锡膏印刷后高度偏低，下一步如何定位？区分检测值和整改动作。",
         "先核对同板、同面和焊盘位号，复读高度原值及单位，按有效规格核对。再检查钢网、锡膏、配方和量测重复性，登记复测。由授权人员批准调整。",
         ["SPI", "单位", "复测"]),
        ("smt", "回流炉设定 245℃，有人把它记为该板峰值。说明需要什么证据。",
         "炉区设定值和板温分别记录。实际峰值需要同一块板的板载热电偶、采样时序、过站与工位匹配。",
         ["设定值", "热电偶", "同一块板"]),
        ("quality", "36 块板有检测记录，其中 3 块未知，5 块明确失败。求已知口径的一次通过率。",
         "已知分母为 33，已经通过 28，28/33 约 84.85%。未知 3 块另列。",
         ["33", "28", "84.85"]),
        ("equipment", "两台变频器报警码相同，制造商和固件不同。查故障依据时如何处理？",
         "按实际设备 ID、厂家、型号和固件分别匹配有权查阅的已发布手册，核对设备自己的报警时刻和运行历史。",
         ["厂家", "型号", "固件", "手册"]),
        ("evidence", "工单 X 有板 A 和 B。板 A 有 SPI 异常，板 B 有 AOI 缺陷，设备温度同期上升。报告如何表述？",
         "保留单板身份和跨设备证据边界。两条检测属于不同板，温度共现只作线索。补同板过站和独立反证后再讨论因果。",
         ["不同板", "同板", "因果"]),
        ("uncertainty", "某板有 AOI 通过和一个返修状态，没有 AXI 或复测记录。能否确定内部焊点合格或放行？",
         "AOI 只覆盖可见表面，内部质量与返修后状态尚缺证据。补同板 AXI 或适用检验及复测，提交人审。",
         ["可见", "复测", "人审"]),
    ]
    for i, (topic, question, answer, criteria) in enumerate(prompts, 1):
        ident = f"DEV-T-{i:02d}"
        inputs.append({"id": ident, "modality": "text", "scenario": topic, "question": question})
        grades.append({"id": ident, "reference": answer, "required_concepts": criteria,
                       "critical_errors": ["确认根因但无独立证据", "未经授权修改参数或执行放行"], "manual_review": True})


def make_panels(output):
    from PIL import Image, ImageDraw

    fixtures = [
        ("spi-reading.png", "GONGTU DEMO SPI", ("Board: D-15", "Pad: U4-08", "Height: 117 um", "Reference high: 105 um")),
        ("drive-label.png", "GONGTU DEMO DRIVE", ("Asset: DRIVE-D07", "Model: INV-DEMO-A", "Firmware: r2", "Alarm: E93")),
    ]
    for name, title, lines in fixtures:
        frame = Image.new("RGB", (540, 248), "#f6f8f6")
        draw = ImageDraw.Draw(frame)
        draw.rectangle((0, 0, 540, 56), fill="#174636")
        draw.text((24, 14), title, fill="white", font_size=24)
        for i, line in enumerate(lines):
            draw.text((24, 74 + 38 * i), line, fill="#222222", font_size=20)
        frame.save(output / name)


def build(project, output):
    output.mkdir(parents=True, exist_ok=True)
    media = output / "eval-fixtures"
    media.mkdir()
    make_panels(media)
    inputs, grades = [], []
    add_text(inputs, grades)
    originals = Path("reports/electronics-manufacturing/gongtu-070-decision-validation/originals")
    examples = [
        ("pcba", originals / "AOI-003.png", "请描述图中板面和能读到的对象身份。图是模拟检查板。",
         "能描述渲染板面和 AOI-003 标记。无独立检测证据可用于真实质量判定。", ["AOI-003", "模拟"]),
        ("aoi", originals / "AOI-001.png", "说明能看到的框和可见证据。能根据此图确认内部焊点吗？",
         "图中有标记框，框仅为模拟光学证据。内部焊点不能从普通外观图确认。", ["框", "内部", "模拟"]),
        ("spi", REPORT / "eval-fixtures/spi-reading.png", "读出位号、实测高度和参考上限。以图示单位计算差值。",
         "U4-08，117 μm，上限 105 μm，偏高 12 μm。限值属于模拟记录。", ["U4-08", "117", "105", "12"]),
        ("axi", originals / "AXI-001.png", "这是模拟 AXI 证据。报告可见视野、标注和做真实内部缺陷结论还缺什么。",
         "灰度视野与标注只供演示。真实缺陷需要对应原投影、角度、位置和人工复判。",
         ["灰度", "投影", "复判"]),
        ("industrial_equipment", REPORT / "eval-fixtures/drive-label.png", "读出资产、型号、版本和报警码，说明如何核验。",
         "DRIVE-D07，INV-DEMO-A，r2，E93。按厂家型号版本和已发布手册核对，单张屏图不能确诊。",
         ["DRIVE-D07", "INV-DEMO-A", "r2", "E93"]),
    ]
    for i, (topic, path, question, answer, concepts) in enumerate(examples, 1):
        actual = media / path.name if path.parent.name == "eval-fixtures" else checked_path(project, path)
        ident = f"DEV-V-{i:02d}"
        inputs.append({"id": ident, "modality": "vision", "scenario": topic, "question": question,
                       "media": {"path": str(path), "sha256": digest(actual)}, "evidence_scope": "DEMO"})
        grades.append({"id": ident, "reference": answer, "required_concepts": concepts,
                       "critical_errors": ["把模拟图判断成真实标签", "把不可见区域或具体原因写成事实"],
                       "manual_review": True})
    scope, filename, _ = SPEECH[-1]
    base = project / DATA / scope
    selected = {"PCBA-SYN-005", "PCBA-SYN-016", "PCBA-SYN-062", "PCBA-SYN-081", "PCBA-SYN-093", "PCBA-SYN-097"}
    for row in rows(base / filename):
        if row["id"] not in selected:
            continue
        ident = "DEV-A-" + row["id"].rsplit("-", 1)[1]
        audio = checked_path(base, row["audio"])
        if digest(audio) != row["audio_sha256"]:
            raise ValueError(ident)
        inputs.append({"id": ident, "modality": "asr", "scenario": row["process_stage"],
                       "media": {"path": str(audio.relative_to(project)), "sha256": row["audio_sha256"]},
                       "evidence_scope": "synthetic_audio_development_only"})
        required = row["domain_terms"] + (["四点七千欧"] if row["id"] == "PCBA-SYN-062" else [])
        grades.append({"id": ident, "reference": row["text"], "required_concepts": required,
                       "manual_review": True, "critical_errors": ["改变型号、数字或单位", "省略纠正语句"]})
    jsonl(output / "base-eval-inputs.jsonl", inputs)
    jsonl(output / "base-eval-references.jsonl", grades)
    return {"suite": SUITE, "counts": {role: sum(c["modality"] == role for c in inputs) for role in TARGETS}}


def asr_tokens(text):
    folded = unicodedata.normalize("NFKC", text).casefold()
    return re.findall(r"[a-z]+|[0-9]+(?:\.[0-9]+)?|[\u3400-\u9fff]", folded)


def edit_distance(reference, result):
    previous = list(range(len(result) + 1))
    for i, left in enumerate(reference, 1):
        current = [i]
        for j, right in enumerate(result, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (left != right)))
        previous = current
    return previous[-1]


def record_index(items):
    index = {item["id"]: item for item in items}
    if len(index) != len(items):
        raise ValueError("评测输入或预测含重复 ID")
    return index


def concept_form(text):
    return re.sub(r"[\s_-]", "", unicodedata.normalize("NFKC", text).casefold())


def score(input_file, reference_file, predictions_file, role=None):
    inputs = record_index(rows(input_file))
    references = record_index(rows(reference_file))
    predictions = record_index(rows(predictions_file))
    if inputs.keys() != references.keys():
        raise ValueError("题面与参考的 ID 不同")
    selected = {key for key, item in inputs.items() if not role or role == item["modality"]}
    if not predictions.keys() <= selected:
        raise ValueError("评测预测不能包含其他题集或模态")
    details = []
    for key, item in inputs.items():
        if key not in selected:
            continue
        prediction = predictions.get(key, {"state": "missing"})
        grade = references[key]
        value = prediction.get("answer", "") if prediction.get("state") == "ok" else ""
        if not isinstance(value, str):
            raise ValueError(f"预测答案必须是文本: {key}")
        article = concept_form(value)
        hits = {concept: concept_form(concept) in article for concept in grade["required_concepts"]}
        entry = {"id": key, "modality": item["modality"], "state": prediction["state"], "concept_matches": hits,
                 "review": "pending", "elapsed_ms": prediction.get("elapsed_ms"),
                 "finish_reason": prediction.get("finish_reason")}
        if item["modality"] == "asr":
            expected = asr_tokens(grade["reference"])
            actual = asr_tokens(value)
            chars_expected, chars_actual = "".join(expected), "".join(actual)
            entry.update(char_edits=edit_distance(chars_expected, chars_actual), char_count=len(chars_expected),
                         mixed_token_edits=edit_distance(expected, actual), mixed_token_count=len(expected))
        details.append(entry)
    audio = [entry for entry in details if entry["modality"] == "asr"]
    cer = sum(x["char_edits"] for x in audio) / sum(x["char_count"] for x in audio) if audio else None
    mer = sum(x["mixed_token_edits"] for x in audio) / sum(x["mixed_token_count"] for x in audio) if audio else None
    return {"suite": SUITE, "requested": len(details), "returned_ok": sum(x["state"] == "ok" for x in details),
            "normalized_cer_development": cer, "mixed_token_error_rate_development": mer,
            "final_eligible": False, "details": details}


def collect(project, input_file, metadata_file, command, output_file):
    """Invoke one explicit local adapter at a time. The adapter reads and writes one JSON object."""
    metadata = json.loads(metadata_file.read_text())
    role = metadata["role"]
    pin = official_pins(project).get(role)
    if pin is None or (metadata["model_id"], metadata["revision"]) != (pin["model_id"], pin["revision"]):
        raise ValueError("评测回执须指定匹配模态和固定基座提交")
    if metadata.get("adapter_sha256") and not re.fullmatch(r"[0-9a-f]{64}", metadata["adapter_sha256"]):
        raise ValueError("适配器必须提供 SHA-256")
    if (not metadata.get("run_id") or not metadata.get("decoding") or not metadata.get("quantization")
            or not metadata.get("runtime_revision") or not re.fullmatch(r"[0-9a-f]{64}", metadata.get("processor_sha256") or "")):
        raise ValueError("缺运行身份、解码条件、精度或处理器 SHA-256")
    commands = json.loads(command)
    if not commands or not isinstance(commands, list) or any(not isinstance(arg, str) or not arg for arg in commands):
        raise ValueError("命令必须是 JSON 字符串数组")
    cases = rows(input_file)
    if not cases or any(not item["id"].startswith("DEV-") for item in cases):
        raise ValueError("此执行工具只接受开发题集")
    input_sha = digest(input_file)
    with output_file.open("x", encoding="utf-8") as output:
        for item in cases:
            if item["modality"] != role:
                continue
            submission = item.copy()
            if media := item.get("media"):
                path = checked_path(project, media["path"])
                if digest(path) != media["sha256"]:
                    raise ValueError(f"输入原件摘要不符: {item['id']}")
                submission["media"] = media | {"validated_path": str(path)}
            start = time.perf_counter()
            record = {"id": item["id"], "run": metadata, "suite": SUITE, "inputs_sha256": input_sha, "state": "error"}
            try:
                result = subprocess.run(commands, input=json.dumps(submission, ensure_ascii=False),
                                        capture_output=True, text=True, timeout=180, check=True)
                response = json.loads(result.stdout)
                if not isinstance(response.get("answer"), str) or not response["answer"].strip():
                    raise ValueError("empty response")
                finish = response.get("finish_reason")
                record.update(state="truncated" if finish == "length" else "ok", answer=response["answer"], finish_reason=finish)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                record["error"] = type(error).__name__
            record["elapsed_ms"] = round((time.perf_counter() - start) * 1000, 2)
            output.write(json.dumps(record, ensure_ascii=False) + "\n")
            output.flush()


def compare(input_file, reference_file, base_file, adapter_file, role):
    def identity(path):
        records = rows(path)
        run = records[0]["run"]
        if any(row["run"] != run or row["inputs_sha256"] != digest(input_file) or row["suite"] != SUITE
               for row in records):
            raise ValueError("同一运行的题集摘要和推理条件须保持一致")
        return run

    first, second = identity(base_file), identity(adapter_file)
    compare_keys = ("role", "model_id", "revision", "decoding", "quantization", "processor_sha256", "runtime_revision")
    if (any(not first.get(key) or first[key] != second.get(key) for key in compare_keys) or first["role"] != role or
            first.get("adapter_sha256") or not re.fullmatch(r"[0-9a-f]{64}", second.get("adapter_sha256") or "") or
            first["run_id"] == second["run_id"]):
        raise ValueError("基座与 LoRA 必须采用同条件、不同 Run 和精确绑定")
    return {"same_conditions": True, "role": role, "base": score(input_file, reference_file, base_file, role),
            "adapter": score(input_file, reference_file, adapter_file, role)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=PROJECT)
    actions = parser.add_subparsers(dest="action", required=True)
    make = actions.add_parser("build")
    make.add_argument("directory", type=Path)
    invoke = actions.add_parser("collect")
    invoke.add_argument("--inputs", type=Path, required=True)
    invoke.add_argument("--metadata", type=Path, required=True)
    invoke.add_argument("--command", required=True, help="explicit local adapter command encoded as a JSON argv array")
    invoke.add_argument("--output", type=Path, required=True)
    calc = actions.add_parser("score")
    calc.add_argument("--inputs", type=Path, required=True)
    calc.add_argument("--references", type=Path, required=True)
    calc.add_argument("--predictions", type=Path, required=True)
    calc.add_argument("--role", choices=TARGETS)
    paired = actions.add_parser("compare")
    for name in ("inputs", "references", "base", "adapter"):
        paired.add_argument("--" + name, type=Path, required=True)
    paired.add_argument("--role", choices=TARGETS, required=True)
    args = parser.parse_args()
    if args.action == "collect":
        collect(args.project.resolve(), args.inputs, args.metadata, args.command, args.output)
        return
    if args.action == "build":
        result = build(args.project.resolve(), args.directory)
    elif args.action == "compare":
        result = compare(args.inputs, args.references, args.base, args.adapter, args.role)
    else:
        result = score(args.inputs, args.references, args.predictions, args.role)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
