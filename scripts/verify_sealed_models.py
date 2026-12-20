"""Check the frozen inference bundle without importing model packages."""
import hashlib
import json
import sys
from pathlib import Path

MANIFEST = Path(__file__).with_name("sealed_models.json")


def verify(root):
    pins = json.loads(MANIFEST.read_text())
    for name, expected in pins.items():
        path = root / name
        with path.open("rb") as stream:
            if expected.startswith("git:"):
                data = stream.read()
                digest = "git:" + hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
            else:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != expected:
            raise ValueError(f"封板文件校验失败 {name}")
    for directory in ("text", "vision", "v13/adapter", "primary", "auxiliary", "asr", "tts"):
        folder = root / directory
        weights = {f"{directory}/{file.relative_to(folder)}" for file in folder.rglob("*.safetensors")}
        if not weights or weights != {p for p in pins if p.startswith(directory + "/") and p.endswith(".safetensors")}:
            raise ValueError(f"权重分片不匹配 {directory}")
        for pattern in ("*.bin", "*.py", "*.json", "*.jinja"):
            for file in folder.rglob(pattern):
                if f"{directory}/{file.relative_to(folder)}" not in pins:
                    raise ValueError(f"意外的配置或代码 {directory}/{file.name}")
    return hashlib.sha256(MANIFEST.read_bytes()).hexdigest()


if __name__ == "__main__":
    print(verify(Path(sys.argv[1])))
