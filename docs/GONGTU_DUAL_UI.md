# 工途智答对话首页与电子制造工作台

按[本机运行说明](GONGTU_PUBLIC_QUICKSTART.md)启动一次服务，两种视图共用同一个站点和登录会话，不需要额外构建前端。

| 入口 | 用途 |
| --- | --- |
| `/` 或 `/#chat` | 工途智答对话首页。可输入问题、添加图片、上传或录制语音，校对文字后再发送。 |
| `/#dashboard` | 制造运营驾驶舱。工作台保留制造工艺、质量检测、设备、预警、知识、Agent 任务、企业集成和审计。 |
| `/#assistant` | 工作台原有的单次问答，支持从检测记录关联原件。 |
| `/#tasks`、`/#knowledge`、`/#inspection` | 直接打开 Agent 任务、知识中心、质量检测等原有地址。 |

## 使用方式

1. 在首页右上角点击「电子制造工作台」。第一次进入驾驶舱，登录后按角色查看业务。启用 `GONGTU_REQUIRE_LOGIN=1` 时请先从首页左下角登录，再返回对话提问。
2. 在工作台点击「返回对话」。同一账号在当前标签页内切换时保留对话、文字草稿及待发图片。再次进工作台可回到上次所在的业务地址。切换会关闭正在录制的麦克风并丢弃未完成的录音。
3. 输入框按 Enter 发送，Shift + Enter 换行。普通短文字追问会附带上一轮的简短问题和回答，切换话题时请点「开启新对话」。语音确认稿和附图请求直接按当前问题提交。每次最多 3 张静态图，逐张分析。追问图像细节请重新附图。
4. 短语音先转写，核对数字、位号和术语后再发送。登录后可按工作台配置播报不超过 1600 字的答复。麦克风依赖浏览器授权和安全上下文。播报由私有 GPU 服务的 Qwen3-TTS Serena 完成。停止等待仅取消浏览器请求，已提交的服务端推理可能仍在执行。
5. 搜索和清空仅作用于本页对话。刷新、关闭页面或切换账号会清除页面内历史。工作台按现有机制保存授权语音、确认稿和业务数据，页面清空不会删除这些记录。

## 实现和模型边界

原版工途智答的侧栏、欢迎区、示例卡和底部输入区适配了 PCBA 场景，样式沿用部分的 MIT 声明保留在 `frontend/chat.css`。首页模块使用 Shadow DOM 隔离样式。工作台继续使用原路由和权限检查。两者共用 `/api/platform/session`、`/api/assistant/ask`、`/api/assistant/transcribe` 和 `/api/platform/tts`。

「模型与连接」只有「工途微调服务」和「阿里云百炼」两项。默认使用[封板模型私有推理服务](GONGTU_SEALED_SERVICE.md)，读取 `/api/status` 区分当前驻留、按需加载和离线状态。两张图可以选择将第 2 张作为已人工核实的正常参照。

## 工作台导航与任务

工作台采用炭灰侧栏、白色内容区、蓝色主操作。电脑端左上角可收起或展开侧栏，手机端从菜单展开。「返回对话」在桌面侧栏顶部和手机顶栏。任务列表只筛选服务端按账号返回的最近 100 项，可按任务名称、类型、是否结束或是否含失败项查看。空列表不代表其他账号没有任务。诊断详情保留原业务地址。

## 可选的阿里云百炼参考

工途微调服务始终是默认入口。百炼自动匹配输入类型，文字默认用千问 4，其他文字模型仅在云端请求失败后作为百炼内部备选，每次重试均需再次确认。选择输入栏的模型按钮可指定本次服务，也可点某条已有回答下的「云端参考」对照原问题。只有登录并再次确认才能向云端发送。仅发送确认框里的问题、选定的单张图片或本段音频。不会拼接原答案、历史会话、知识库、业务单据或其他附件。云端参考单独显示，不参与项目模型追问，不自动重试或在失败时切换到别的服务。

| 能力 | 百炼模型代码 | 处理方式 |
| --- | --- | --- |
| 文字问答 | `glm-5.4`、`kimi-k3.1-pro`、`deepseek-v4.1-flash-1214`、`qwen4-35b-a3b` | 单轮问题，界面只展示最终答复。GLM 使用低思考强度。 |
| 是非判断 | `decision-model` | 使用 System One 的 noul 接口，返回模型给出“是”的概率。请提供完整陈述或是非题，不能据此放行。 |
| 图片分析 | `qwen4-35b-a3b` | 每次一张静态图，先在应用服务器校正方向、缩放并去除原文件元数据。图片内可识别的信息仍需手动遮挡。 |
| 语音转写 | `paraformer-realtime-v2` | 选择模型后录制或上传不超过 60 秒的语音。浏览器解码为 16 kHz 单声道，确认后通过服务端 WebSocket 转写。收到结束事件后只采用最终句子。校对后手动提交到项目问答。此模式不走本机原音归档流程，播报沿用工途服务。 |

### 管理员配置

未配置时可继续使用项目模型。北京地域接入需要同时设置服务进程的 `GONGTU_BAILIAN_WORKSPACE`（控制台的业务空间 ID）和 `GONGTU_BAILIAN_ENV_FILE`（仅服务账号可读的本机私有配置文件路径，权限 0600）。文件使用 `DASHSCOPE_API_KEY` 键名，支持现有北京 DashScope 连接文件中的文字密钥字段。没有指定文件时才读取进程的 `DASHSCOPE_API_KEY`。服务重启后生效。请勿把凭据放在浏览器、代码仓库、日志或共享目录。配置后本应用的已登录账号可按次调用，部署前核实授权范围。

在仓库根目录按[运行说明](GONGTU_PUBLIC_QUICKSTART.md)安装依赖。语音使用锁定版本的 websockets。浏览器测试自行创建临时账号。测试脚本拦截百炼调用，不使用真实密钥。

注意免费额度是账户级动态信息。界面中的连接配置状态不代表实时余额或模型授权。可到[百炼控制台](https://bailian.console.aliyun.com/cn-beijing/costing-balance/free-quota)核查[免费额度用完即停](https://help.aliyun.com/zh/model-studio/new-free-quota/)设置。停止等待不保证已发送的内容撤回或免计费。

协议参考包括[兼容接口](https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope)、[思考参数](https://help.aliyun.com/zh/model-studio/deep-thinking)、[决策接口](https://help.aliyun.com/zh/model-studio/decision-model-api)、[图片理解](https://help.aliyun.com/zh/model-studio/qwen4-35b-a3b)和[实时转写](https://help.aliyun.com/zh/model-studio/websocket-for-paraformer-real-time-service)。

## 开发验证

Python 环境按运行说明准备。浏览器测试使用开发环境已安装的 Node.js、Playwright 和 Chrome，仅启动本机临时数据库和一次性账号。默认替代模型推理及系统播报，真实运行接口、登录、录音取消、会话隔离、图文提交、语音校对、音频解码和四档视口测试。macOS 可以加上环境变量 `GONGTU_TEST_MAC_TTS=1` 测试系统语音。

~~~sh
.venv/bin/python -B -m unittest discover -s tests
PYTHON="$PWD/.venv/bin/python" node scripts/verify_chat_switch.cjs
~~~

在真实运行环境中另行检查模型状态，分别提交文字、图片和语音，再切到 Agent 任务中心并返回，确认当前回答仍在。浏览器回归结果只验证应用功能。
