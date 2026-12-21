"""Build the private runtime from a public source checkout and three verified inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil

ROOT = Path(__file__).resolve().parents[1]
PART = 12 * 1024 * 1024
MANIFEST = Path("scripts/sealed_models.json")
PUBLIC_README_SHA256 = "6138296f61503e7485c32d96564086c701951233f5935e94e405156b630a2786"


def section(text, name):
    start, end = (f"<!-- gongtu-{name}-{side} -->" for side in ("begin", "end"))
    if text.count(start) != 1 or text.count(end) != 1:
        raise ValueError(f"README 章节标记缺失或重复：{name}")
    body, found, _ = text.split(start, 1)[1].partition(end)
    if not found or not body.strip():
        raise ValueError(f"README 章节为空或顺序错误：{name}")
    return start + body + end + "\n"


def public_readme(source):
    """Only an explicitly reviewed section may leave the local development record."""
    block = section(source, "public")
    if hashlib.sha256(block.encode()).hexdigest() != PUBLIC_README_SHA256:
        raise ValueError("README 公开章节摘要不符，请先复核内容与分发范围")
    return "# 工途智答 · 多模态电子制造工艺与设备智能决策平台\n\n" + block


def customer_readme(source, repo_url=None):
    block = section(public_readme(source), "customer")
    manual = "\n".join(block.splitlines()[1:-1]).strip()
    if repo_url is not None:
        if not re.fullmatch(r"https://gitee\.com/[A-Za-z0-9_][A-Za-z0-9_-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*\.git", repo_url):
            raise ValueError("请提供不含凭据、参数或片段的 Gitee HTTPS 克隆地址")
        if manual.count('"$CUSTOMER_REPO_URL"') != 1:
            raise ValueError("客户说明中缺少唯一的克隆地址占位符")
        manual = manual.replace('"$CUSTOMER_REPO_URL"', repo_url)
    return re.sub(r"(?m)^#(?=#+ )", "", manual) + "\n"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def sources():
    yield Path("README.md")
    yield Path("LICENSE")
    for folder, pattern in (("gongtu", "**/*.py"), ("frontend", "*")):
        for path in sorted((ROOT / folder).glob(pattern)):
            if folder == "frontend" and path.suffix not in {".html", ".js", ".css", ".svg", ".csv"}:
                continue
            yield path.relative_to(ROOT)
    for name in ("demo-equipment-rules", "model-pins", "process-guide", "qa-topics"):
        yield Path("platform") / (name + ".json")
    for name in ("sealed_gateway", "sealed_worker", "verify_sealed_models"):
        yield Path("scripts") / (name + ".py")
    yield MANIFEST
    for name in ("start.py", "requirements/web.txt", "requirements/text.txt",
                 "requirements/speech.txt", "requirements/tts.txt"):
        yield Path("delivery") / name


def put_adapter(source, target, expected, portable):
    if source.is_symlink() or not source.is_file() or digest(source) != expected:
        raise ValueError(f"封板来源校验失败 {source.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix == ".safetensors":
        with source.open("rb") as stream:
            index = 0
            while data := stream.read(PART):
                index += 1
                target.with_name(f"{target.name}.part{index:03}").write_bytes(data)
        return expected
    if portable:
        config = json.loads(source.read_text())
        config["base_model_name_or_path"] = "models/Qwen3-VL-8B-Instruct"
        target.write_text(json.dumps(config, indent=2, sort_keys=True) + "\n")
    else:
        shutil.copyfile(source, target)
    return digest(target)


def build(out, inputs, *, repo_url=None):
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    origin = {}
    for item in sources():
        source = ROOT / item
        if source.resolve() != source or not source.is_file():
            raise ValueError(str(item))
        name = item.relative_to("delivery") if item.parts[0] == "delivery" else item
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if item == Path("README.md"):
            raw = source.read_bytes()
            target.write_text(customer_readme(raw.decode("utf-8"), repo_url), encoding="utf-8")
            origin[str(item)] = hashlib.sha256(raw).hexdigest()
        else:
            shutil.copyfile(source, target)
            origin[str(item)] = digest(source)
    pins = json.loads((out / MANIFEST).read_text())
    for name, expected in pins.items():
        role, relative = name.split("/", 1)
        if role in inputs:
            pins[name] = put_adapter(inputs[role] / relative, out / "adapters" / name, expected,
                                     role != "v13" and relative == "adapter_config.json")
    (out / MANIFEST).write_text(json.dumps(pins, sort_keys=True, indent=2) + "\n")
    runtime = out / "gongtu/sealed_runtime.py"
    code = runtime.read_text()
    before, after = origin[str(MANIFEST)], digest(out / MANIFEST)
    if code.count(before) != 1:
        raise ValueError("应用与原始清单不匹配")
    runtime.write_text(code.replace(before, after))
    (out / "VERSION.json").write_text(json.dumps({
        "edition": "Gongtu electronics 0.9.0 / v13 + v7 + v8",
        "model_manifest_sha256": after, "source_files_sha256": origin,
    }, indent=2, sort_keys=True) + "\n")
    (out / ".gitignore").write_text(
        "/.runtime/\n/.venvs/\n/models/\n.env*\n__pycache__/\n*.sqlite3*\n.DS_Store\n*.pem\n")
    (out / ".gitattributes").write_text("* -text\n*.part* binary\n")
    rows = [f"{digest(p)}  {p.relative_to(out)}\n" for p in sorted(out.rglob("*")) if p.is_file()]
    (out / "SHA256SUMS").write_text("".join(rows))
    print(len(rows), "files + SHA256SUMS", after)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("output", "v13", "primary", "auxiliary"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--customer-repo-url", help="仅在私有交付说明中填写无凭据的 HTTPS 克隆地址")
    args = vars(parser.parse_args())
    out, url = args.pop("output"), args.pop("customer_repo_url")
    build(out, args, repo_url=url)
