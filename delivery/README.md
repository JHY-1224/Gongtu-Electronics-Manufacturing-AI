# 工途智答 · 电子制造客户版 0.9.0

用于 PCBA 工艺问答、图片辅助复核、录音转写及播报。首页为对话，可切换到电子制造工作台，查看工艺、质量、设备、知识、预警和 Agent 任务。页面中的复核建议需要责任人确认，系统不代替质量放行或设备操作。

## 下载与核验

在有访问权限的 Linux 主机克隆本私有仓库，或从仓库首页下载完整 ZIP 并解压。以下命令都在包含 `start.py` 的根目录运行。

```sh
git clone "$CUSTOMER_REPO_URL" Gongtu-Electronics-Manufacturing-AI
cd Gongtu-Electronics-Manufacturing-AI
python3.12 start.py verify
```

交付包已含网页、应用、文字 v13、视觉主模型及辅助定位模型的三份 LoRA、受限教学示例和语音 v8 处理逻辑。普通 Git 文件包含全部分片，无需 Git LFS 或另取附件。核验将分片还原到 `.runtime/weights`，不需要训练。请保留 `adapters` 原件。版本与源码摘要见 `VERSION.json`，文件摘要见 `SHA256SUMS`。仅在获授权范围内使用，禁止公开转发权重和教学资料。源码许可见 LICENSE，官方模型适用各自许可。

## 准备环境

使用 Linux x86_64、Python 3.12（含 venv、pip）、支持 BF16 的 NVIDIA 单卡、SoX、libsndfile 和 FFmpeg。验证环境采用 Python 3.12.3、驱动 580.105.08、约 48 GiB 显存，建议预留 150 GB 以上磁盘空间用于环境、缓存和模型。其他显存和系统组合需另行验证。

```sh
python3.12 start.py install
python3.12 start.py download
python3.12 start.py check
```

安装器使用 PyTorch 官方 cu128 源和 pip 软件源，分别创建 `.venvs/web`、`text`、`speech`、`tts`。Web 使用 FastAPI 0.150.0、Uvicorn 0.54.0。推理使用 PyTorch 2.8.0+cu128、torchvision 0.23.0+cu128。图文环境使用 Transformers 5.27.0、PEFT 0.22.0。转写使用 qwen-asr 0.0.6、Transformers 4.57.6。播报使用 qwen-tts 0.1.1、Transformers 4.57.3 和 torchaudio 2.8.0。完整版本要求见 `requirements/`。直接运行 PyTorch，无需 vLLM。已有相符的独立环境时，可跳过 install，分别设置 GONGTU_WEB_PYTHON、GONGTU_TEXT_PYTHON、GONGTU_SPEECH_PYTHON、GONGTU_TTS_PYTHON 为对应解释器绝对路径。

download 按下表的固定版本自动获取官方文件。离线部署可在联网主机下载后整体复制 models 目录。已有模型可将 GONGTU_BASE_DIR 设置为四个子目录的共同父目录。手工放置时严格保留 `scripts/sealed_models.json` 中的相对路径，只放入清单所列文件，勿混入其他配置或权重。

| 组件与官方固定版本 | 默认目录 |
| --- | --- |
| [Qwen3.5-9B](https://huggingface.co/Qwen/Qwen3.5-9B/tree/c202236235762e1c871ad0ccb60c8ee5ba337b9a) | `models/text/` |
| [Qwen3-VL-8B-Instruct](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct/tree/0c351dd01ed87e9c1b53cbc748cba10e6187ff3b) | `models/vision/` |
| [Qwen3-ASR-1.7B](https://huggingface.co/Qwen/Qwen3-ASR-1.7B/tree/7278e1e70fe206f11671096ffdd38061171dd6e5) | `models/asr/` |
| [Qwen3-TTS-12Hz-1.7B-CustomVoice](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice/tree/0c0e3051f131929182e2c023b9537f8b1c68adfe) | `models/tts/` |

## 登录和使用

```sh
python3.12 start.py account --username supervisor --role admin
python3.12 start.py serve
```

首次创建账号时输入两遍至少 12 个字符的独立口令。后续启动只需 serve。为不同人员另建 operator、reviewer 或 viewer 账号。不要共用管理员账号。验证权重需要等待，看到 Web 服务启动完成后访问 http://127.0.0.1:5318/ 。远程使用时在个人电脑执行 `ssh -N -L 5318:127.0.0.1:5318 用户名@服务器`，再访问同一地址。两个服务均仅监听回环地址，请勿将推理端口暴露到公网。

1. 默认选择工途微调服务。登录后询问一道工艺问题，再上传清晰照片并说明希望核对的位置。图形测量仅适用于简单示意图。
2. 上传不超过 60 秒的录音，核对转写中的单位、位号和数量，确认后发送，点播报收听。首次调用或切换视觉与语音时需要加载模型。
3. 从对话进入工作台，按角色操作。未配置数据源时没有现场记录。导入与接线前先核实权限、数据来源和审批流程。可随时返回对话。
4. 如需对照，可手动选择阿里云。默认包不含密钥。仅在获准的 Web 主机上，将 GONGTU_BAILIAN_ENV_FILE 指向仓库外、仅运行用户可读且含 DASHSCOPE_API_KEY 配置的文件，按需设置 GONGTU_BAILIAN_WORKSPACE 后重启。每次外发需单独确认，可能消耗额度。云端备用模型归在该服务下，无法使用时可继续使用工途。

## 停止与排错

在运行窗口按 Ctrl+C，等待网页和网关退出。账号、对话及上传内容留在 `.runtime/app`。升级前停服并单独备份整个运行目录，避免覆盖原件或上传到仓库。

- 文件校验失败时，保留原目录，重新下载到新目录执行 verify。模型校验失败时，按报错的文件名核对固定版本及目录，再执行 check。
- 端口被占用时用 `python3.12 start.py serve --port 5319 --gateway-port 59390`，浏览器与隧道同步调整 Web 端口。
- 模型不可用时，先检查控制台、`nvidia-smi`、磁盘空间和四个环境的版本，确认显存空闲后重启。系统不会自动将失败的请求外发。
- 登录失败时，确认运行目录、用户名和角色。遗失口令可由有服务器权限的管理员新建独立账号，勿清空原工作区。
