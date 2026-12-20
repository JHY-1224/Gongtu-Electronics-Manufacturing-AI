# 工途微调服务与百炼备用服务

## 两个服务入口

工途微调服务是对话、电子制造工作台和后台分析的默认推理服务。应用访问通过 SSH 转发的私有 GPU 接口。请求失败会明确提示。不会自动切到 MLX 基座、Mac 系统语音或百炼。工艺指标和确认稿中可精确计算的部分沿用确定性算法，响应的 `answer_source` 为 `calculation`。

阿里云百炼用于一次性备用或对照。选中后按输入类型匹配千问 4 文字、千问 4 视觉或 Paraformer 录音转写。文字请求失败后，用户可在该次回答内展开百炼备用项，选择 Kimi、GLM、DeepSeek 或仅做是非判断的 Decision Model。每笔外发都要登录并单独确认。服务端只发送确认的本轮内容。完成后恢复工途。详见[双入口和云端边界](GONGTU_DUAL_UI.md)。

## 固定组件

| 任务 | 已验证的组件 | 应用行为 |
| --- | --- | --- |
| 文字 | Qwen3.5-9B，v13 一轮 LoRA | 独立文字提问匹配已审示例。保留应用系统指令、工序资料和已发布知识的边界。语音确认稿先生成再复核 |
| 视觉 | Qwen3-VL-8B-Instruct，主 LoRA 和裸板定位 LoRA | 裸板问题先生成可选候选框，主模型核对，v13 组织答复。普通图直接由主模型观察。无有效框不表示合格 |
| 语音 | Qwen3-ASR-1.7B，v8 校正与复核，Qwen3-TTS-12Hz-1.7B-CustomVoice | 单声道 16 kHz 转写，保留首稿与校正记录。语音确认后才发送。播报使用 Serena，返回 PCM WAV |

语音使用固定官方权重及项目处理逻辑。疑难位号可调用 Mac 已配置的离线 Whisper 辅识。没有辅助环境时保留原结果并提示复核。配置入口为 `GONGTU_ASR_HOME` 和 `GONGTU_ASR_SCRIPT`，同原离线语音工具。录音最长 60 秒。

上传两张图片时可以勾选「第 2 张为已核实的正常参照」，确认其确实与待检图可比。否则每张单独分析。用户询问示意图中竖条的连接或间隙时，应用可对满足条件的近双色图形单列连续像素行数与横向间距。含遮挡、残缺连接或纹理复杂的图像可能没有测量结果。该辅助功能不能判定实际电气导通。在线问答没有自动寻找正常参照，也没有复刻开发卷里的逐题选项和分阶段证据回放。开发卷得分不能直接用于在线承诺。

交互式图文问答首轮观察若返回 422，且问题不包含保留控制符，应用只在同一私有服务补做一次不带业务上下文的图形观察，原问题保留在文字阶段。答复会标注需对照原图复核，视觉阶段带有 `retry=independent_view`。服务离线、限流、后台定位任务不会触发这一步。

## 私有模型目录与运行环境

本开发仓库提供服务代码及[固定文件摘要](../scripts/sealed_models.json)。基座、适配器、教学示例及执行脚本由授权环境单独保管。使用独立目录或只读链接准备以下结构。脚本启动时先检查清单内全部文件，再加载推理代码。请确保该目录仅由受信任的管理员维护。

~~~text
$GONGTU_BUNDLE/
  text/          Qwen3.5-9B (c202236235762e1c871ad0ccb60c8ee5ba337b9a)
  v13/           manifest.json, inference.py, profiles.py, examples.jsonl
    adapter/     adapter_config.json, adapter_model.safetensors
  vision/        Qwen3-VL-8B-Instruct (0c351dd01ed87e9c1b53cbc748cba10e6187ff3b)
  primary/       主适配器配置和权重
  auxiliary/     裸板适配器配置和权重
  asr/           Qwen3-ASR-1.7B (7278e1e70fe206f11671096ffdd38061171dd6e5)
  tts/           Qwen3-TTS-12Hz-1.7B-CustomVoice (0c0e3051f131929182e2c023b9537f8b1c68adfe)
~~~

使用 Python 3.12。网关使用项目的 FastAPI 和 Uvicorn，无需安装 MLX。文字和视觉使用 CUDA BF16、PyTorch 2.8.0+cu128、Transformers 5.27.0 和 PEFT 0.22.0。语音使用独立的 Qwen ASR 和 Qwen TTS 解释器，转写需要 PyAV，合成需要 soundfile。权重始终离线加载。验收环境有约 48 GiB 显存。文字进程按需常驻，视觉与语音进程组交替释放显存，状态页区分「按需加载」和「已加载」。首次加载和模态切换需要等待。

## 启动和停止

在两端分别指向同一随机生成的内部通信令牌文件，至少 32 个 ASCII 字符。文件放在源码目录之外，权限 0600，通过私有通道配置。禁止把百炼凭据用作内部令牌。百炼连接只配置在 Mac。以下命令中的路径为占位路径。

在 GPU 主机的源码根目录启动网关。启动过程逐项验证权重和配置，任何不匹配都会阻止监听。独立校验可用 `python -B scripts/verify_sealed_models.py "$GONGTU_BUNDLE"`。

~~~sh
export GONGTU_BUNDLE=/private/models
export GONGTU_INFERENCE_TOKEN_FILE=/private/session
export GONGTU_TEXT_PYTHON=/private/text-env/bin/python
export GONGTU_VISION_PYTHON="$GONGTU_TEXT_PYTHON"
export GONGTU_SPEECH_PYTHON=/private/asr-env/bin/python
export GONGTU_TTS_PYTHON=/private/tts-env/bin/python
/private/gateway-env/bin/python -B -m scripts.sealed_gateway
~~~

在 Mac 保持隧道运行。将 `gpu-host` 换成获准的 SSH 别名。

~~~sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:55389:127.0.0.1:59389 gpu-host
~~~

另开终端，按[应用运行说明](GONGTU_PUBLIC_QUICKSTART.md)准备账号、数据库和依赖，在启动应用前配置内部令牌。

~~~sh
export GONGTU_INFERENCE_TOKEN_FILE="$HOME/.config/gongtu/session"
export GONGTU_INFERENCE_PORT=55389
export GONGTU_REQUIRE_LOGIN=1
.venv/bin/python -B -m gongtu --port 5318
~~~

`GET /api/status` 应返回 `execution=private_gpu` 和匹配的清单摘要。未连接时检查隧道、令牌权限、服务是否通过启动校验。429 表示推理槽正忙，503 表示服务不可用，422 表示音频或输入需调整。停止时依次在应用、隧道、网关前台使用 Ctrl+C。退出网关会回收其推理子进程。

## 验证范围

1. 在代码根目录运行 `python -B -m unittest discover -s tests -v`。浏览器回归脚本 `scripts/verify_chat_switch.cjs` 使用临时账号和替身服务，检查两个入口、草稿、身份、逐次确认和媒体交互。
2. 实机使用登录后的页面发送独立工艺问题，核对响应的 v13 适配器摘要。提交一张模拟板图和一张已核对的同构型参照，检查 `model_stages` 的视觉适配器、参照标记和文字阶段。
3. 上传无业务信息的短音频，先核对机器稿再提交。检查 `voice_reviewed`，再播放回答，检查 `X-Gongtu-Voice` 及浏览器音频时长。确认取消百炼对话框后无外发。此流程验证应用连通性，不能代替独立产线验收。

## 交付构建与验收范围

0.9.0 客户包使用 0.7.1 业务接口、数据库迁移 11 和带版本校验的私有网关。部署说明模板见 [delivery/README.md](../delivery/README.md)。模板中的 CUSTOMER_REPO_URL 由授权接收方设置为客户仓库的克隆地址。开发仓库不含教学示例或适配器权重。

在干净且已核对 SHA256SUMS 的源码目录执行以下命令。仅限获准接触附件的维护人员，输出到新的私有目录。V13 指向含 manifest.json、examples.jsonl、推理代码和 adapter 子目录的封板包，另外两个参数指向已冻结的视觉适配器目录。

~~~sh
python3.12 scripts/build_customer.py --v13 "$V13" --primary "$PRIMARY" --auxiliary "$AUXILIARY" --output "$NEW_PRIVATE_DIR"
cd "$NEW_PRIVATE_DIR"
python3.12 start.py verify
~~~

构建前校验十个受限文件，将视觉适配器配置中的基座位置改为相对路径，同步更新交付清单和客户端所需摘要。三份权重按 12 MiB 分片，合并后与开发版本逐字节一致。VERSION.json 记录原始源码文件摘要。发布前需复核文件清单与仓库可见性，禁止把交付输出放入公开树。

### 2026-12-20 功能回归

- 在 NVIDIA 单卡的独立目录中使用已有固定版本环境和基座，验证文件、创建独立账号并启动。未登录和退出后都不能提交问题。用 Chrome 访问客户页面，验证默认工途、百炼备用、v13 实际答复、任务中心及返回对话，全程无云端推理请求。
- 文字问答核验适配器摘要和示例路由。视觉核验主辅调用、文字阶段和模拟图的可复算测量。语音从合成录音到确认、复核、播报和重新转写，检查 24 kHz WAV 及回读正文。
- 使用临时数据库和模拟系统演练了 MES 81 条、设备 170 条导入，以及重复、迟到、原图校验、缺板追踪、补证、独立验收、知识审核与联合诊断。接口回归、自带浏览器脚本与真实模型调用分别记录，受控回答仅验证业务流程。
- 历史开发评估分别为文字示例辅助 143/144、视觉参照辅助 127/129。语音 119/120 是同卷回归。三组条件不同，不能合并为现场正确率。此次验收未连接生产设备，未从零重装驱动、下载全量模型，也未重新消耗百炼配额。
