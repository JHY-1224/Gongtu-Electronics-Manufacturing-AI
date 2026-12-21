"""Run the customer edition from a normal checkout on a single Linux GPU host."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
import venv

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / ".runtime"
WEIGHTS = RUNTIME / "weights"
BASE = Path(os.environ.get("GONGTU_BASE_DIR", ROOT / "models")).expanduser().resolve()
OFFICIAL = {
    "text": ("Qwen/Qwen3.5-9B", "c202236235762e1c871ad0ccb60c8ee5ba337b9a"),
    "vision": ("Qwen/Qwen3-VL-8B-Instruct", "0c351dd01ed87e9c1b53cbc748cba10e6187ff3b"),
    "asr": ("Qwen/Qwen3-ASR-1.7B", "7278e1e70fe206f11671096ffdd38061171dd6e5"),
    "tts": ("Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice", "0c0e3051f131929182e2c023b9537f8b1c68adfe"),
}
ROLES = ("web", "text", "speech", "tts")


def python(role):
    return Path(os.environ.get("GONGTU_" + role.upper() + "_PYTHON",
                              ROOT / ".venvs" / role / "bin/python")).absolute()


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_files():
    rows = (ROOT / "SHA256SUMS").read_text().splitlines()
    if not rows or not any(row.endswith("  start.py") for row in rows):
        raise SystemExit("交付清单不完整")
    for row in rows:
        expected, name = row.split("  ", 1)
        path = ROOT / name
        if path.resolve() != path or not path.is_relative_to(ROOT) or not path.is_file() or sha(path) != expected:
            raise SystemExit("文件缺少或损坏，请重新获取完整交付包：" + name)
    print("应用文件和随包附件校验通过", flush=True)


def materialize():
    """Join checked adapter parts without changing any files in the checkout."""
    pins = json.loads((ROOT / "scripts/sealed_models.json").read_text())
    WEIGHTS.mkdir(parents=True, exist_ok=True)
    for name, digest in pins.items():
        if name.split("/")[0] in OFFICIAL:
            continue
        destination = WEIGHTS / name
        if not destination.resolve().is_relative_to(WEIGHTS.resolve()):
            raise SystemExit("运行目录存在意外链接")
        if destination.is_file():
            if sha(destination) != digest:
                raise SystemExit("已有附件不匹配，保留原件，请换用干净目录：" + name)
            continue
        source = ROOT / "adapters" / name
        files = sorted(source.parent.glob(source.name + ".part*")) if name.endswith(".safetensors") else [source]
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent) as scratch:
            tmp = Path(scratch) / "data"
            with tmp.open("xb") as out:
                for item in files:
                    with item.open("rb") as stream:
                        shutil.copyfileobj(stream, out)
            if sha(tmp) != digest:
                raise SystemExit("适配器校验失败：" + name)
            tmp.rename(destination)
    print("已还原并核验三份 LoRA、已审示例和推理文件", flush=True)


def bases():
    for name in OFFICIAL:
        path = BASE / name
        if not path.is_dir():
            raise SystemExit(f"缺少固定版本的 {name}，请运行 python3.12 start.py download 或完整放置到 {path}")
        link = WEIGHTS / name
        if link.is_symlink() and link.resolve() == path.resolve():
            continue
        if link.exists() or link.is_symlink():
            raise SystemExit(f"已有模型位置不一致，请核对 {link}")
        link.symlink_to(path, target_is_directory=True)


def fetch():
    from huggingface_hub import hf_hub_download
    pins = json.loads((ROOT / "scripts/sealed_models.json").read_text())
    for key, (repo, revision) in OFFICIAL.items():
        directory = BASE / key
        directory.mkdir(parents=True, exist_ok=True)
        for name in pins:
            if not name.startswith(key + "/"):
                continue
            filename = name.split("/", 1)[1]
            target = directory / filename
            if target.is_file():
                continue
            cached = hf_hub_download(repo_id=repo, revision=revision, filename=filename, token=False)
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
                tmp = Path(scratch) / "asset"
                shutil.copyfile(cached, tmp)
                tmp.rename(target)
    bases()
    subprocess.run([sys.executable, "-B", "scripts/verify_sealed_models.py", WEIGHTS], check=True)


def install():
    for role in ROLES:
        directory = ROOT / ".venvs" / role
        if python(role) != directory / "bin/python":
            raise SystemExit("install 只写入交付目录自带的独立虚拟环境，请取消外部解释器配置。")
        if not directory.exists():
            venv.EnvBuilder(with_pip=True).create(directory)
        pip = [python(role), "-m", "pip"]
        if role != "web":
            packages = ["torch==2.8.0+cu128", "torchvision==0.23.0+cu128"]
            if role == "tts":
                packages.append("torchaudio==2.8.0+cu128")
            subprocess.run([*pip, "install", "--index-url", "https://download.pytorch.org/whl/cu128", *packages],
                           check=True)
        subprocess.run([*pip, "install", "-r", f"requirements/{role}.txt"], check=True)
        subprocess.run([*pip, "check"], check=True)


def check_env(*, web_only=False):
    for role in (("web",) if web_only else ROLES):
        if not python(role).is_file():
            raise SystemExit("解释器未准备，请先执行 install 或设置对应环境变量：" + role)
        result = subprocess.run([python(role), "-B", "-c", """
import importlib.metadata as m, sys
if sys.version_info[:2] != (3,12):
    sys.exit("需要 Python 3.12")
role = sys.argv[1]
for entry in sys.argv[2:]:
    name, version = entry.split("==")
    try:
        actual = m.version(name)
    except m.PackageNotFoundError:
        sys.exit(f"{role} 环境缺少 {entry}，请按 requirements/{role}.txt 补装依赖")
    if name == "torchaudio" and actual in {"2.8.0", "2.8.0+cu128"}:
        continue
    if actual != version:
        sys.exit(f"{role} 环境需要 {entry}，当前版本 {actual}")
if role == "web":
    import numpy as np
    from scipy.stats import shapiro
    peak = np.abs(np.fft.rfft([0., 1., 0., -1.])).argmax()
    if peak != 1 or not np.isfinite(shapiro([1., 2., 3., 4.]).pvalue):
        sys.exit("Web 频谱或正态性计算异常")
    print("Web 依赖版本、NumPy 频谱和 SciPy 正态性检查通过")
""", role, *(ROOT / "requirements" / (role + ".txt")).read_text().splitlines(),
                        *([] if role == "web" else ["torch==2.8.0+cu128", "torchvision==0.23.0+cu128"]),
                        *(["torchaudio==2.8.0+cu128"] if role == "tts" else [])])
        if result.returncode:
            raise SystemExit(f"{role} 环境检查失败，请核对解释器和依赖清单")
    if not web_only:
        subprocess.run([python("text"), "-B", "-c", "import torch,sys; sys.exit(0 if torch.cuda.is_available() and torch.cuda.is_bf16_supported() else '需要支持 BF16 的 CUDA GPU')"], check=True)


def serve(port, gateway_port):
    if port == gateway_port or not all(1024 <= p <= 65535 for p in (port, gateway_port)):
        raise SystemExit("请配置两个不同的非特权端口")
    children = []
    def terminate(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, terminate)
    with tempfile.TemporaryDirectory(dir=RUNTIME) as temp:
        token = secrets.token_hex(32)
        path = Path(temp) / "session"
        path.write_text(token)
        common = dict(GONGTU_INFERENCE_TOKEN_FILE=str(path), GONGTU_INFERENCE_PORT=str(gateway_port))
        env = {k: os.environ[k] for k in ("HOME","PATH","LANG","LD_LIBRARY_PATH","CUDA_VISIBLE_DEVICES","TMPDIR")
               if k in os.environ}
        env.update(common, GONGTU_GATEWAY_PORT=str(gateway_port), GONGTU_BUNDLE=str(WEIGHTS),
                   GONGTU_VISION_PYTHON=str(python("text")))
        for role in ROLES:
            env["GONGTU_" + role.upper() + "_PYTHON"] = str(python(role))
        try:
            gateway = subprocess.Popen([python("web"), "-B", "-m", "scripts.sealed_gateway"], env=env)
            children.append(gateway)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            request = urllib.request.Request(f"http://127.0.0.1:{gateway_port}/status",
                                             headers={"Authorization": "Bearer " + token})
            deadline = time.monotonic() + 900
            while gateway.poll() is None and time.monotonic() < deadline:
                try:
                    with opener.open(request, timeout=2) as response:
                        release = json.load(response)["release"]
                    if not hmac.compare_digest(release, sha(ROOT / "scripts/sealed_models.json")):
                        raise SystemExit("网关版本不匹配")
                    break
                except urllib.error.HTTPError:
                    raise SystemExit("端口被其他服务占用，请改用 --gateway-port") from None
                except OSError:
                    time.sleep(1)
            else:
                raise SystemExit("网关启动失败或权重校验超时，请检查上方输出。")
            web = subprocess.Popen([python("web"), "-B", "-m", "gongtu", "--port", str(port)],
                                   env=dict(os.environ, **common))
            children.append(web)
            print(f"使用地址 http://127.0.0.1:{port}/ ，按 Ctrl+C 停止。", flush=True)
            while all(p.poll() is None for p in children):
                time.sleep(1)
            if any(p.returncode not in (None, 0) for p in children):
                raise SystemExit("进程异常退出，请检查端口及服务日志。")
        except KeyboardInterrupt:
            pass
        finally:
            for p in reversed(children):
                if p.poll() is None:
                    p.terminate()
                    p.wait(timeout=45)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install","download","verify","account","serve","check","check-web","fetch-files"))
    parser.add_argument("--port", type=int, default=5318)
    parser.add_argument("--gateway-port", type=int, default=59389)
    parser.add_argument("--username", default="supervisor")
    parser.add_argument("--role", default="admin", choices=("admin","viewer","operator","reviewer"))
    args = parser.parse_args()
    os.chdir(ROOT)
    os.umask(0o077)
    if sys.version_info[:2] != (3,12):
        raise SystemExit("请使用 Python 3.12")
    verify_files()
    if args.action == "install":
        install()
        return
    if args.action == "check-web":
        check_env(web_only=True)
        return
    materialize()
    if args.action == "verify":
        return
    os.environ.update(GONGTU_RUNTIME_DIR=str(RUNTIME/"app"), GONGTU_REQUIRE_LOGIN="1")
    if args.action == "account":
        (RUNTIME/"app").mkdir(exist_ok=True)
        subprocess.run([python("web"), "-B", "-m", "gongtu.enterprise", args.username, args.role], check=True)
    elif args.action == "download":
        subprocess.run([python("text"), "-B", "start.py", "fetch-files"], check=True)
    elif args.action == "fetch-files":
        fetch()
    else:
        bases()
        check_env()
        if args.action == "check":
            subprocess.run([sys.executable, "-B", "scripts/verify_sealed_models.py", WEIGHTS], check=True)
        else:
            serve(args.port, args.gateway_port)


if __name__ == "__main__":
    main()
