"""Assemble a clean source candidate from the explicit public file list."""

import argparse
import re
import shutil
from pathlib import Path

from .gongtu_readiness.model_files import OFFICIAL, PROJECT, digest


def export(target, license_file):
    source_paths = sorted(
        [path.relative_to(PROJECT) for path in (PROJECT / "gongtu").rglob("*.py")] +
        [path.relative_to(PROJECT) for path in (PROJECT / "frontend").iterdir()
         if path.suffix in {".js", ".html", ".css", ".csv"}] +
        [path.relative_to(PROJECT) for path in (PROJECT / "platform").glob("*.json")] +
        [path.relative_to(PROJECT) for path in (PROJECT / "tests").glob("test_*.py")] +
        [Path("scripts/gongtu_readiness") / f"{name}.py" for name in (
            "__init__", "candidate_preflight", "data_audit", "dry_run", "evaluation", "model_files", "train_lora",
            "route_audit", "cloud_probe",
        )] +
        [Path("scripts") / f"{name}.py" for name in (
            "export_release", "factory_shift", "simulate_factory_shift", "fetch_local_models", "generate_demo_sources", "import_decision_knowledge_drafts",
            "verify_demo_integration", "verify_gongtu_051", "verify_gongtu_052", "verify_gongtu_060_browser", "verify_gongtu_070",
        )] +
        [Path("delivery") / name for name in (
            "README.md", "start.py", "requirements/web.txt", "requirements/text.txt",
            "requirements/speech.txt", "requirements/tts.txt",
        )] +
        [Path("scripts/build_customer.py"), OFFICIAL, Path("requirements.txt"), Path("requirements.lock.txt"), Path("docs/GONGTU_PUBLIC_QUICKSTART.md"),
         Path("scripts/sealed_models.json"), Path("scripts/sealed_gateway.py"), Path("scripts/sealed_worker.py"),
         Path("scripts/verify_sealed_models.py"), Path("docs/GONGTU_SEALED_SERVICE.md"),
         Path("frontend/chat-icon.svg"), Path("frontend/task-empty.svg"), Path("scripts/verify_chat_switch.cjs"), Path("docs/GONGTU_DUAL_UI.md"),
         Path("docs/GONGTU_FACTORY_SHIFT_INTAKE.md"), Path("scripts/verify_text_v13.py")] +
        [Path("docs/GONGTU_090_AUDIO_EXECUTION_PLAN.md"), Path("docs/vision-development-closeout/README.md"),
         Path("scripts/text_v14_eval.py"), Path("scripts/text_v14_train.py"), Path("scripts/verify_text_v14.py")] +
        [Path("docs/text-qa-v14") / name for name in (
            "README.md", "RESULTS.md", "manifest.json", "metrics.json", "review-index.tsv", "text-config.json",
        )] +
        [Path("docs/text-qa-v13") / name for name in (
            "README.md", "manifest.json", "review-index.tsv", "text-config.json", "metrics.json",
        )],
    )
    for rel in source_paths:
        source = PROJECT / rel
        if source.resolve() != source or not source.is_file():
            raise ValueError(f"公开清单包含非普通在库文件：{rel}")
    if license_file and (not license_file.is_file() or not license_file.read_text(encoding="utf-8").strip()):
        raise ValueError("源码许可证须是已经确认的非空文件")
    target.mkdir()
    for rel in source_paths:
        destination = target / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        if rel == Path("delivery/README.md"):
            manual = (PROJECT / rel).read_text(encoding="utf-8")
            manual = re.sub(r"(?m)^git clone https://gitee[.]com/[^\s]+$",
                            'git clone "$CUSTOMER_REPO_URL" Gongtu-Electronics-Manufacturing-AI', manual)
            destination.write_text(manual, encoding="utf-8")
        else:
            shutil.copyfile(PROJECT / rel, destination)
    shutil.copyfile(target / "docs/GONGTU_PUBLIC_QUICKSTART.md", target / "README.md")
    if license_file:
        shutil.copyfile(license_file, target / "LICENSE")
    (target / ".gitignore").write_text(
        ".venv/\n.runtime/\n__pycache__/\n.pytest_cache/\n.DS_Store\n.env*\n"
        "*.sqlite3*\n*.safetensors\n*.safetensors.part*\n/adapters/\n/.venvs/\n*.pem\ntrainer-inputs/\nlocked-test/\nscorecards/\n"
        "/data/*\n!/data/electronics-manufacturing/\n/data/electronics-manufacturing/*\n"
        "!/data/electronics-manufacturing/manifests/\n/data/electronics-manufacturing/manifests/*\n"
        "!/data/electronics-manufacturing/manifests/model_revisions.json\n", encoding="utf-8",
    )
    files = sorted(path for path in target.rglob("*") if path.is_file())
    (target / "SHA256SUMS").write_text("".join(f"{digest(path)}  {path.relative_to(target).as_posix()}\n" for path in files))
    return len(files)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--license-file", type=Path)
    args = parser.parse_args()
    print(f"{export(args.output.resolve(), args.license_file)} source files checked and sealed")
