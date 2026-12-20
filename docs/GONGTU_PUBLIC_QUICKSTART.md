# 工途智答 · PCBA 制造运营与设备决策工作台

默认打开工途智答对话首页。右上角「电子制造工作台」进入业务页面，点击「返回对话」继续提问。可收藏 `/#dashboard` 直达驾驶舱。[双入口使用与验证](docs/GONGTU_DUAL_UI.md)

工作台关联工单、单板、工序、原件、设备报警及知识，支持按板查漏、安排补证、同板追溯、复测和独立验收。设备与 MES 演示使用项目自带的模拟服务，示例图由本机生成。

问答默认使用[工途微调服务](docs/GONGTU_SEALED_SERVICE.md)。先启动私有 GPU 网关、建立隧道并设置 `GONGTU_INFERENCE_TOKEN_FILE`。未连接时可浏览工作台，推理不会自动转发。可选配[百炼文字、判断、图片和语音参考](docs/GONGTU_DUAL_UI.md#可选的阿里云百炼参考)，每次外发前需登录并确认。源码包不含密钥。

0.9.0 交付对应业务接口 0.7.1。开发仓库包含应用和构建工具，受限附件只随授权客户包分发。请参阅[交付构建与验收范围](docs/GONGTU_SEALED_SERVICE.md#交付构建与验收范围)。

## Mac 本机运行

使用 Python 3.12 在独立环境安装运行依赖。工作台默认绑定 `127.0.0.1`，配置 `GONGTU_REQUIRE_LOGIN=1` 后，旧检测和问答入口也要求登录。

~~~sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export GONGTU_REQUIRE_LOGIN=1
export GONGTU_RUNTIME_DIR="$PWD/.runtime/local"
.venv/bin/python -m gongtu.enterprise supervisor admin
.venv/bin/python -m gongtu --port 5318
~~~

浏览器打开 `http://127.0.0.1:5318`，Ctrl+C 停止。可用 `python -m gongtu.enterprise --help` 查看账号命令。模型未准备时，模型调用返回明确的不可用状态。看板和模拟接口联调可用仓库自带的测试。

~~~sh
.venv/bin/python -B -m scripts.verify_demo_integration
~~~

## 独立训练工程预检

文字问答开发记录见 [v13 全量修订与评测](https://github.com/JHY-1224/Gongtu-Electronics-Manufacturing-AI/tree/main/docs/text-qa-v13)，包含 24 个主题、224 条训练与 24 条损失验证的修订索引，以及本地校验方法。

训练和验证数据位于获准的独立 `trainer-inputs` 目录，三个模态子目录分别为 `text`、`vision`、`asr`。本仓库附官方模型身份和摘要清单，基座文件由操作者按固定版本准备。锁定题、评分件、企业原件和模型权重单独保管。

在有 Transformers、NumPy 和 Pillow 的 CPU 环境加载固定的三套原生配置及处理组件。`--metadata` 指向包含三个官方模型目录的上级目录。命令只检查 train／validation。

~~~sh
python -B -m scripts.gongtu_readiness.candidate_preflight "$GONGTU_APPROVED_INPUTS" \
  --portable --metadata "$GONGTU_OFFICIAL_MODELS"
python -B -m scripts.gongtu_readiness.train_lora text --dry-run \
  --inputs "$GONGTU_APPROVED_INPUTS" --metadata "$GONGTU_OFFICIAL_MODELS"
~~~

`train_lora vision --dry-run` 使用同样的参数验证视觉入口。正式文字和视觉各使用独立 Run。`--smoke` 执行一次 CUDA 优化步骤，`--train` 执行完整训练，两者分别需要 `--approval`、`--config` 和 `--output-root`。批准记录应包含 `role`、`dataset_version`、`training_allowed`、`review_record`、`rights_record`，以及 `split_sha256` 中 train 与 validation 的精确摘要。训练参数需根据目标显存与已签审数据单独确定，配置字段为 `rank`、`alpha`、`dropout`、`learning_rate`、`epochs`、`accumulation`、`seed`。脚本校验官方权重摘要和输入，保存独立的 LoRA Adapter、训练日志与验证结果。ASR 先评估官方基座。

## 现场只读资料复核

`python -B -m scripts.factory_shift /path/to/authorized-shift` 检查本机获准导出包内的 `shift.json` 与原件，核对工厂、产线、身份、时窗、摘要和处置顺序。联网接入和工厂验收需由生产项目按现场合同确认。

运行以下命令生成并验证双产线 120 板合成班次。演练处理跨线拒绝、隔离、失败复测、维修再复测和独立放行。场景设计参考 IPC CFX 检测交易、Hermes 板件交接、Siemens Opcenter 追溯返修以及 Koh Young 跨线 SPI／AOI 质量分析。 [IPC CFX](https://www.connectedfactoryexchange.com/html/Properties_T_CFX_Production_TestAndInspection_UnitsInspected.htm) · [Hermes](https://www.the-hermes-standard.info/download/) · [Siemens Opcenter](https://blogs.sw.siemens.com/opcenter/manufacturing-traceability-how-your-mes-adds-product-value/) · [Koh Young KSMART](https://kohyoung.com/en/ksmart-solutions/)

~~~sh
mkdir -p .runtime
python -B -m scripts.simulate_factory_shift .runtime/shift-demo
~~~

## 许可证

项目源码采用 Apache License 2.0，全文在仓库根目录 `LICENSE`。官方模型、第三方库和各数据来源适用各自的授权条款。
