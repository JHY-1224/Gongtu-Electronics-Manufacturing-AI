"""Assemble a clean source candidate from the explicit public file list."""

import argparse
import shutil
from pathlib import Path

from .build_customer import public_readme
from .gongtu_readiness.model_files import OFFICIAL, PROJECT, digest


def export(target, license_file):
    source_paths = sorted(
        [path.relative_to(PROJECT) for path in (PROJECT / "gongtu").rglob("*.py")] +
        [path.relative_to(PROJECT) for path in (PROJECT / "frontend").iterdir()
         if path.suffix in {".js", ".html", ".css", ".csv"}] +
        [path.relative_to(PROJECT) for path in (PROJECT / "platform").glob("*.json")] +
        # The PCBA review suite stays with its Mac-only review tools and signed evidence.
        [path.relative_to(PROJECT) for path in (PROJECT / "tests").glob("test_*.py")
         if path.name != "test_pcba_review.py"] +
        [Path("scripts/gongtu_readiness") / f"{name}.py" for name in (
            "__init__", "candidate_preflight", "data_audit", "dry_run", "evaluation", "model_files", "train_lora",
            "route_audit", "cloud_probe",
        )] +
        [Path("scripts") / f"{name}.py" for name in (
            "export_release", "factory_shift", "simulate_factory_shift", "fetch_local_models", "generate_demo_sources", "import_decision_knowledge_drafts",
            "verify_demo_integration", "verify_gongtu_051", "verify_gongtu_052", "verify_gongtu_060_browser", "verify_gongtu_070",
        )] +
        [Path("delivery") / name for name in (
            "start.py", "requirements/web.txt", "requirements/text.txt",
            "requirements/speech.txt", "requirements/tts.txt",
        )] +
        [Path("scripts/build_customer.py"), OFFICIAL, Path("requirements.txt"), Path("requirements.lock.txt"),
         Path("scripts/sealed_models.json"), Path("scripts/sealed_gateway.py"), Path("scripts/sealed_worker.py"),
         Path("scripts/verify_sealed_models.py"), Path("scripts/verify_text_v13.py"),
         Path("frontend/chat-icon.svg"), Path("frontend/task-empty.svg"), Path("scripts/verify_chat_switch.cjs"),
         Path("scripts/text_v14_eval.py"), Path("scripts/text_v14_train.py"), Path("scripts/verify_text_v14.py")] +
        [Path("docs") / version / name for version in ("text-qa-v13", "text-qa-v14")
         for name in ("manifest.json", "metrics.json", "review-index.tsv", "text-config.json")],
    )
    for rel in [*source_paths, Path("README.md")]:
        source = PROJECT / rel
        if source.resolve() != source or not source.is_file():
            raise ValueError(f"公开清单包含非普通在库文件：{rel}")
    if license_file and (not license_file.is_file() or not license_file.read_text(encoding="utf-8").strip()):
        raise ValueError("源码许可证须是已经确认的非空文件")
    manual = public_readme((PROJECT / "README.md").read_text(encoding="utf-8"))
    target.mkdir()
    (target / "README.md").write_text(manual, encoding="utf-8")
    for rel in source_paths:
        destination = target / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PROJECT / rel, destination)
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
