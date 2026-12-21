# 工途智答 · 多模态电子制造工艺与设备智能决策平台

<!-- gongtu-public-begin -->

<a id="guide"></a>

## 使用与开发导航

工途智答面向 PCBA / EMS 现场。先从工单找到单板，再沿工序、检测原件、设备记录和人工复判追查异常。文字、图片和语音问答可以辅助复核。参数变更、维修执行和质量放行仍由相应责任人按业务权限处理。

**客户交付 0.9.0 · 业务 API 0.7.1 · 企业数据库迁移 11 · 决策工具 0.7.0**。四个编号分别对应交付物、应用、存储和计算公式。2026-12-20 完成指定 NVIDIA 环境的功能验收。演示限值、合成班次、研究图和合成语音的结论仅适用于各自的验证范围。

| 我需要做什么 | 从这里开始 | 如何确认做对了 |
| --- | --- | --- |
| 在 Mac 开发或看页面 | [开发环境与首次启动](#quickstart) · [页面与会话](#ui) | 登录后从对话进入驾驶舱，再返回原问题 |
| 在已获授权的 Linux 服务器使用交付包 | [客户安装与停止](#customer) · [四个基座](#customer-models) | `verify`、`check` 通过，登录后分别测文字、图片、语音 |
| 接入已有 GPU 服务 | [推理服务](#sealed) · [状态与故障](#ops) | `/api/status` 有匹配的 release，所需模型 available 为真 |
| 追查缺测、误报或返修 | [一张板的闭环](#board) · [检测与原图](#inspection) · [诊断任务](#agent) | 能从新版报告回到原任务，区分旧证据与本轮新增证据 |
| 复算看板与设备指标 | [分母与工艺窗口](#analysis) · [报警与频谱](#equipment) | 核对已判、未知、来源、时间窗、单位和规则版本 |
| 归档资料和发布知识 | [图档、检索与审批](#knowledge) · [身份权限](#permissions) | 用普通账号检索到可见发布版，能查回原件 |
| 调试模型与录音 | [问答分流](#inference) · [三模态口径](#models) · [训练索引](#research) | 分开记录模型直答、辅助答复、自动稿与确认稿 |
| 对接系统或改代码 | [系统组成](#architecture) · [同步](#sync) · [接口](#api-list) · [字段](#api-fields) · [数据库](#tables) | 同一快照下可从结果追到对应记录、函数和测试 |
| 验证与回退 | [验证步骤与恢复](#ops) · [模拟班次](#shift) | 先用独立目录和空库演练，保留升级前完整副本 |

<a id="architecture"></a>

## 系统组成与数据流

浏览器使用原生 HTML、CSS 和 JavaScript，FastAPI 同时提供站点和 API。业务写入落在选定工作区的 SQLite。页面查询、后台队列和私有模型是三条独立的执行路径。打开页面本身无法证明数据已同步或模型已加载。

| 层次 | 入口和职责 | 交给下一步的内容 |
| --- | --- | --- |
| 页面 | [首页](frontend/index.html)、[对话](frontend/chat.js)、[对话视图](frontend/chat-view.js)、[工作台](frontend/workbench.js)、[企业功能](frontend/enterprise.js)、[知识中心](frontend/knowledge-center.js)、[决策](frontend/decision.js) | URL 片段、登录会话、表单、文件、业务标识和版本号 |
| 应用 | [启动](gongtu/__main__.py) 固定回环地址和单进程。[create_app](gongtu/app.py) 装配 Store、访问控制、数据源、知识、决策、诊断与模型，挂载[企业接口](gongtu/enterprise/api.py) | 请求经来源、体积、身份和领域合同校验后调用服务 |
| 数据 | [基础台账](gongtu/store.py) 与 [企业迁移](gongtu/enterprise/schema.py) 共用 `inspections.sqlite3`。原件、解析、判断、人工事件和报告版本分别记录 | 来源身份、摘要、授权范围、时标、快照、版本及回执 |
| 后台 | [Queue / Worker](gongtu/enterprise/queue.py) 持久化批次与单项。FastAPI 生命周期启动和停止工作线程 | AXI 候选、图档识读、文档解析或诊断报告，失败按项追查 |
| 推理 | [应用客户端](gongtu/sealed_runtime.py) → [单 GPU 网关](scripts/sealed_gateway.py) → [分模态进程](scripts/sealed_worker.py) | 生成结果、模型修订、耗时、可用状态及版本摘要 |
| 可选外部参考 | [百炼](gongtu/bailian.py) 只处理用户当次确认的内容。企业连接演示使用[本机模拟源](gongtu/mock/api.py) | 云端参考单独显示。模拟来源和模拟命令保留 DEMO 标识 |

工作台的页面分别为 `#dashboard`、`#assistant`、`#process`、`#inspection`、`#equipment`、`#alarms`、`#knowledge`、`#tasks`、`#integrations`、`#audit`。`#chat` 为默认对话。切换入口共用登录态，页面草稿和服务端业务档案的寿命不同。

<a id="board"></a>

## 主管如何从缺测追到验收

以 100 板演练为例。整单报告分四批查询。若结果为 97 块通过、2 块失败、1 块未知，首检通过率是 97 ÷ 99，已判覆盖是 99 ÷ 100。先定位未知板缺少哪一站，再判断证据是否足够。直接把缺测记成不合格会改变分母。

1. **核对来源。** 在企业系统集成分别探测并同步 MES 和设备网关。查看数据版本、成功页、隔离条目、延迟和最后同步时刻。未配置或同步失败时先处理连接。
2. **圈定对象。** 在驾驶舱进入联合诊断，按工单和时窗查整单。点缺测行，用 `work_order_id + product_sn + board_id` 精确回查。同一 SN 出现在不同工单时仍需核对板号、批次和工艺路线。保留 `diagnostic_run_id` 以返回原报告。
3. **核对证据。** 同板页汇集生产事件、物料、BOM、检测与原图、质量案件、维修及复测。对照事件发生时间、源更新时间和同步快照。BOM 暂不可用时仍能查其他来源。MES 案件和本地台账案件用 `case_source` 区分。
4. **指派和提交。** 为缺失工序创建补证任务。负责人认领后提交本轮快照之后新增的同板同工序证据。旧图、其他板或其他工序的记录不能代替该项。验收人与执行人必须分开。
5. **形成新版。** 验收后回到原联合诊断，检查新增来源并按需发起修订。新版有独立任务和证据快照，原报告及其审阅保留。演练中缺测板曾从 2 减为 1，补齐 `SN-DEMO-100` 的 AOI 后降为 0。缺测归零只说明覆盖补齐。

| 补证状态 | 可执行动作和条件 | 结果 |
| --- | --- | --- |
| `unassigned` | 主管指派，或有写入权限的人认领，指定有效截止时间 | `assigned` 或 `in_progress` |
| `assigned` | 指定责任人认领，主管可调整指派 | `in_progress` |
| `in_progress` | 责任人提交新增证据。交接需更换责任人 | 提交进入 `submitted`，交接回到 `assigned` |
| `submitted` | 独立审核人验收或退回，有指定验收人时仅其可处理 | 通过为 `accepted`，退回建立新轮次 |
| `accepted` | 主管可重开，旧轮次、提交记录和操作回执保留 | 新快照，新轮次 |

主管可以催办未提交的超期任务。写入要带请求号和预期版本。重放相同请求可取原回执，版本冲突时重新读取当前状态。实现见 [同板追溯](gongtu/enterprise/board_workflow.py)、[补证状态](gongtu/enterprise/evidence_work.py)、[快照查询](gongtu/enterprise/traceability.py)。

<a id="inference"></a>

## 提问、取证、转写与答复

| 输入 | 处理规则 | 回查字段 |
| --- | --- | --- |
| 文字 | 问题最多 2,000 字符。首页普通短追问在符合条件时附上一轮问题前 180 字符和回答前 320 字符。新话题可清空页内上下文 | `input_source`、`references`、`answer_source` |
| 绑定检测 | 优先沿用原记录图像。已有图时拒绝替换，上传图与示例图互斥。登录后按权限最多取两条已发布知识 | `inspection_id`、`image_sha256`、版本与来源 |
| 图片 | 首页最多选 3 张，普通图片逐张发。单次 API 接受一张待检图，可另附一张经确认的正常参照。归一化后完全相同的两图会被拒绝 | `model_stages`、`reference_sha256`、`candidate_box`、`reference_used` |
| 录音 | 先转写，登录后保存原音与机器稿，提交人校对后发送带记录号的非空确认稿。审核角色可以查阅，只有提交人可以确认 | `audio_sha256`、`speech_record_id`、`human_verified`、`voice_reviewed` |
| 播报 | 登录后提交 1 至 1,600 字符，经数字、单位和术语读法处理后分段合成 Serena WAV | `X-Gongtu-Voice`、音频时长、必要时回听 |

**文字。** [提示与引用](gongtu/assistant.py) 区分工序资料、检测事实和知识来源。无图、无记录且无已发布检索命中时，键入的单一计数问题先由 [metric_answer](gongtu/qa_metrics.py) 判断，关联已确认录音的计算题由 [confirmed_calculation](gongtu/voice_calculation.py) 判断。命中时直接返回 `answer_source=calculation`。例如 AOI 排除率以已复判为分母，计数矛盾、已判为零和信息不足分别处理。其余进入文字推理，独立文字问题可按主题匹配教学示例。关联语音走确认稿复核。

**图文。** 视觉阶段提取可见现象和不确定项。裸板类提问可先用辅助 LoRA 提框，坐标应在 0 至 1,000 内，面积最多 250,000，最长边最多 850。主模型结合候选和可选参照观察。文字阶段读取至多 3,000 字符的待核观察并结合业务证据组织答复。无参照、无检测记录的特定简图可由[图形测量](gongtu/diagram.py)补充像素数据。缺少候选框不能作为合格依据。文字阶段失败会明确报告失败阶段。

**声音。** 私有服务将音频转为 16 kHz 单声道，最多 960,000 个采样点。结合[术语上下文](gongtu/asr_context.py)、[异常输入检查](gongtu/asr_guard.py)、[位号校正](gongtu/asr_identifiers.py)和必要的二次识别。小数末位、否定词、设备号及数量应对照原音。确认与生成是不同步骤，推理失败后仍应先查[留档](gongtu/enterprise/speech.py)。播报由[读法规范](gongtu/speech_reading.py)和[数字处理](gongtu/speech_numbers.py)准备。

**服务切换。** 工途为默认服务。只有用户确认的单轮百炼请求才经过外部连接。工途失败时不会自动外发。停止浏览器等待不能撤回已发送的数据。详见[双入口与备用服务](#ui)。

[返回目录](#guide)

<a id="inspection"></a>

## 检测、返修与原件

[检测合同](gongtu/contracts.py) 使用有时区的 ISO 8601 时间，例如 `2026-12-10T09:14:00+08:00`。每个事件绑定来源、事件号、板号、工序和板面。板面为 `top` 或 `bottom`。机器结论有 `pass / fail / unknown` 三态。单项与多项测量互斥，同一事件最多 12 项。数值使用 Decimal，缺上下限时单列 `no_limits`，等于边界算在限内。设备原判、程序计算和复判各自留存。

| 入口 | 准备与查重 | 处理结果 |
| --- | --- | --- |
| [SPI 专用 CSV](frontend/spi-template.csv) | UTF-8 可带 BOM，表头按模板，2 MiB、2,000 数据行。相同事件的位号、批次、板面、配方和时间等要一致 | [解析器](gongtu/spi_csv.py) 聚合焊盘测量，保留原件与导入回执 |
| [SPI / AOI 映射](gongtu/enterprise/quality.py) | 明确目标字段到源列的映射、来源和工序。要求确切位号，SPI 还要求批次、配方、实测时间和量测 | 同文件同配置返回原回执，不重复建单。同摘要改映射或同特征值冲突时停止 |
| [AXI](gongtu/axi.py) | 关联板面、位号、图号、视角、范围、来源和原图摘要。研究样例要给出处 | 设备框、人工框、模型框保留来源。整图和每个框独立复判、追加版本，框须在原始像素范围内 |
| 后台视觉批次 | 一批 1 至 250 项，同一检测原图不能重复提交。逐项检查图像身份 | 按任务查成功、失败与重试。模型候选最多 4 框，归一化坐标向外取整映射回原图。仍需人工复判 |

[单焊盘状态流转](gongtu/workflow.py) 同时校验板号、批次、板面、位号和严格递增的证据时间。发现错板、旧版本或乱序，先重新加载时间线，不用修改初检值来修正后来的结论。复测覆盖不完整只能判证据不足，复测通过还要有同点 AOI 设备通过记录。

| 当前状态 | 送入的人工证据 | 下一状态 |
| --- | --- | --- |
| `awaiting_aoi` | AOI 复判确认缺陷 / 排除 / 待复检 | `awaiting_rework` / `dismissed` / `awaiting_aoi` |
| `awaiting_rework` | 返修完工记录 | `awaiting_retest` |
| `awaiting_retest` | AOI 复测通过 / 失败 / 证据不足 | `verified` / `awaiting_rework` / `awaiting_retest` |

<a id="analysis"></a>

## 制造工艺与分析口径

[工艺分析](gongtu/enterprise/decision_process.py) 要求正向时间窗且不超过 31 天，至少指定工单、批次、SN、板号之一。整单每页 25 板，专业工艺查询最多 1,000 板。工单对工单、批次对批次分别查询，不把比较条件与单板条件混用。[视觉分析](gongtu/enterprise/decision_visual.py) 要求工单、SN 和板号唯一，另选的对照 SN 必须不同。

- **首检和末检。** 同一 `process_event_id` 的点位和视图合并。有失败即失败，全为通过才通过，其余未知。沿工艺路线合并各检测站，同一时标无法区分先后的过站保留为未知。复测结果不能回填首检。返修率按板去重，复测通过率看每张返修单的末次有效复测。
- **工艺窗口。** 按型号、工序、设备、配方修订、特征、单位和环境查有效修订。审批引用已发布的规格文档、版本和位置。对 PRINT、SPI、PLACE、REFLOW、AOI、AXI、ICT、FCT 分组保留样本和来源。控制限从样本估计，规格限来自审核依据。
- **I-MR 与过程能力。** [统计函数](gongtu/enterprise/decision_math.py) 按时间排序，缺测打断移动极差。至少 5 个观测、4 对相邻值且平均极差非零才计算个体图。`σ = 平均移动极差 / 1.128`，个体限为均值 ± 3σ，极差上限为平均移动极差 × 3.267。Cp 和 Cpk 另需至少 50 块独立板各一个有效值、连续且无越界的 I-MR、双侧规格、审核抽样依据及 Shapiro 检验 p ≥ 0.05。条件不足返回 `withheld` 和原因。
- **回流曲线。** [板温计算](gongtu/enterprise/operations_api.py) 用摄氏度板载热电偶的完整有效实测区间。首尾均需低于液相线。相邻样本线性插值计算液相线以上时间，另报峰值和最大升降温速率。炉区设定值不能代替板温。
- **关联分析。** 按同板、同面、同位号和首过站配对，排除歧义项。有效对少于 3 或任一序列恒定时不报 Pearson 系数。相关性只能用于选择后续核实方向。

<a id="equipment"></a>

## 设备、预警与信号

[设备台账](gongtu/enterprise/equipment.py) 先建设备与测点，再登记连续测量、报警和维护。连续值须与测点类型、单位相符。相同来源和事件号重复导入时核对内容。时序回放按设备、测点和时窗筛选，查看质量、采样来源和截断标记。

1. 只有 `good` 且 `measured` 的样本才参与当前版本规则的越限判断。事件引用样本来源、事件号、规则号、修订和上下限。设备上报报警与规则生成报警保留不同来源。
2. 处置按 `acknowledge → assign → resolve` 追加，每次检查 `expected_revision`。报警与关联检测或报告须属于同一设备。维修确认需要审核权限。
3. [设备分析](gongtu/enterprise/decision_equipment.py) 区分网关和本地台账。布尔、枚举、等间距波形走类型化信号入口。仅质量合格的归档波形可求频谱。去均值、加 Hann 窗、实数 FFT、幅值归一化后最多列 8 个局部峰，频率取决于采样率和点数，接口返回原件摘要。

<a id="knowledge"></a>

## 企业知识中心

六个空间为 `pcba`、`quality`、`electrical`、`faults`、`vision`、`procedures`。按“来源 → 原件 → 版本 → 解析 → 审核 → 发布 → 引用”查阅。优先核对版本及适用设备，不能只看相似度。

- **专业文档。** [异步受理](gongtu/enterprise/knowledge_ingest.py) 检查来源版本、发布与获取日期、授权。原件及待解析任务一并登记。解析提交时再次核对草稿和排队状态。[格式处理](gongtu/enterprise/files.py) 区分纯文本、Markdown、PDF、DOCX、XLSX、CSV、JSON 及图音材料。原件与提取片段分开保存。
- **日常图档。** [每日清单](gongtu/enterprise/industrial_images.py) 按采集源时区核对日期。每批 1 至 250 张，来源系统、记录号和图片号组合唯一。支持 MES 收图、逐项上传和补传。按摘要核对原件，单张工业图上限 12 MiB。112 维外观特征用于找近似图。视觉案例发布依赖最新有效的人工确认，复判改变时需重新检查。
- **状态与权限。** [知识版本](gongtu/enterprise/knowledge.py) 由 `draft` 审批为 `approved` 或退回 `rejected`，发布为 `published`。新版本接替时旧版变成 `retired`。可失效，回滚需重查证据。操作检查 `expected_active`，上传者不能审核发布自己的版本。普通用户只检索当前可见的已发布材料。
- **召回与排序。** 文本按 520 字符分块，中文单字、二元词组及英文数字词参与索引。FTS5 用 BM25 排序，另有本地 256 维有符号特征哈希向量。混合检索先取全文候选，再按 `0.75 × max(0, 余弦) + 0.25 / 全文名次` 排序。检索时复核发布依据，可按设备、工序、来源、工厂、产线和时间过滤。
- **经验回流。** [候选提取](gongtu/enterprise/learning.py) 接收已结案质量记录、已确认维修、模拟案件、完成复测的故障和已审工艺异常。正向依据、反向证据、未知项和措施分别登记。新经验进入草稿，回归测试使用查询和预期文档 ID。主管可在[工作队列](gongtu/enterprise/knowledge_center.py)追查漏收、解析失败、待判和待发布项。

<a id="agent"></a>

## Agent、任务恢复与报告

[诊断图](gongtu/enterprise/diagnostics.py) 的 LangGraph 路径是 `START → collect_evidence → assemble_report → END`。基础路线包括工艺、图像、设备、报警、知识、追溯、维护与预警。报警与设备、检测归属在提交和执行时都需一致。

[业务场景](gongtu/enterprise/scenarios.py) 分为质量、设备和联合诊断。质量用 SN 或板号，设备用设备号和时窗，联合还允许整单。指定单板先找目标，再找相似异常和合格对照。[决策工具](gongtu/enterprise/decision_api.py) 保留工具版本、输入、来源、耗时和输出。不可用时记录原因。报告区分事实、观察、候选解释、反证及缺证。`use_model` 默认关闭。`accepted` 与 `needs_evidence` 是审阅意见。报告生成成功后由另一名具备审核权限的人复核，后续修订另建任务。

| 环节 | 持久化和恢复 |
| --- | --- |
| 提交 | 按所有者、类型、请求号与内容指纹识别重放。批次类型为 `axi`、`diagnostic`、`knowledge_document`、`knowledge_image` |
| 领取 | 排队项 `queued` 被领取后进入 `running`。租约 240 秒，提交成功前核对租约令牌和有效期。过期项视次数重新排队或失败 |
| 分页 | [诊断分页](gongtu/enterprise/diagnostic_pages.py) 保存快照和已完成页，重试可复用成功页。不要用后续同步记录改变旧报告 |
| 失败 | 普通可重试错误最多 3 次尝试，退避按尝试次数计算。运行时 429 忙碌可等待 2 秒重排，不耗尝试。诊断与知识任务的多数其他 4xx 直接失败 |
| 查询 | 按可见范围返回最近 100 个批次，可看各项结果与错误。手动重试只重排 `failed` 项，已成功项保留。`GONGTU_WORKER=0` 会停用应用内消费线程 |

<a id="sync"></a>

## 模拟源、增量同步与外部命令

[Mock 服务](gongtu/mock/__main__.py) 分别用 `.venv/bin/python -B -m gongtu.mock mes` 和 `.venv/bin/python -B -m gongtu.mock equipment` 启动，默认 5330 与 5331。每个进程先分别注入自己的只读与回放令牌，两者须不同。Web 进程使用对应的 `GONGTU_MES_URL`、`GONGTU_EQUIPMENT_URL`，前缀后配 `_TOKEN`、`_REPLAY_TOKEN`，签名通知另配 `_WEBHOOK_SECRET`。演示连接只接受显式端口的回环 HTTP 根地址。

1. [适配器](gongtu/enterprise/source_adapters.py) 按来源、资源和字段映射核验身份、时间、单位及质量码。MES 提供组织、设备、路线、工单、产品、物料、BOM、工序事件、检测、案件、维修和复测。设备网关提供状态、测量、报警和维护。
2. [同步器](gongtu/enterprise/sources.py) 按保存的游标读取 `/api/v1/changes`，每次最多 50 页。单页写入和推进游标在同一事务中。重复、迟到、错误隔离单列。`more_available` 表示需继续，`completed_with_rejections` 要查隔离记录。变更连接地址时使用独立工作区。
3. 通知检查时间差在 300 秒以内，以专用密钥核对时间戳、点号和原始请求体的 HMAC-SHA256。相同投递号改内容会冲突。`pending_sync` 只表示已收到通知，需实际同步后才出现数据。
4. [模拟命令](gongtu/enterprise/integrations.py) 支持 MES、QMS、ERP、EAM / CMMS、飞书和企业微信字段预览。申请、审核、模拟执行使用三个不同身份。`pending → approved → verified` 逐步核对版本、内容指纹和回执。此流程不向真实企业系统写入或发送通知。

<a id="permissions"></a>

## 身份、会话与审计

| 角色 | 典型权限 | 仍需满足 |
| --- | --- | --- |
| `viewer` | 查看可见的台账、当前已发布知识、指标和有权访问的原件 | 受限资料、录音、任务仍有独立范围 |
| `operator` | 导入、同步、创建草稿、发任务、认领补证和登记处置 | 不能审批自己的提交，也不能自行发布 |
| `reviewer` | 在写入权限上增加专业审核、知识发布、规则与规格审核、验收和退回 | 不能替代执行人确认录音或验收自己的补证 |
| `admin` | 另可看审计及人员、撤销会话、配置字段映射和执行已审批模拟命令 | 同样遵守独立审批和内容校验 |

[身份模块](gongtu/enterprise/security.py) 约束账号为 3 至 50 个小写字母、数字或 `_.-`，口令 12 至 160 字符。服务端保存加盐 scrypt 结果和会话令牌摘要，Cookie 为 `gongtu_session`，有效期 8 小时，HttpOnly、SameSite Strict，HTTPS 下设置 Secure。退出调用 `POST /api/platform/session/logout`。审核、变更与处置事件记录操作者、时间、资源及详情。

开发环境启用 `GONGTU_REQUIRE_LOGIN=1` 才把登录保护扩展到旧检测和助手接口。应用拒绝不符的 Host、跨站 POST 和无效长度。常规 POST 总上限为 14 MiB，`/api/assistant/ask` 总上限 17 MiB。单图限制 8 MiB 和 1,800 万像素，JPEG、PNG、WebP。助手音频上限 12 MiB，接受 WAV、M4A、MP3、WebM、OGG、Opus、FLAC。接口还会校验具体字段与文件内容。

[返回目录](#guide)

<a id="models"></a>

## 三模态结果如何复核

| 模态 | 固定方案 | 当时测得的结果 | 适用范围 |
| --- | --- | --- | --- |
| 文字 | Qwen3.5-9B，v13 一轮 LoRA | 基座 110/144，v11 直答 121/144，v11 加当时的检索提示 95/144，v12 直答 126/144，v13 原判 130/144，v13 严格复判 129/144，示例辅助严格复判 143/144 | 120 + 24 道开发卷。最后两项同按 EK-052 从严判定，示例辅助使用了已知失分点，未作该版锁定终验 |
| 视觉 | Qwen3-VL-8B-Instruct 主模型与裸板定位适配器 | 参照辅助开发三卷 52/53、38/38、37/38，共 127/129。较早配置的独立卷 38/50 | 部分参照经人工确定，含分阶段证据回放。在线系统不会自动找出已核实参照，最终配置尚缺独立复验 |
| 语音 | Qwen3-ASR-1.7B → v8 校正 → 确认稿 → 问答或计算 → Qwen3-TTS Serena | 首遍 111/120，自动稿 119/120，模拟校对后问答及播报各 120/120，综合 119/120 | 两批各 60 条合成语音同卷回归。综合按条计票，自动稿失误仍扣分。ASR、TTS 使用固定官方权重 |

三组题目、辅助条件和分母不同。不可相加成全平台正确率。电子制造知识题按所问知识点判定。选型题给出简明建议，追问方法时再核对方法。复杂工单与流程完整性单列。训练、损失验证、开发回归与锁定验收隔离，锁定卷仅在正式终验使用。历次试验中的“已锁定”“尚未训练”等均须结合实验版本阅读。

[训练预检](#quickstart) → [文字 v13](#text-index) → [v14 设计](#v14)与[结果](#v14-results) → [视觉封板](#vision-index) → [音频计划](#audio-plan)。输入文件按签审摘要核验，基座身份、训练参数、随机种子、生成预算、样本范围、参考答案、失分和退步分别保留。交付部署不执行训练步骤。

<a id="ops"></a>

## 验证步骤、常见故障与恢复

**先分清目录。** 开发机的启动入口是 `python -m gongtu`。`start.py` 命令仅在已构建的客户包根目录运行。开发树的 [delivery/start.py](delivery/start.py) 是构建输入。不能直接把开发目录当作已带权重的客户包。旧的 MLX 与系统语音记录只说明历史验证路径，当前默认入口是 `SealedRuntime`。

| 现象 | 检查与处理 |
| --- | --- |
| 页面正常但模型离线 | 先查 `GET /api/status`。应用 `healthy`、`execution=private_gpu` 与模型可用是不同信号。核对 `release`、`models.*.available`、`resident`、`busy`。本机转发默认 55389，远端网关默认 59389 |
| 网关忙或超时 | `GET /status` 和 `POST /infer/{role}` 仅供持内部凭据的客户端调用。四种 role 为 text、vision、speech、tts。单推理槽，忙时 429。子进程响应等待 240 秒，客户端推理超时参数 255 秒。视觉与语音进程切换需要重新加载 |
| 401 / 403 / 409 | 检查会话、账号角色、来源、提交与复核人是否独立。冲突时刷新后核对版本、原件摘要、状态及请求号，保留既有事件 |
| 411 / 413 / 422 | 检查 Content-Length、整包及单文件大小、编码、时区、输入组合和媒体时长。录音确认不得空白。图片观察 422 的有限重试条件见[服务说明](#sealed) |
| 数据缺行或重复 | 对照工作区、数据版本、资源与游标。检查隔离、同号异文、质量码和快照。只补缺失原件，重跑任务前保留旧回执 |
| 看不到知识或没有任务进展 | 核对可见范围、生效版本、最近一次人工复判、解析状态、工作线程及任务租约。未发布草稿不参与问答召回 |
| 频谱或过程能力报缺模块 | 检查服务实际使用的解释器。[开发依赖](requirements.txt)、[Mac 依赖锁](requirements.lock.txt) 和[客户 Web 清单](delivery/requirements/web.txt) 均固定 NumPy 2.5.5、SciPy 1.18.1。交付包内用 `python3.12 start.py check-web` 检查。过程能力返回 `withheld` 时按 `reasons` 核对样本独立性、控制图、规格审批和正态性 |

在开发树根目录使用隔离工作区复跑测试。命令创建临时目录，保留原工作区。浏览器测试和实机 GPU 验证另做记录。

~~~sh
(
  set -e
  check_dir="$(mktemp -d)"
  export GONGTU_RUNTIME_DIR="$check_dir"
  .venv/bin/python -B -m unittest discover -s tests -v
  .venv/bin/python -B -m scripts.verify_text_v13
  .venv/bin/python -B -m scripts.verify_text_v14
)
~~~

| 复核重点 | 测试或演练入口 |
| --- | --- |
| 台账、返修、图像 | [单板](tests/test_inspection_workflow.py) · [AXI](tests/test_axi_workflow.py) · [工作台](tests/test_workbench.py) |
| 角色与业务处理 | [权限](tests/test_enterprise_governance.py) · [知识](tests/test_enterprise_knowledge.py) · [运维](tests/test_enterprise_operations.py) · [模拟集成](tests/test_demo_integration.py) |
| 历史回归 | [同步与追溯](scripts/verify_gongtu_051.py) · [补证](scripts/verify_gongtu_052.py) · [知识发布](scripts/verify_gongtu_060_browser.py) · [专业决策](scripts/verify_gongtu_070.py) |
| 网关与页面 | [双入口检查](scripts/verify_chat_switch.cjs) · [封板客户端](tests/test_sealed_runtime.py) · [百炼](tests/test_bailian.py) · [客户包](tests/test_delivery.py) |
| 数据与评测 | [模型身份](scripts/gongtu_readiness/model_files.py) · [输入核验](scripts/gongtu_readiness/candidate_preflight.py) · [训练入口](scripts/gongtu_readiness/train_lora.py) · [评测](scripts/gongtu_readiness/evaluation.py) · [回放](scripts/gongtu_readiness/route_audit.py) |

**2026-12-21 · Web 数值依赖复测。** 设备频谱在读取合格波形后才加载 NumPy。过程能力需先满足审核、独立样本、控制图和双侧规格条件，才会进入 SciPy 的 Shapiro–Wilk 检验。仅检查首页、解释器版本或样本不足分支会漏掉这两个导入点。

- 用 Python 3.12 在独立环境安装 Web 清单，核对 52 项固定版本和 `pip check`。已取得 Linux x86_64 的全部对应 wheel。本次运行验证在 Mac 上完成，上一版 NVIDIA 验收见[交付说明](#sealed-h7)。
- [决策计算回归](tests/test_gongtu_070.py)使用 128 Hz 采样的 128 点合成正弦，验证 16 Hz 主峰、幅值和有效值。60 块独立模拟单板的受控样本得到 p ≈ 0.857、Cp ≈ 1.326、Cpk ≈ 1.324，改为重复板号后停止出值。以上数值只验证算法。
- 在开发树使用 Web 解释器运行 `python -B -m scripts.verify_gongtu_070 --expected-version 0.7.1 --expected-migration 11`。三个回环服务使用临时数据库，核对登录权限、模拟数据同步、波形归档、频谱接口和复核追溯。该项不调用模型。

**升级及回退。** 先停应用、工作线程和有关写入，独立备份整个运行工作区、原件、配置和与之匹配的版本清单。保持备份只读，先在副本检查 SQLite 完整性、迁移序号、原件摘要、历史报告与独立审批。回退时使用旧程序和对应迁移前的完整副本，切换到新路径复核，不能只替换代码或只复制活跃库的主文件。模型版本回退也要成套核对清单、网关、客户端和适配器。

[返回目录](#guide)

<a id="quickstart"></a>

## 工途智答 · PCBA 制造运营与设备决策工作台

开发环境如需使用频谱及过程能力分析，请先核对[分析依赖](#ops)。只需使用交付成品时直接看[客户安装](#customer)。


默认打开工途智答对话首页。右上角「电子制造工作台」进入业务页面，点击「返回对话」继续提问。可收藏 `/#dashboard` 直达驾驶舱。[双入口使用与验证](#ui)

工作台关联工单、单板、工序、原件、设备报警及知识，支持按板查漏、安排补证、同板追溯、复测和独立验收。设备与 MES 演示使用项目自带的模拟服务，示例图由本机生成。

问答默认使用[工途微调服务](#sealed)。先启动私有 GPU 网关、建立隧道并设置 `GONGTU_INFERENCE_TOKEN_FILE`。未连接时可浏览工作台，推理不会自动转发。可选配[百炼文字、判断、图片和语音参考](#ui-h5)，每次外发前需登录并确认。源码包不含密钥。

0.9.0 交付对应业务接口 0.7.1。开发仓库包含应用和构建工具，受限附件只随授权客户包分发。请参阅[交付构建与验收范围](#sealed-h7)。

### Mac 本机运行

使用 Python 3.12 在独立环境安装运行依赖。工作台默认绑定 `127.0.0.1`，配置 `GONGTU_REQUIRE_LOGIN=1` 后，旧检测和问答入口也要求登录。

~~~sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
export GONGTU_REQUIRE_LOGIN=1
export GONGTU_RUNTIME_DIR="$PWD/.runtime/local"
.venv/bin/python -m gongtu.enterprise supervisor admin
.venv/bin/python -m gongtu --port 5318
~~~

浏览器打开 `http://127.0.0.1:5318`，Ctrl+C 停止。可用 `python -m gongtu.enterprise --help` 查看账号命令。模型未准备时，模型调用返回明确的不可用状态。看板和模拟接口联调可用仓库自带的测试。

~~~sh
.venv/bin/python -B -m scripts.verify_demo_integration
~~~

### 独立训练工程预检

文字问答开发记录见 [v13 全量修订与评测](#text-index)，包含 24 个主题、224 条训练与 24 条损失验证的修订索引，以及本地校验方法。

训练和验证数据位于获准的独立 `trainer-inputs` 目录，三个模态子目录分别为 `text`、`vision`、`asr`。本仓库附官方模型身份和摘要清单，基座文件由操作者按固定版本准备。锁定题、评分件、企业原件和模型权重单独保管。

在有 Transformers、NumPy 和 Pillow 的 CPU 环境加载固定的三套原生配置及处理组件。`--metadata` 指向包含三个官方模型目录的上级目录。命令只检查 train／validation。

~~~sh
python -B -m scripts.gongtu_readiness.candidate_preflight "$GONGTU_APPROVED_INPUTS" \
  --portable --metadata "$GONGTU_OFFICIAL_MODELS"
python -B -m scripts.gongtu_readiness.train_lora text --dry-run \
  --inputs "$GONGTU_APPROVED_INPUTS" --metadata "$GONGTU_OFFICIAL_MODELS"
~~~

`train_lora vision --dry-run` 使用同样的参数验证视觉入口。正式文字和视觉各使用独立 Run。`--smoke` 执行一次 CUDA 优化步骤，`--train` 执行完整训练，两者分别需要 `--approval`、`--config` 和 `--output-root`。批准记录应包含 `role`、`dataset_version`、`training_allowed`、`review_record`、`rights_record`，以及 `split_sha256` 中 train 与 validation 的精确摘要。训练参数需根据目标显存与已签审数据单独确定，配置字段为 `rank`、`alpha`、`dropout`、`learning_rate`、`epochs`、`accumulation`、`seed`。脚本校验官方权重摘要和输入，保存独立的 LoRA Adapter、训练日志与验证结果。ASR 先评估官方基座。

### 现场只读资料复核

`python -B -m scripts.factory_shift /path/to/authorized-shift` 检查本机获准导出包内的 `shift.json` 与原件，核对工厂、产线、身份、时窗、摘要和处置顺序。联网接入和工厂验收需由生产项目按现场合同确认。

运行以下命令生成并验证双产线 120 板合成班次。演练处理跨线拒绝、隔离、失败复测、维修再复测和独立放行。场景设计参考 IPC CFX 检测交易、Hermes 板件交接、Siemens Opcenter 追溯返修以及 Koh Young 跨线 SPI／AOI 质量分析。 [IPC CFX](https://www.connectedfactoryexchange.com/html/Properties_T_CFX_Production_TestAndInspection_UnitsInspected.htm) · [Hermes](https://www.the-hermes-standard.info/download/) · [Siemens Opcenter](https://blogs.sw.siemens.com/opcenter/manufacturing-traceability-how-your-mes-adds-product-value/) · [Koh Young KSMART](https://kohyoung.com/en/ksmart-solutions/)

~~~sh
mkdir -p .runtime
python -B -m scripts.simulate_factory_shift .runtime/shift-demo
~~~


<a id="license-audit"></a>

### 许可证与来源审核

项目源码采用 Apache License 2.0，全文在仓库根目录 `LICENSE`。官方模型、第三方库和各数据来源适用各自的授权条款。 每个来源分别登记训练、检索与评测用途，保留版本、署名、授权依据、处理记录和数据划分。原始数据的许可登记与具体用途批准分开核查。

[返回目录](#guide)

<a id="customer"></a>

<!-- gongtu-customer-begin -->
## 工途智答 · 电子制造客户版 0.9.0

用于 PCBA 工艺问答、图片辅助复核、录音转写及播报。首页为对话，可切换到电子制造工作台，查看工艺、质量、设备、知识、预警和 Agent 任务。页面中的复核建议需要责任人确认，系统不代替质量放行或设备操作。

### 下载与核验

在已获授权的 Linux 主机上执行下列命令。若从客户仓库首页下载了完整 ZIP，请解压、进入包含 `start.py` 的目录，从 `verify` 开始。

```sh
git clone "$CUSTOMER_REPO_URL" Gongtu-Electronics-Manufacturing-AI
cd Gongtu-Electronics-Manufacturing-AI
python3.12 start.py verify
```

交付包已含网页、应用、文字 v13、视觉主模型及辅助定位模型的三份 LoRA、受限教学示例和语音 v8 处理逻辑。普通 Git 文件包含全部分片，无需 Git LFS 或另取附件。核验将分片还原到 `.runtime/weights`，不需要训练。请保留 `adapters` 原件。版本与源码摘要见 `VERSION.json`，文件摘要见 `SHA256SUMS`。仅在获授权范围内使用，禁止公开转发权重和教学资料。源码许可见 LICENSE，官方模型适用各自许可。


<a id="customer-models"></a>

### 准备环境

使用 Linux x86_64、Python 3.12（含 venv、pip）、支持 BF16 的 NVIDIA 单卡、SoX、libsndfile 和 FFmpeg。验证环境采用 Python 3.12.3、驱动 580.105.08、约 48 GiB 显存，建议预留 150 GB 以上磁盘空间用于环境、缓存和模型。其他显存和系统组合需另行验证。

```sh
python3.12 start.py install
python3.12 start.py check-web
python3.12 start.py download
python3.12 start.py check
```

安装器使用 PyTorch 官方 cu128 源和 pip 软件源，分别创建 `.venvs/web`、`text`、`speech`、`tts`。Web 使用 FastAPI 0.150.0、Uvicorn 0.54.0、NumPy 2.5.5 和 SciPy 1.18.1。推理使用 PyTorch 2.8.0+cu128、torchvision 0.23.0+cu128。图文环境使用 Transformers 5.27.0、PEFT 0.22.0。转写使用 qwen-asr 0.0.6、Transformers 4.57.6。播报使用 qwen-tts 0.1.1、Transformers 4.57.3 和 torchaudio 2.8.0。完整版本要求见 `requirements/`。直接运行 PyTorch，无需 vLLM。已有相符的独立环境时，可跳过 install，分别设置 GONGTU_WEB_PYTHON、GONGTU_TEXT_PYTHON、GONGTU_SPEECH_PYTHON、GONGTU_TTS_PYTHON 为对应解释器绝对路径。

**已有 0.9.0 环境升级。** 先停服并备份整个运行目录，取得完整更新后执行 `verify`。已有配套推理环境和四个固定版本基座时，只需在客户包根目录更新 Web 环境。使用外部解释器时，先把 `GONGTU_WEB_PYTHON` 设为该解释器的绝对路径。

```sh
WEB_PYTHON="${GONGTU_WEB_PYTHON:-.venvs/web/bin/python}"
"$WEB_PYTHON" -m pip install -r requirements/web.txt
"$WEB_PYTHON" -m pip check
python3.12 start.py check-web
python3.12 start.py check
```

`check-web` 核对交付文件和 Web 依赖版本，执行频谱与正态性试算，无需加载模型。完整 `check` 还会核验推理环境、GPU 和模型文件。完成后按下方步骤启动。

download 按下表的固定版本自动获取官方文件。离线部署可在联网主机下载后整体复制 models 目录。已有模型可将 GONGTU_BASE_DIR 设置为四个子目录的共同父目录。手工放置时严格保留 `scripts/sealed_models.json` 中的相对路径，只放入清单所列文件，勿混入其他配置或权重。

| 组件与官方固定版本 | 默认目录 |
| --- | --- |
| [Qwen3.5-9B](https://huggingface.co/Qwen/Qwen3.5-9B/tree/c202236235762e1c871ad0ccb60c8ee5ba337b9a) | `models/text/` |
| [Qwen3-VL-8B-Instruct](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct/tree/0c351dd01ed87e9c1b53cbc748cba10e6187ff3b) | `models/vision/` |
| [Qwen3-ASR-1.7B](https://huggingface.co/Qwen/Qwen3-ASR-1.7B/tree/7278e1e70fe206f11671096ffdd38061171dd6e5) | `models/asr/` |
| [Qwen3-TTS-12Hz-1.7B-CustomVoice](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice/tree/0c0e3051f131929182e2c023b9537f8b1c68adfe) | `models/tts/` |

### 登录和使用

```sh
python3.12 start.py account --username supervisor --role admin
python3.12 start.py serve
```

首次创建账号时输入两遍至少 12 个字符的独立口令。后续启动只需 serve。为不同人员另建 operator、reviewer 或 viewer 账号。不要共用管理员账号。验证权重需要等待，看到 Web 服务启动完成后访问 http://127.0.0.1:5318/ 。远程使用时在个人电脑执行 `ssh -N -L 5318:127.0.0.1:5318 用户名@服务器`，再访问同一地址。两个服务均仅监听回环地址，请勿将推理端口暴露到公网。

1. 默认选择工途微调服务。登录后询问一道工艺问题，再上传清晰照片并说明希望核对的位置。图形测量仅适用于简单示意图。
2. 上传不超过 60 秒的录音，核对转写中的单位、位号和数量，确认后发送，点播报收听。首次调用或切换视觉与语音时需要加载模型。
3. 从对话进入工作台，按角色操作。未配置数据源时没有现场记录。导入与接线前先核实权限、数据来源和审批流程。可随时返回对话。
4. 如需对照，可手动选择阿里云。默认包不含密钥。仅在获准的 Web 主机上，将 GONGTU_BAILIAN_ENV_FILE 指向仓库外、仅运行用户可读且含 DASHSCOPE_API_KEY 配置的文件，按需设置 GONGTU_BAILIAN_WORKSPACE 后重启。每次外发需单独确认，可能消耗额度。云端备用模型归在该服务下，无法使用时可继续使用工途。

### 停止与排错

在运行窗口按 Ctrl+C，等待网页和网关退出。账号及已留档的业务和语音内容保存在 `.runtime/app`，首页对话只保留在当前页面。升级前停服并单独备份整个运行目录，避免覆盖原件或上传到仓库。

- 文件校验失败时，保留原目录，重新下载到新目录执行 verify。模型校验失败时，按报错的文件名核对固定版本及目录，再执行 check。
- 频谱或过程能力提示缺少依赖时，按上面的升级步骤检查 Web 解释器。若页面提示样本或规格不足，按提示复核测量和审批记录。
- 端口被占用时用 `python3.12 start.py serve --port 5319 --gateway-port 59390`，浏览器与隧道同步调整 Web 端口。
- 模型不可用时，先检查控制台、`nvidia-smi`、磁盘空间和四个环境的版本，确认显存空闲后重启。系统不会自动将失败的请求外发。
- 登录失败时，确认运行目录、用户名和角色。遗失口令可由有服务器权限的管理员新建独立账号，勿清空原工作区。

<!-- gongtu-customer-end -->

[返回目录](#guide)

<a id="ui"></a>

## 工途智答对话首页与电子制造工作台


按[本机运行说明](#quickstart)启动一次服务，两种视图共用同一个站点和登录会话，不需要额外构建前端。

| 入口 | 用途 |
| --- | --- |
| `/` 或 `/#chat` | 工途智答对话首页。可输入问题、添加图片、上传或录制语音，校对文字后再发送。 |
| `/#dashboard` | 制造运营驾驶舱。工作台保留制造工艺、质量检测、设备、预警、知识、Agent 任务、企业集成和审计。 |
| `/#assistant` | 工作台原有的单次问答，支持从检测记录关联原件。 |
| `/#tasks`、`/#knowledge`、`/#inspection` | 直接打开 Agent 任务、知识中心、质量检测等原有地址。 |

### 使用方式

1. 在首页右上角点击「电子制造工作台」。第一次进入驾驶舱，登录后按角色查看业务。启用 `GONGTU_REQUIRE_LOGIN=1` 时请先从首页左下角登录，再返回对话提问。
2. 在工作台点击「返回对话」。同一账号在当前标签页内切换时保留对话、文字草稿及待发图片。再次进工作台可回到上次所在的业务地址。切换会关闭正在录制的麦克风并丢弃未完成的录音。
3. 输入框按 Enter 发送，Shift + Enter 换行。普通短文字追问会附带上一轮的简短问题和回答，切换话题时请点「开启新对话」。语音确认稿和附图请求直接按当前问题提交。每次最多 3 张静态图，逐张分析。追问图像细节请重新附图。
4. 短语音先转写，核对数字、位号和术语后再发送。登录后可按工作台配置播报不超过 1600 字的答复。麦克风依赖浏览器授权和安全上下文。播报由私有 GPU 服务的 Qwen3-TTS Serena 完成。停止等待仅取消浏览器请求，已提交的服务端推理可能仍在执行。
5. 搜索和清空仅作用于本页对话。刷新、关闭页面或切换账号会清除页面内历史。工作台按现有机制保存授权语音、确认稿和业务数据，页面清空不会删除这些记录。

### 实现和模型边界

原版工途智答的侧栏、欢迎区、示例卡和底部输入区适配了 PCBA 场景，样式沿用部分的 MIT 声明保留在 `frontend/chat.css`。首页模块使用 Shadow DOM 隔离样式。工作台继续使用原路由和权限检查。两者共用 `/api/platform/session`、`/api/assistant/ask`、`/api/assistant/transcribe` 和 `/api/platform/tts`。

「模型与连接」只有「工途微调服务」和「阿里云百炼」两项。默认使用[封板模型私有推理服务](#sealed)，读取 `/api/status` 区分当前驻留、按需加载和离线状态。两张图可以选择将第 2 张作为已人工核实的正常参照。

### 工作台导航与任务

工作台采用炭灰侧栏、白色内容区、蓝色主操作。电脑端左上角可收起或展开侧栏，手机端从菜单展开。「返回对话」在桌面侧栏顶部和手机顶栏。任务列表只筛选服务端按账号返回的最近 100 项，可按任务名称、类型、是否结束或是否含失败项查看。空列表不代表其他账号没有任务。诊断详情保留原业务地址。


<a id="ui-h5"></a>

### 可选的阿里云百炼参考

工途微调服务始终是默认入口。百炼自动匹配输入类型，文字默认用千问 4，其他文字模型仅在云端请求失败后作为百炼内部备选，每次重试均需再次确认。选择输入栏的模型按钮可指定本次服务，也可点某条已有回答下的「云端参考」对照原问题。只有登录并再次确认才能向云端发送。仅发送确认框里的问题、选定的单张图片或本段音频。不会拼接原答案、历史会话、知识库、业务单据或其他附件。云端参考单独显示，不参与项目模型追问，不自动重试或在失败时切换到别的服务。

| 能力 | 百炼模型代码 | 处理方式 |
| --- | --- | --- |
| 文字问答 | `glm-5.4`、`kimi-k3.1-pro`、`deepseek-v4.1-flash-1214`、`qwen4-35b-a3b` | 单轮问题，界面只展示最终答复。GLM 使用低思考强度。 |
| 是非判断 | `decision-model` | 使用 System One 的 noul 接口，返回模型给出“是”的概率。请提供完整陈述或是非题，不能据此放行。 |
| 图片分析 | `qwen4-35b-a3b` | 每次一张静态图，先在应用服务器校正方向、缩放并去除原文件元数据。图片内可识别的信息仍需手动遮挡。 |
| 语音转写 | `paraformer-realtime-v2` | 选择模型后录制或上传不超过 60 秒的语音。浏览器解码为 16 kHz 单声道，确认后通过服务端 WebSocket 转写。收到结束事件后只采用最终句子。校对后手动提交到项目问答。此模式不走本机原音归档流程，播报沿用工途服务。 |

#### 管理员配置

未配置时可继续使用项目模型。北京地域接入需要同时设置服务进程的 `GONGTU_BAILIAN_WORKSPACE`（控制台的业务空间 ID）和 `GONGTU_BAILIAN_ENV_FILE`（仅服务账号可读的本机私有配置文件路径，权限 0600）。文件使用 `DASHSCOPE_API_KEY` 键名，支持现有北京 DashScope 连接文件中的文字密钥字段。没有指定文件时才读取进程的 `DASHSCOPE_API_KEY`。服务重启后生效。请勿把凭据放在浏览器、代码仓库、日志或共享目录。配置后本应用的已登录账号可按次调用，部署前核实授权范围。

在仓库根目录按[运行说明](#quickstart)安装依赖。语音使用锁定版本的 websockets。浏览器测试自行创建临时账号。测试脚本拦截百炼调用，不使用真实密钥。

注意免费额度是账户级动态信息。界面中的连接配置状态不代表实时余额或模型授权。可到[百炼控制台](https://bailian.console.aliyun.com/cn-beijing/costing-balance/free-quota)核查[免费额度用完即停](https://help.aliyun.com/zh/model-studio/new-free-quota/)设置。停止等待不保证已发送的内容撤回或免计费。

协议参考包括[兼容接口](https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope)、[思考参数](https://help.aliyun.com/zh/model-studio/deep-thinking)、[决策接口](https://help.aliyun.com/zh/model-studio/decision-model-api)、[图片理解](https://help.aliyun.com/zh/model-studio/qwen4-35b-a3b)和[实时转写](https://help.aliyun.com/zh/model-studio/websocket-for-paraformer-real-time-service)。

### 开发验证

Python 环境按运行说明准备。浏览器测试使用开发环境已安装的 Node.js、Playwright 和 Chrome，仅启动本机临时数据库和一次性账号。默认替代模型推理及播报，真实运行接口、登录、录音取消、会话隔离、图文提交、语音校对、音频解码和四档视口测试。macOS 可以加上环境变量 `GONGTU_TEST_MAC_TTS=1` 测试系统语音。

~~~sh
.venv/bin/python -B -m unittest discover -s tests
PYTHON="$PWD/.venv/bin/python" node scripts/verify_chat_switch.cjs
~~~

在真实运行环境中另行检查模型状态，分别提交文字、图片和语音，再切到 Agent 任务中心并返回，确认当前回答仍在。浏览器回归结果只验证应用功能。

[返回目录](#guide)

<a id="sealed"></a>

## 工途微调服务与百炼备用服务

> `execution` 说明客户端选择的后端。连接检查还要核对 `release` 和各模型的 `available`。


### 两个服务入口

工途微调服务是对话、电子制造工作台和后台分析的默认推理服务。应用访问通过 SSH 转发的私有 GPU 接口。请求失败会明确提示。不会自动切到 MLX 基座、Mac 系统语音或百炼。工艺指标和确认稿中可精确计算的部分沿用确定性算法，响应的 `answer_source` 为 `calculation`。

阿里云百炼用于一次性备用或对照。选中后按输入类型匹配千问 4 文字、千问 4 视觉或 Paraformer 录音转写。文字请求失败后，用户可在该次回答内展开百炼备用项，选择 Kimi、GLM、DeepSeek 或仅做是非判断的 Decision Model。每笔外发都要登录并单独确认。服务端只发送确认的本轮内容。完成后恢复工途。详见[双入口和云端边界](#ui)。

### 固定组件

| 任务 | 已验证的组件 | 应用行为 |
| --- | --- | --- |
| 文字 | Qwen3.5-9B，v13 一轮 LoRA | 独立文字提问匹配已审示例。保留应用系统指令、工序资料和已发布知识的边界。语音确认稿先生成再复核 |
| 视觉 | Qwen3-VL-8B-Instruct，主 LoRA 和裸板定位 LoRA | 裸板问题先生成可选候选框，主模型核对，v13 组织答复。普通图直接由主模型观察。无有效框不表示合格 |
| 语音 | Qwen3-ASR-1.7B，v8 校正与复核，Qwen3-TTS-12Hz-1.7B-CustomVoice | 单声道 16 kHz 转写，保留首稿与校正记录。语音确认后才发送。播报使用 Serena，返回 PCM WAV |

语音使用固定官方权重及项目处理逻辑。疑难位号可调用 Mac 已配置的离线 Whisper 辅识。没有辅助环境时保留原结果并提示复核。配置入口为 `GONGTU_ASR_HOME` 和 `GONGTU_ASR_SCRIPT`，同原离线语音工具。录音最长 60 秒。

上传两张图片时可以勾选「第 2 张为已核实的正常参照」，确认其确实与待检图可比。否则每张单独分析。用户询问示意图中竖条的连接或间隙时，应用可对满足条件的近双色图形单列连续像素行数与横向间距。含遮挡、残缺连接或纹理复杂的图像可能没有测量结果。该辅助功能不能判定实际电气导通。在线问答没有自动寻找正常参照，也没有复刻开发卷里的逐题选项和分阶段证据回放。开发卷得分不能直接用于在线承诺。

交互式图文问答首轮观察若返回 422，且问题不包含保留控制符，应用只在同一私有服务补做一次不带业务上下文的图形观察，原问题保留在文字阶段。答复会标注需对照原图复核，视觉阶段带有 `retry=independent_view`。服务离线、限流、后台定位任务不会触发这一步。

### 私有模型目录与运行环境

本开发仓库提供服务代码及[固定文件摘要](scripts/sealed_models.json)。基座、适配器、教学示例及执行脚本由授权环境单独保管。使用独立目录或只读链接准备以下结构。脚本启动时先检查清单内全部文件，再加载推理代码。请确保该目录仅由受信任的管理员维护。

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

### 启动和停止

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

另开终端，按[应用运行说明](#quickstart)准备账号、数据库和依赖，在启动应用前配置内部令牌。

~~~sh
export GONGTU_INFERENCE_TOKEN_FILE="$HOME/.config/gongtu/session"
export GONGTU_INFERENCE_PORT=55389
export GONGTU_REQUIRE_LOGIN=1
.venv/bin/python -B -m gongtu --port 5318
~~~

`GET /api/status` 应返回 `execution=private_gpu` 和匹配的清单摘要。未连接时检查隧道、令牌权限、服务是否通过启动校验。429 表示推理槽正忙，503 表示服务不可用，422 表示音频或输入需调整。停止时依次在应用、隧道、网关前台使用 Ctrl+C。退出网关会回收其推理子进程。

### 验证范围

1. 在代码根目录运行 `python -B -m unittest discover -s tests -v`。浏览器回归脚本 `scripts/verify_chat_switch.cjs` 使用临时账号和替身服务，检查两个入口、草稿、身份、逐次确认和媒体交互。
2. 实机使用登录后的页面发送独立工艺问题，核对响应的 v13 适配器摘要。提交一张模拟板图和一张已核对的同构型参照，检查 `model_stages` 的视觉适配器、参照标记和文字阶段。
3. 上传无业务信息的短音频，先核对机器稿再提交。检查 `voice_reviewed`，再播放回答，检查 `X-Gongtu-Voice` 及浏览器音频时长。确认取消百炼对话框后无外发。此流程验证应用连通性，不能代替独立产线验收。


<a id="sealed-h7"></a>

### 交付构建与验收范围

0.9.0 客户包使用 0.7.1 业务接口、数据库迁移 11 和带版本校验的私有网关。部署说明模板见 [客户安装与使用](#customer)。开发版中 `CUSTOMER_REPO_URL` 代表获授权的仓库地址。构建私有包时设置该变量并通过 `--customer-repo-url` 传入不含账号凭据的 HTTPS 克隆地址，生成可直接执行的客户命令。开发仓库不含教学示例或适配器权重。

在干净且已核对 SHA256SUMS 的源码目录执行以下命令。仅限获准接触附件的维护人员，输出到新的私有目录。V13 指向含 manifest.json、examples.jsonl、推理代码和 adapter 子目录的封板包，另外两个参数指向已冻结的视觉适配器目录。

~~~sh
python3.12 scripts/build_customer.py --v13 "$V13" --primary "$PRIMARY" --auxiliary "$AUXILIARY" --customer-repo-url "$CUSTOMER_REPO_URL" --output "$NEW_PRIVATE_DIR"
cd "$NEW_PRIVATE_DIR"
python3.12 start.py verify
~~~

构建前校验十个受限文件，将视觉适配器配置中的基座位置改为相对路径，同步更新交付清单和客户端所需摘要。三份权重按 12 MiB 分片，合并后与开发版本逐字节一致。VERSION.json 记录原始源码文件摘要。发布前需复核文件清单与仓库可见性，禁止把交付输出放入公开树。

#### 2026-12-20 功能回归

- 在 NVIDIA 单卡的独立目录中使用已有固定版本环境和基座，验证文件、创建独立账号并启动。未登录和退出后都不能提交问题。用 Chrome 访问客户页面，验证默认工途、百炼备用、v13 实际答复、任务中心及返回对话，全程无云端推理请求。
- 文字问答核验适配器摘要和示例路由。视觉核验主辅调用、文字阶段和模拟图的可复算测量。语音从合成录音到确认、复核、播报和重新转写，检查 24 kHz WAV 及回读正文。
- 使用临时数据库和模拟系统演练了 MES 81 条、设备 170 条导入，以及重复、迟到、原图校验、缺板追踪、补证、独立验收、知识审核与联合诊断。接口回归、自带浏览器脚本与真实模型调用分别记录，受控回答仅验证业务流程。
- 历史开发评估分别为文字示例辅助 143/144、视觉参照辅助 127/129。语音 119/120 是同卷回归。三组条件不同，不能合并为现场正确率。此次验收未连接生产设备，未从零重装驱动、下载全量模型，也未重新消耗百炼配额。

[返回目录](#guide)

<a id="shift"></a>

## 工厂班次资料与只读复核


由目标工厂提供获准使用的班次导出，存放在独立目录。保留原件和导出回执。所有账号、工厂、产线、工单与产品标识可以一致地脱敏。现场接口仍由工厂既有身份和权限管理。

### shift.json 字段

- `data_origin` 填 `factory_export`，工程演练填 `synthetic`。`authorization_ref` 填数据使用授权记录编号，`factory_id` 填工厂代号。`since` 和 `until` 为含时区的 ISO 8601 班次起止，`authorized_lines` 为产线代号数组。
- `people` 中每项有 `id`、授权产线数组 `lines` 和职责数组 `roles`。职责取 `operator`、`reviewer`、`quality`、`release`。从实际账号授权台账或受控导出中取得这些关系。
- `boards` 中每项有 `factory_id`、`line_id`、`work_order_id`、`product_sn`、`board_id` 和依据已批准工艺路线计算的 `required_stages`，例如 `SPI`、`AOI`、`AXI`、`ICT`、`FCT` 中适用的工序。
- `events` 逐项提供完整单板身份、唯一 `id`、`kind`、含时区的 `time` 和账号代号 `actor`。检测事件提供 `stage`。AOI／AXI 还需原件相对 `path` 和 `sha256`，一起置于 `original` 对象。
- `review` 的 `ref` 指向同板在先检测，`retest` 的 `ref` 指向同板在先返修，并提供 `result`。`release` 的 `ref` 指向同板隔离 `hold`，`retest_ref` 指向同板在隔离后、放行前通过的复测。跨线拒绝记录采用 `access_denied`，提供受限账号代号和实际 `http_status` 403 或 404。

~~~sh
python -B -m scripts.factory_shift /path/to/authorized-shift
~~~

输出为本地覆盖率、缺工序、未覆盖场景和原件校验计数。班次没有出现返修或隔离等场景时，回执会列为未覆盖，后续用获准的历史班次或目标系统的隔离验证补齐。离线校验核对导出的一致性，现场签字、实时权限、同步恢复和生产上线由实测回执另行确认。

[返回目录](#guide)

## API 与 SQLite 参考

[接口列表](#api-list) · [请求结构](#api-fields) · [数据库字典](#tables)

<a id="api-list"></a>

### 工作台接口速查

共 113 个路径、120 个操作。输入列省略已在 URL 中出现的路径变量，星号表示必填。模型名对应后面的字段表。列出的状态为路由声明的成功码，重复提交可能返回 200。角色按入口的最低要求列出，资源归属、他人复核、版本和签名仍需另验。保护模式开启时旧接口按表中所示的权限校验。

“写入”允许 operator、reviewer、admin，“审核”允许 reviewer、admin。登录前可查会话、服务和样例，使用外部服务仍需登录并逐次确认。完整类型、范围和枚举以本副本运行时的 [/openapi.json](http://127.0.0.1:5318/openapi.json) 为准。

#### 服务与问答

| 方法与路径 | 入口 | 查询 / 请求体 | 成功 | 实现 |
|---|---|---|---|---|
| `GET /api/platform/bailian` | 公开 | — | 200 | [bailian.catalog](gongtu/bailian.py#L208) |
| `POST /api/assistant/reference` | 登录 | CloudQuestion | 200 | [bailian.reference](gongtu/bailian.py#L212) |
| `POST /api/assistant/reference-image` | 登录 | 表单 image*、question*、confirmed* | 200 | [bailian.image_reference](gongtu/bailian.py#L217) |
| `POST /api/assistant/reference-audio` | 登录 | 表单 audio*、confirmed* | 200 | [bailian.audio_reference](gongtu/bailian.py#L228) |
| `GET /api/status` | 公开 | — | 200 | [app.status](gongtu/app.py#L172) |
| `GET /api/examples/board` | 公开 | — | 200 | [app.example_board](gongtu/app.py#L176) |
| `POST /api/assistant/ask` | 保护时登录 | 表单 question、image、reference_image、inspection_id、example、input_source、speech_record_id | 200 | [app.ask](gongtu/app.py#L180) |
| `POST /api/assistant/transcribe` | 保护时登录 | 表单 audio* | 200 | [app.transcribe](gongtu/app.py#L304) |

#### 检测台账与闭环

| 方法与路径 | 入口 | 查询 / 请求体 | 成功 | 实现 |
|---|---|---|---|---|
| `GET /api/inspections` | 保护时登录 | stage、board、side、location | 200 | [app.list_inspections](gongtu/app.py#L319) |
| `POST /api/inspections` | 保护时写入 | 表单 event*、image | 201 / 200 | [app.register](gongtu/app.py#L344) |
| `POST /api/inspections/spi/import` | 保护时写入 | 表单 file* | 201 | [app.import_spi](gongtu/app.py#L326) |
| `GET /api/inspections/spi/imports/{digest}` | 保护时登录 | — | 200 | [app.spi_original](gongtu/app.py#L337) |
| `GET /api/inspections/{ident}` | 保护时登录 | — | 200 | [app.inspect](gongtu/app.py#L360) |
| `GET /api/inspections/{ident}/image` | 保护时登录 | — | 200 | [app.inspection_image](gongtu/app.py#L364) |
| `POST /api/inspections/{ident}/reviews` | 保护时审核 | Review | 201 | [app.review](gongtu/app.py#L371) |
| `POST /api/inspections/{ident}/axi` | 保护时写入 | 表单 event*、file* | 201 | [app.import_axi](gongtu/app.py#L378) |
| `GET /api/inspections/{ident}/axi/original` | 保护时登录 | — | 200 | [app.original_axi](gongtu/app.py#L395) |
| `POST /api/inspections/{ident}/axi/locations` | 保护时写入 | AXILocation | 201 | [app.locate_axi](gongtu/app.py#L402) |
| `POST /api/inspections/{ident}/axi/suggest` | 保护时写入 | AXIImageIdentity | 200 | [app.suggest_axi](gongtu/app.py#L410) |
| `POST /api/inspections/{ident}/axi/locations/{location_id}/reviews` | 保护时审核 | AXIReview | 201 | [app.review_axi](gongtu/app.py#L425) |
| `POST /api/inspections/{ident}/axi/frame-reviews` | 保护时审核 | AXIReview | 201 | [app.review_axi_frame](gongtu/app.py#L433) |
| `POST /api/inspections/{ident}/workflow/aoi-review` | 保护时审核 | AOIReview | 201 | [app.aoi_review](gongtu/app.py#L446) |
| `POST /api/inspections/{ident}/workflow/rework` | 保护时写入 | Rework | 201 | [app.rework](gongtu/app.py#L452) |
| `POST /api/inspections/{ident}/workflow/retest` | 保护时审核 | Retest | 201 | [app.retest](gongtu/app.py#L458) |

#### 知识与图档

| 方法与路径 | 入口 | 查询 / 请求体 | 成功 | 实现 |
|---|---|---|---|---|
| `GET /api/platform/knowledge/search` | 登录 | since、until、q*、space、mode、device_ref、equipment_model、manufacturer、process_ref、factory_id、line_id、product_sn、source_ref、source_system、source_version、version、alarm_code、kind、limit | 200 | [knowledge_center.search](gongtu/enterprise/knowledge_center.py#L207) |
| `GET /api/platform/knowledge-center/summary` | 登录 | — | 200 | [knowledge_center.summary](gongtu/enterprise/knowledge_center.py#L213) |
| `POST /api/platform/knowledge-center/documents` | 写入 | 表单 metadata*、file* | 202 | [knowledge_center.submit_document](gongtu/enterprise/knowledge_center.py#L217) |
| `GET /api/platform/knowledge-center/visual-batches` | 登录 | day | 200 | [knowledge_center.batch_list](gongtu/enterprise/knowledge_center.py#L230) |
| `POST /api/platform/knowledge-center/visual-batches` | 写入 | DailyBatch | 201 | [knowledge_center.batch_start](gongtu/enterprise/knowledge_center.py#L234) |
| `POST /api/platform/knowledge-center/visual-batches/mes` | 写入 | MESBatchRequest | 201 | [knowledge_center.mes_batch](gongtu/enterprise/knowledge_center.py#L241) |
| `GET /api/platform/knowledge-center/visual-batches/{ident}` | 登录 | — | 200 | [knowledge_center.batch](gongtu/enterprise/knowledge_center.py#L266) |
| `POST /api/platform/knowledge-center/visual-batches/{ident}/items/{position}` | 写入 | 表单 file* | 202 | [knowledge_center.upload_image](gongtu/enterprise/knowledge_center.py#L270) |
| `POST /api/platform/knowledge-center/visual-batches/{ident}/items/{position}/from-mes` | 写入 | — | 202 | [knowledge_center.pull_image](gongtu/enterprise/knowledge_center.py#L278) |
| `GET /api/platform/knowledge-center/images` | 登录 | since、until、factory_id、line_id、equipment_id、equipment_model、product_sn、process_code、source_system、board_id、work_order_id、image_type、review_state | 200 | [knowledge_center.catalog](gongtu/enterprise/knowledge_center.py#L318) |
| `POST /api/platform/knowledge-center/images/appearance` | 登录 | since、until、factory_id、line_id、equipment_id、equipment_model、product_sn、process_code、source_system、board_id、work_order_id、image_type、review_state、表单 file* | 200 | [knowledge_center.appearance](gongtu/enterprise/knowledge_center.py#L322) |
| `GET /api/platform/knowledge-center/images/{ident}` | 登录 | — | 200 | [knowledge_center.image](gongtu/enterprise/knowledge_center.py#L328) |
| `GET /api/platform/knowledge-center/images/{ident}/original` | 登录 | preview | 200 | [knowledge_center.original](gongtu/enterprise/knowledge_center.py#L332) |
| `POST /api/platform/knowledge-center/images/{ident}/reviews` | 审核 | ImageReview | 201 | [knowledge_center.review_image](gongtu/enterprise/knowledge_center.py#L340) |
| `POST /api/platform/knowledge-center/images/{ident}/cases` | 写入 | PromoteImage | 201 | [knowledge_center.case_from_image](gongtu/enterprise/knowledge_center.py#L347) |
| `POST /api/platform/knowledge-center/alarm-cards` | 写入 | AlarmCard | 201 | [knowledge_center.create_alarm_card](gongtu/enterprise/knowledge_center.py#L354) |
| `GET /api/platform/knowledge-center/equipment-events` | 登录 | kind*、since*、until*、equipment_id、equipment_model、factory_id、line_id、code、source | 200 | [knowledge_center.events](gongtu/enterprise/knowledge_center.py#L398) |
| `GET /api/platform/knowledge-center/activity` | 登录 | — | 200 | [knowledge_center.activity](gongtu/enterprise/knowledge_center.py#L403) |
| `GET /api/platform/knowledge` | 登录 | space | 200 | [api.catalog](gongtu/enterprise/api.py#L117) |
| `POST /api/platform/knowledge` | 写入 | 表单 metadata*、file* | 201 | [api.upload_knowledge](gongtu/enterprise/api.py#L122) |
| `GET /api/platform/knowledge/{ident}` | 登录 | — | 200 | [api.document](gongtu/enterprise/api.py#L149) |
| `GET /api/platform/knowledge/{ident}/versions/{version}` | 登录 | — | 200 | [api.version_document](gongtu/enterprise/api.py#L153) |
| `GET /api/platform/knowledge/{ident}/versions/{version}/original` | 登录 | — | 200 | [api.original](gongtu/enterprise/api.py#L157) |
| `POST /api/platform/knowledge/{ident}/versions/{version}/decision` | 审核 | Decision | 200 | [api.decide](gongtu/enterprise/api.py#L163) |
| `POST /api/platform/learning` | 写入 | Candidate | 201 | [learning.propose](gongtu/enterprise/learning.py#L112) |
| `POST /api/platform/knowledge/evaluate` | 审核 | Regression | 201 | [learning.regression](gongtu/enterprise/learning.py#L193) |

#### 决策与专业工具

| 方法与路径 | 入口 | 查询 / 请求体 | 成功 | 实现 |
|---|---|---|---|---|
| `GET /api/platform/decision/process` | 登录 | since*、until*、work_order、batch、sn、board_id、stage、compare_work_order、compare_batch | 200 | [decision_api.process](gongtu/enterprise/decision_api.py#L155) |
| `GET /api/platform/decision/process/windows` | 登录 | — | 200 | [decision_api.windows](gongtu/enterprise/decision_api.py#L159) |
| `POST /api/platform/decision/process/windows` | 审核 | ProcessWindow | 201 | [decision_api.approve_window](gongtu/enterprise/decision_api.py#L163) |
| `GET /api/platform/decision/visual` | 登录 | since*、until*、work_order*、sn*、board_id*、control_sn、stage | 200 | [decision_api.visual](gongtu/enterprise/decision_api.py#L167) |
| `GET /api/platform/decision/equipment` | 登录 | since*、until*、equipment_id*、registry、point_id、baseline_since、baseline_until、maintenance_ref、rolling_size、cadence_s | 200 | [decision_api.equipment](gongtu/enterprise/decision_api.py#L171) |
| `POST /api/platform/decision/equipment/{equipment_id}/signals` | 写入 | BooleanSignal / EnumSignal / Waveform | 201 | [decision_api.receive_signal](gongtu/enterprise/decision_api.py#L175) |
| `GET /api/platform/decision/equipment/{equipment_id}/signals/{ident}` | 登录 | — | 200 | [decision_api.signal](gongtu/enterprise/decision_api.py#L182) |
| `GET /api/platform/decision/equipment/{equipment_id}/signals/{ident}/spectrum` | 登录 | — | 200 | [decision_api.spectrum](gongtu/enterprise/decision_api.py#L187) |
| `GET /api/platform/decision/dashboard` | 登录 | work_order、since、until | 200 | [decision_api.dashboard](gongtu/enterprise/decision_api.py#L192) |

#### 身份与审计

| 方法与路径 | 入口 | 查询 / 请求体 | 成功 | 实现 |
|---|---|---|---|---|
| `GET /api/platform/session` | 公开 | — | 200 | [api.session](gongtu/enterprise/api.py#L65) |
| `POST /api/platform/session` | 凭据 | JSON username*、password* | 200 | [api.login](gongtu/enterprise/api.py#L69) |
| `POST /api/platform/session/logout` | 当前会话 | — | 200 | [api.logout](gongtu/enterprise/api.py#L82) |
| `GET /api/platform/audit` | 管理员 | before | 200 | [api.audit_log](gongtu/enterprise/api.py#L88) |
| `GET /api/platform/staff` | 管理员 | — | 200 | [api.staff_list](gongtu/enterprise/api.py#L98) |
| `POST /api/platform/staff/{username}/revoke-sessions` | 管理员 | RevokeSessions | 200 | [api.revoke_staff_sessions](gongtu/enterprise/api.py#L106) |

#### 质量、批次与任务

| 方法与路径 | 入口 | 查询 / 请求体 | 成功 | 实现 |
|---|---|---|---|---|
| `POST /api/platform/quality/imports` | 写入 | 表单 mapping*、file* | 201 | [api.quality_import](gongtu/enterprise/api.py#L169) |
| `GET /api/platform/quality/imports/{sha256}` | 登录 | — | 200 | [api.imported_original](gongtu/enterprise/api.py#L189) |
| `GET /api/platform/quality/trend` | 登录 | days | 200 | [api.quality_trend](gongtu/enterprise/api.py#L199) |
| `POST /api/platform/visual-batches` | 写入 | VisualBatch | 202 | [api.visual_batch](gongtu/enterprise/api.py#L205) |
| `GET /api/platform/tasks` | 登录 | kind | 200 | [api.tasks](gongtu/enterprise/api.py#L217) |
| `POST /api/platform/diagnostics` | 写入 | DiagnosticInput | 202 | [api.enqueue_diagnostic](gongtu/enterprise/api.py#L221) |
| `POST /api/platform/diagnostics/{ident}/reviews` | 审核 | DiagnosticReview | 201 | [api.diagnostic_review](gongtu/enterprise/api.py#L232) |
| `GET /api/platform/tasks/{ident}` | 登录 | — | 200 | [api.task_batch](gongtu/enterprise/api.py#L238) |
| `POST /api/platform/tasks/{ident}/retry` | 写入 | — | 202 | [api.retry_task](gongtu/enterprise/api.py#L242) |
| `POST /api/platform/quality/cases/close` | 审核 | CloseCase | 201 | [learning.close_case](gongtu/enterprise/learning.py#L89) |

#### 运维与报警

| 方法与路径 | 入口 | 查询 / 请求体 | 成功 | 实现 |
|---|---|---|---|---|
| `GET /api/platform/equipment` | 登录 | — | 200 | [operations_api.equipment](gongtu/enterprise/operations_api.py#L61) |
| `POST /api/platform/equipment` | 写入 | Equipment | 201 | [operations_api.create_equipment](gongtu/enterprise/operations_api.py#L66) |
| `GET /api/platform/equipment/{ident}` | 登录 | — | 200 | [operations_api.inspect_equipment](gongtu/enterprise/operations_api.py#L73) |
| `POST /api/platform/equipment/{ident}/points` | 写入 | Point | 201 | [operations_api.add_point](gongtu/enterprise/operations_api.py#L78) |
| `POST /api/platform/equipment/{ident}/maintenance` | 写入，确认需审核 | Maintenance | 201 | [operations_api.maintenance](gongtu/enterprise/operations_api.py#L85) |
| `POST /api/platform/equipment/{ident}/maintenance/{work_order}/confirm` | 审核 | MaintenanceConfirmation | 200 | [operations_api.confirm_maintenance](gongtu/enterprise/operations_api.py#L92) |
| `POST /api/platform/operations/imports/{kind}` | 写入 | 表单 source*、file* | 201 | [operations_api.import_data](gongtu/enterprise/operations_api.py#L98) |
| `GET /api/platform/operations/imports/{kind}/{digest}` | 登录 | — | 200 | [operations_api.import_original](gongtu/enterprise/operations_api.py#L117) |
| `GET /api/platform/equipment/{ident}/points/{point_id}/history` | 登录 | since、until、limit | 200 | [operations_api.playback](gongtu/enterprise/operations_api.py#L128) |
| `GET /api/platform/alarms/rules` | 登录 | — | 200 | [operations_api.list_rules](gongtu/enterprise/operations_api.py#L144) |
| `POST /api/platform/alarms/rules` | 审核 | Limit | 201 | [operations_api.save_rule](gongtu/enterprise/operations_api.py#L139) |
| `GET /api/platform/alarms` | 登录 | equipment_id、days | 200 | [operations_api.alarms](gongtu/enterprise/operations_api.py#L153) |
| `GET /api/platform/alarms/{ident}` | 登录 | — | 200 | [operations_api.alarm](gongtu/enterprise/operations_api.py#L158) |
| `POST /api/platform/alarms/{ident}/actions` | 写入 | AlarmAction | 201 | [operations_api.act_on_alarm](gongtu/enterprise/operations_api.py#L163) |
| `GET /api/platform/process/reflow` | 登录 | equipment_id*、point_id*、board_id*、work_order*、liquidus_c*、since*、until* | 200 | [operations_api.reflow](gongtu/enterprise/operations_api.py#L168) |
| `GET /api/platform/gateway/equipment/{equipment_id}/history` | 登录 | since、until、code | 200 | [source_api.history](gongtu/enterprise/source_api.py#L127) |

#### 生产追溯与联合诊断

| 方法与路径 | 入口 | 查询 / 请求体 | 成功 | 实现 |
|---|---|---|---|---|
| `GET /api/platform/production/evidence-work` | 写入 | mode、limit、offset | 200 | [evidence_work.tasks](gongtu/enterprise/evidence_work.py#L193) |
| `GET /api/platform/production/evidence-work/staff` | 写入 | — | 200 | [evidence_work.people](gongtu/enterprise/evidence_work.py#L198) |
| `POST /api/platform/production/evidence-work/{task_id}/actions` | 写入 | EvidenceAction | 200 | [evidence_work.change](gongtu/enterprise/evidence_work.py#L203) |
| `GET /api/platform/production/traceability/workflow` | 登录 | work_order_id*、product_sn*、board_id*、diagnostic_run_id | 200 | [board_workflow.detail](gongtu/enterprise/board_workflow.py#L344) |
| `POST /api/platform/production/traceability/evidence-tasks` | 写入 | EvidenceRequest | 201 | [board_workflow.request_evidence](gongtu/enterprise/board_workflow.py#L348) |
| `POST /api/platform/production/traceability/case-links` | 写入 | CaseLink | 201 | [board_workflow.link_case](gongtu/enterprise/board_workflow.py#L355) |
| `POST /api/platform/diagnostic-scenarios/{run_id}/revisions` | 写入 | Board | 202 | [board_workflow.revise](gongtu/enterprise/board_workflow.py#L362) |
| `GET /api/platform/production/traceability` | 登录 | sn、board_id、work_order、equipment_id、since、until、page、page_size、snapshot | 200 | [source_api.trace](gongtu/enterprise/source_api.py#L115) |
| `POST /api/platform/diagnostic-scenarios` | 写入 | ScenarioInput | 202 | [source_api.scenario](gongtu/enterprise/source_api.py#L137) |

#### 连接与集成

| 方法与路径 | 入口 | 查询 / 请求体 | 成功 | 实现 |
|---|---|---|---|---|
| `GET /api/platform/connections` | 登录 | — | 200 | [source_api.connections](gongtu/enterprise/source_api.py#L43) |
| `GET /api/platform/connections/mappings` | 登录 | — | 200 | [source_api.mappings](gongtu/enterprise/source_api.py#L48) |
| `POST /api/platform/connections/{source}/mappings` | 管理员 | MappingInput | 200 | [source_api.set_mapping](gongtu/enterprise/source_api.py#L55) |
| `POST /api/platform/connections/{source}/probe` | 写入 | — | 200 | [source_api.probe](gongtu/enterprise/source_api.py#L70) |
| `GET /api/platform/connections/sync-runs` | 登录 | — | 200 | [source_api.sync_runs](gongtu/enterprise/source_api.py#L76) |
| `GET /api/platform/connections/logs` | 审核 | — | 200 | [source_api.logs](gongtu/enterprise/source_api.py#L81) |
| `POST /api/platform/connections/{source}/sync` | 写入 | SyncInput | 200 | [source_api.sync](gongtu/enterprise/source_api.py#L86) |
| `POST /api/platform/connections/{source}/webhooks` | 签名 | X-Gongtu-Timestamp*、X-Gongtu-Signature*、JSON Delivery* | 202 | [source_api.webhook](gongtu/enterprise/source_api.py#L91) |
| `GET /api/platform/source-original/{source}/{record_id}` | 登录 | resource* | 200 | [source_api.original](gongtu/enterprise/source_api.py#L98) |
| `GET /api/platform/source-image/{stage}/{record_id}` | 登录 | preview | 200 | [source_api.image](gongtu/enterprise/source_api.py#L105) |
| `GET /api/platform/integrations` | 登录 | — | 200 | [integrations.adapters](gongtu/enterprise/integrations.py#L69) |
| `POST /api/platform/integrations/{provider}/map` | 登录 | AdapterRecord | 200 | [integrations.preview](gongtu/enterprise/integrations.py#L81) |
| `POST /api/platform/integrations/commands` | 写入 | MockCommand | 201 | [integrations.create](gongtu/enterprise/integrations.py#L86) |
| `GET /api/platform/integrations/commands/{ident}` | 登录 | — | 200 | [integrations.details](gongtu/enterprise/integrations.py#L108) |
| `POST /api/platform/integrations/commands/{ident}/approve` | 审核 | CommandReview | 200 | [integrations.approve](gongtu/enterprise/integrations.py#L114) |
| `POST /api/platform/integrations/commands/{ident}/dispatch` | 管理员 | CommandReview | 200 | [integrations.dispatch](gongtu/enterprise/integrations.py#L129) |

#### 语音档案与播报

| 方法与路径 | 入口 | 查询 / 请求体 | 成功 | 实现 |
|---|---|---|---|---|
| `GET /api/platform/speech/capabilities` | 登录 | — | 200 | [speech.capabilities](gongtu/enterprise/speech.py#L95) |
| `GET /api/platform/speech/{ident}` | 登录 | — | 200 | [speech.record](gongtu/enterprise/speech.py#L103) |
| `GET /api/platform/speech/{ident}/original` | 登录 | — | 200 | [speech.original](gongtu/enterprise/speech.py#L107) |
| `POST /api/platform/tts` | 登录 | SpeechText | 200 | [speech.tts](gongtu/enterprise/speech.py#L113) |

<a id="api-fields"></a>

### 请求模型和字段

本表列出命名模型及可复用的嵌套结构。自动生成的上传表单已经展开到接口行。表单内的 JSON 字符串另按相应模型校验。台账 event 使用 Inspection，AXI event 使用 AXIImport，知识 metadata 使用 KnowledgeInput，质量 mapping 使用 QualityMap。可选字段依然受组合约束，例如语音记录归属、同板身份及比较范围。

| 类型 | 字段，星号为必填 |
|---|---|
| `AOIReview` | board_id*、lot*、side*、location*、expected_revision*、evidence_ref*、note*、source*、event_id*、observed_at*、machine_result*、reviewer*、decision* |
| `AXIImageIdentity` | board_id*、side*、location*、image_sha256* |
| `AXIImport` | source*、event_id*、board_id*、lot、stage、side*、location*、machine_result、measurement、measurements、panel_id、panel_position、recipe_revision、inspected_at、product_sn、work_order、equipment_id、process、image_id*、view*、image_scope*、provenance*、source_ref |
| `AXILocation` | board_id*、side*、location*、image_sha256*、origin*、origin_ref*、category*、box*、note* |
| `AXIReview` | board_id*、side*、location*、image_sha256*、reviewer*、decision*、note*、expected_revision* |
| `AdapterRecord` | record* |
| `AlarmAction` | action*、expected_revision*、note* |
| `AlarmCard` | title*、equipment_model*、manufacturer、alarm_code*、description*、trigger*、possible_causes*、checks*、manual_document_id*、manual_version*、manual_locator*、applicable_version*、document_id、visibility |
| `Board` | work_order_id*、product_sn*、board_id* |
| `BooleanSignal` | point_id*、source*、event_id*、occurred_at*、received_at*、unit*、quality*、source_ref*、kind*、value* |
| `Candidate` | source_kind*、source_id*、equipment_id、title*、supporting*、contrary、unknown*、process_ref、confirmed_cause、measures、visibility |
| `CaseLink` | work_order_id*、product_sn*、board_id*、diagnostic_run_id、case_source*、case_id* |
| `CloseCase` | inspection_id*、evidence_ref*、conclusion* |
| `CloudQuestion` | model*、question*、confirmed* |
| `CommandReview` | expected_revision*、note* |
| `DailyBatch` | request_key*、title*、capture_day*、images* |
| `Decision` | action*、expected_active*、reason* |
| `Delivery` | delivery_id*、event*、emitted_at* |
| `DiagnosticInput` | request_key*、route*、question*、inspection_id、equipment_id、point_id、alarm_id、use_model |
| `DiagnosticReview` | decision*、note*、expected_revision* |
| `EnumSignal` | point_id*、source*、event_id*、occurred_at*、received_at*、unit*、quality*、source_ref*、kind*、value* |
| `Equipment` | equipment_id*、equipment_type*、name*、manufacturer*、model*、firmware_version、factory*、line*、components |
| `EvidenceAction` | action*、request_key*、expected_revision*、note*、assignee、reviewer、due_at |
| `EvidenceRequest` | work_order_id*、product_sn*、board_id*、diagnostic_run_id、stage*、note* |
| `ImageInput` | image_id*、factory_id*、line_id*、equipment_id*、product_sn*、board_id*、work_order_id*、process_code*、source_system*、source_record_id*、capture_time*、image_type*、original_sha256*、equipment_model |
| `ImageReview` | expected_revision*、decision*、note*、confirmed_facts |
| `Inspection` | source*、event_id*、board_id*、lot、stage*、side*、location、machine_result、measurement、measurements、panel_id、panel_position、recipe_revision、inspected_at、product_sn、work_order、equipment_id、process |
| `KnowledgeInput` | space*、title*、source_ref*、kind、device_ref、process_ref、inspection_id、document_id、source_version、published_date、acquired_date、license、factory_id、line_id、product_sn、equipment_model、manufacturer、product_model、recipe_revision、visibility、source_system、capture_time、alarm_code |
| `Limit` | rule_id*、expected_version*、equipment_id*、point_id*、lower、upper、severity* |
| `MESBatchRequest` | request_key*、capture_day*、factory_id、line_id |
| `Maintenance` | work_order*、completed_at*、outcome*、evidence_ref*、confirmed* |
| `MaintenanceConfirmation` | note* |
| `MappingInput` | expected_version*、aliases* |
| `Measurement` | feature*、unit*、value*、lower、upper |
| `MockCommand` | record*、request_key*、provider*、reason* |
| `Point` | point_id*、component、metric*、unit*、thermal_scope、variation_limit、value_kind、enum_values、expected_interval_s |
| `ProcessWindow` | model_id*、step*、equipment_id*、recipe_revision*、feature*、unit*、lower、upper、expected_revision*、effective_from*、spec_document_id*、spec_version*、spec_locator*、environment*、review_reason*、capability_basis、max_interval_s |
| `PromoteImage` | title*、expected_review*、visibility |
| `QualityMap` | stage*、source*、fields |
| `Regression` | cases* |
| `Retest` | board_id*、lot*、side*、location*、expected_revision*、evidence_ref*、note*、source*、event_id*、observed_at*、machine_result*、reviewer*、coverage_complete*、decision* |
| `Review` | board_id*、event_id*、side*、location、reviewer*、decision*、note*、expected_revision* |
| `RevokeSessions` | note* |
| `Rework` | board_id*、lot*、side*、location*、expected_revision*、evidence_ref*、note*、work_order*、operator*、completed_at* |
| `ScenarioInput` | request_key*、scenario*、question*、since*、until*、sn、board_id、work_order、equipment_id、use_model |
| `SearchCase` | query*、expected_document_id* |
| `SpeechText` | text* |
| `SyncInput` | as_of |
| `VisualBatch` | title*、request_key*、items* |
| `VisualItem` | inspection_id*、identity* |
| `Waveform` | point_id*、source*、event_id*、occurred_at*、received_at*、unit*、quality*、source_ref*、kind*、sample_rate_hz*、offsets_s*、samples* |

[返回目录](#guide)

<a id="tables"></a>

### 持久化与迁移字典

[Store](gongtu/store.py) 在进入企业迁移前建立基础检测表。[migrate](gongtu/enterprise/schema.py) 按版本处理尚未执行的 SQL，并拒绝比程序更新的库。下表按建表阶段列出空库实测字段，主键列加粗。表内 JSON 的结构由接口模型和写入模块约束。FTS5 的五张内部辅助表由 SQLite 管理，未作为业务表展开。

| 建表阶段 | 表名 | 字段 |
|---|---|---|
| 基础 | `inspections` | **id**、source、event_id、body、evidence_hash、original、preview、created_at |
| 基础 | `reviews` | **inspection_id**、**revision**、body、created_at |
| 基础 | `spi_imports` | **sha256**、filename、original、created_at |
| 基础 | `spi_import_entries` | **sha256**、**inspection_id**、position |
| 基础 | `inspection_workflow` | **inspection_id**、**revision**、step、source、event_id、body、created_at |
| 基础 | `axi_frames` | **inspection_id**、target_id、image_sha256、source、image_id、body |
| 基础 | `axi_locations` | **id**、inspection_id、body、created_at |
| 基础 | `axi_reviews` | **location_id**、**revision**、body、created_at |
| 登记 | `enterprise_migrations` | **version**、applied_at |
| 1 | `staff` | **username**、display_name、role、salt、password_hash、created_at |
| 1 | `staff_sessions` | **token_hash**、username、expires_at |
| 1 | `enterprise_audit` | **sequence**、actor、action、resource、detail、created_at |
| 1 | `knowledge_documents` | **id**、space、title、owner、active_version |
| 1 | `knowledge_originals` | **sha256**、original |
| 1 | `knowledge_versions` | **document_id**、**version**、sha256、filename、source_ref、metadata、processing、state、uploader、created_at、approved_by |
| 1 | `knowledge_chunks` | **document_id**、**version**、**ordinal**、locator、text、vector |
| 2 | `work_batches` | **id**、kind、title、owner、request_key、fingerprint、created_at |
| 2 | `work_items` | **id**、batch_id、position、body、state、attempts、ready_at、lease_until、lease_token、result、error、updated_at |
| 2 | `quality_imports` | **sha256**、stage、source、filename、original、mapping、receipt、created_at |
| 3 | `equipment` | **id**、body、created_at |
| 3 | `equipment_points` | **equipment_id**、**point_id**、body |
| 3 | `equipment_samples` | **source**、**event_id**、equipment_id、point_id、occurred_at、body、created_at |
| 3 | `equipment_maintenance` | **equipment_id**、**work_order**、body、recorded_by、created_at |
| 3 | `equipment_limits` | **id**、**version**、equipment_id、point_id、body、created_at |
| 3 | `alarm_events` | **id**、source、alarm_id、equipment_id、occurred_at、body、created_at |
| 3 | `alarm_actions` | **alarm_id**、**revision**、body、actor、created_at |
| 3 | `equipment_imports` | **sha256**、**kind**、source、filename、original、receipt、created_at |
| 4 | `diagnostic_reviews` | **batch_id**、**revision**、decision、note、actor、created_at |
| 4 | `quality_cases` | **id**、inspection_id、evidence、closed_by、closed_at |
| 4 | `learning_records` | **id**、source_kind、source_key、document_id、document_version、owner、body、created_at |
| 4 | `knowledge_regressions` | **id**、actor、body、created_at |
| 5 | `integration_commands` | **id**、owner、request_key、provider、operation、body、fingerprint、state、revision、approved_by、receipt、created_at |
| 5 | `speech_originals` | **sha256**、original |
| 5 | `speech_records` | **id**、owner、sha256、filename、body、created_at |
| 5 | `speech_confirmations` | **id**、record_id、text、created_at |
| 6 | `source_records` | **source**、**resource**、**record_id**、body、original、fingerprint、event_time、ingested_at |
| 6 | `source_checkpoints` | **source**、cursor、revision、url、updated_at |
| 6 | `source_sync_runs` | **id**、source、actor、started_at、finished_at、receipt |
| 6 | `source_rejected` | **source**、**cursor**、reason、original、received_at |
| 6 | `source_http_log` | **sequence**、source、operation、status、attempt、elapsed_ms、ok、at |
| 6 | `source_mapping_versions` | **source**、**version**、aliases、actor、created_at |
| 6 | `source_webhooks` | **source**、**delivery_id**、fingerprint、body、received_at |
| 7 | `diagnostic_query_runs` | **item_id**、snapshot |
| 7 | `diagnostic_query_pages` | **item_id**、**page**、state、attempts、coverage、payload、error、updated_at |
| 8 | `board_evidence_tasks` | **id**、work_order_id、product_sn、board_id、stage、note、snapshot、actor、created_at |
| 8 | `board_case_links` | **work_order_id**、**product_sn**、**board_id**、**case_source**、**case_id**、actor、created_at |
| 8 | `diagnostic_report_revisions` | **run_id**、root_run_id、parent_run_id、version、actor、evidence、created_at |
| 9 | `knowledge_search` | document_id、version、ordinal、terms |
| 9 | `knowledge_parse_jobs` | **document_id**、**version**、batch_id |
| 9 | `industrial_image_originals` | **sha256**、original、preview、mime、width、height、appearance |
| 9 | `industrial_images` | **id**、image_id、source_system、source_record_id、sha256、metadata、owner、job_id、created_at |
| 9 | `industrial_image_batches` | **id**、owner、request_key、capture_day、title、manifest、created_at |
| 9 | `industrial_image_batch_entries` | **batch_id**、**position**、image_id |
| 9 | `industrial_image_reviews` | **image_id**、**revision**、actor、decision、body、created_at |
| 9 | `knowledge_visual_cases` | **image_id**、**review_revision**、document_id、version |
| 9 | `knowledge_ingest_failures` | **sequence**、item_id、attempt、message、created_at |
| 10 | `decision_process_windows` | **scope_key**、**revision**、body、knowledge_id、knowledge_version、reviewer、created_at |
| 10 | `decision_device_signals` | **id**、equipment_id、point_id、source、event_id、occurred_at、kind、body、digest、actor、created_at |
| 11 | `board_evidence_rounds` | **task_id**、**round**、revision、snapshot、state、assignee、reviewer、due_at、evidence |
| 11 | `board_evidence_actions` | **task_id**、round、**revision**、actor、request_key、body、receipt、created_at |

[返回目录](#guide)

<a id="research"></a>

## 开发版训练与评测索引

以下按版本保留当时的设计、指标和取舍。当前部署组合见[三模态结果](#models)。

[工途智答 · 电子制造文字问答 v13](#text-index) · [工途智答 · Qwen3.5-9B 文本 v14](#v14) · [工途智答 · 文字 v14 首次直答对照](#v14-results) · [电子制造视觉开发封板复盘](#vision-index) · [工途智答最后一个模态 · 音频执行与验收计划](#audio-plan)

<a id="text-index"></a>

### 工途智答 · 电子制造文字问答 v13


2026-12-15　Qwen3.5-9B　[版本清单](docs/text-qa-v13/manifest.json) · [逐条修订索引](docs/text-qa-v13/review-index.tsv) · [实验配置](docs/text-qa-v13/text-config.json) · [离线校验](scripts/verify_text_v13.py)

#### 本轮范围

以电子制造专业知识首答为目标。名称题给名称，比较题交代关键差异，条件影响结论时把条件说清，题目要求一例时只举一例。情境题按已知约束给建议。工单和流程完整性单独验收。

v12 的 224 条训练中已有 213 条单句答案。6 次追加错误都发生在同一句中，单靠截短无法消除。相同权重与 144 道开发题下，原提示、加强停答和单句提示分别答对 126、123 和 124 题。v13 保留原系统提示、训练规模、顺序和验证划分，逐条复核专业事实、必要条件与相关性。

| 来源 | 原样保留 | 变更 | 合计 |
|---|---:|---:|---:|
| 原始训练 T | 32 | 64 | 96 |
| 首批补充 A | 6 | 12 | 18 |
| 后续扩充 B | 29 | 81 | 110 |
| 训练汇总 | 67 | 157 | 224 |
| 仅损失验证 V | 24 | 0 | 24 |

按主要原因归类，改写 46、简化 42、补条件 41、替换 25、纠偏 3。98 条同时改题和答案，2 条只改题，57 条只改答案。索引按训练和验证文件原顺序排列。每行只记录编号、划分、主题、处理方式及问题和答案是否有变更，1 表示变化。24 个主题均有覆盖。上轮 18 项问题关联 59 条练习，覆盖情况与模型实际答对情况分别记录。

#### 校验与使用

在仓库根目录使用 Python 3.12。第一条命令只核对公开索引和配置。第二条供有权访问受控数据包的开发人员使用，核对 5 份文件摘要、逐行编号及数据隔离。脚本不联网，不启动训练。

```sh
python3 -B scripts/verify_text_v13.py
python3 -B scripts/verify_text_v13.py --bundle "$GONGTU_V13_CANDIDATE"
```

公开仓库保留修订索引、参数、文件摘要和校验代码。原始问答、逐条判分、评测题面、内部审批和模型权重分开保管。清单固定的是送审时快照，`training_allowed=false`。后续授权单独绑定该摘要，不修改快照，公开文件不能用作授权。

#### 实验对照

固定官方基座版本见[模型清单](data/electronics-manufacturing/manifests/model_revisions.json)。训练入口使用原始消息格式、秩 32、缩放参数 32、学习率 0.00005、梯度累计 8、种子 3407，1 轮共 28 步。CUDA 单步独立验证后再从基座开始正式训练。使用无检索、无重试的首次直答，按原 120 题加 24 题统一统计，目标至少 142/144。评分以所问知识点和必要条件为准，接受同义回答。

| 阶段 | 答对数 | 直答正确率 |
|---|---:|---:|
| 基座 | 110/144 | 76.39% |
| v11 | 121/144 | 84.03% |
| v12 | 126/144 | 87.50% |
| **v13** | **130/144** | **90.28%** |

#### v13 训练与首答结果

2026-12-15 已完成独立签审、CUDA 单步及回载、从固定基座单独进行的 1 轮 28 步 LoRA 训练和正式适配器回载。16 个目标层均有更新。独立单步权重未续入正式训练。环境为 RTX 4090、PyTorch 2.8.0+cu128、CUDA 12.8。训练损失 2.6754，验证损失 3.0034。v12 验证损失 2.9753，开发首答得分与小样本验证损失变化方向不同，尚需独立验证。

本轮基座首答与上轮逐字一致。v13 在原 120 题答对 108 道，补充 24 题答对 22 道。上次 18 道错题改对 6 道，另有 2 道退步，净增 4 道。仍有 7 道核心错误、3 道缺少必要信息、4 道在答到要点后又加入错误事实。距 142/144 还差 12 道。9 道要求只举一项的题中有 3 道遵守数量要求，该观察与知识得分分开记录。

两组均以 BF16、每批 8 条、贪心解码、关闭思考、最多 384 个新 token 生成，144 条回答均非空且自然结束。按题面语义技术复核，同题同答沿用历史判断。详细指标见 [开发回归汇总](docs/text-qa-v13/metrics.json)。候选清单的签审前状态保留供对照。原服务未切换。

开发题已用于诊断，结果只作开发回归。独立新题与锁定验收卷另计。

[返回目录](#guide)

<a id="v14"></a>

### 工途智答 · Qwen3.5-9B 文本 v14


2026-12-15　电子制造专业知识、基础设备与工艺建议。[上一版](#text-index) · [行级修订索引](docs/text-qa-v14/review-index.tsv) · [比对清单](docs/text-qa-v14/manifest.json) · [两组训练配置](docs/text-qa-v14/text-config.json)

#### 范围

沿用 224 条训练和 24 条损失验证。从 v13 的 224 条中仅修改 7 条，5 条澄清题面，2 条同时澄清问答。其余 217 条原封保留。编号保留为 QA13 以便追踪，版本由清单与文件摘要确定。原题中含修订题，另按旧措辞补测这 7 题。原始 120 道开发题和补充 24 道合计计分，目标至少 142/144。各题只计首次直答，不拼接不同模型的正确答案。

公开版提供训练、推理、核验代码和无正文的索引。训练及评测输入与独立授权仅在受控环境使用。公开清单的 training_allowed 保持 false，单独下载公开文件不能启动训练。Mac 保留开发评测判据，私有云只接收开发题面和共用提示。训练、验证、开发、最终验收相互隔离。

#### 为什么不继续加轮

v13 一、二、三轮训练原题分别通过 165、176、179 道，同一套开发题通过 130、122、125 道。三轮相对一轮，训练原题改对 26 道，其中 20 道来自此前的追加错误，原 27 道核心错误只改对 4 道。验证损失从 3.0034 降至 2.4086，开发正确率未同步提高。轮数对照的学习率衰减周期也随总步数变化，不能单据此判定过拟合。

#### v14 的比较

使用[固定基座](https://huggingface.co/Qwen/Qwen3.5-9B/tree/c202236235762e1c871ad0ccb60c8ee5ba337b9a)的权重索引及实际模块名核对结构。A 沿用 8 个完整注意力层上的 q_proj 和 v_proj，16 个投影均使用 rank 32、alpha 32。B 保留这些投影，再为其余 24 层的 linear_attn.out_proj 分别设置 rank 8、alpha 8，总计 40 个投影。两组维持 alpha/rank 为 1。B 同时增加参数数量，无法单独区分参数容量和位置。分模块配置见 [PEFT 的 rank_pattern 与 alpha_pattern 说明](https://huggingface.co/docs/peft/v0.22.0/package_reference/lora)。

两组都从基座独立训练 1 轮，单卡批量 1、累计 8、28 步、初始学习率 5e-5、线性衰减、dropout 0、种子 3407。以模块名和种子确定初始 A 矩阵，B 矩阵置零。保存初值摘要和实际样本顺序，逐项比较。历史 v13 的初始化时机不同，跨版本差异不能全部归给 7 条修订。

回答使用 BF16、原提示、贪心、关闭思考、批量 8 和最多 384 个新 token。单独在 224 条参考答案上测下一词元、首词元和结束符命中。使用参考前文会改变任务，诊断指标不代替自由生成正确率。同义或正确补充可通过，专业错误、必要要点缺失、错误补充、空答和截断均保留。主要比较开发题净增量、核心错误和原对题退步。

#### 复现入口

在仓库根目录执行 `python -B scripts/verify_text_v14.py` 检查公开版本。拥有受控输入时加 `--bundle` 及受控目录路径校验内容。正式运行另需独立训练目录、同一份公开清单、经核验的本地基座、签审与三端核验记录。训练工具通过项目 signed_inputs 检查训练和损失验证，监督仅包含答案与结束符。

- [训练入口](scripts/text_v14_train.py)在独立目录执行 B 组单步，再独立执行 A、B 两组。单步仅检查，不参与计分。
- [评测入口](scripts/text_v14_eval.py)从正式文件回载，校验基座、适配器及每个投影的更新，先输出无参考的首答再进行有参考的诊断。
- [校验入口](scripts/verify_text_v14.py)绑定 v14 清单摘要及 248 行索引，独立检查题组分离和输入文件。

[返回目录](#guide)

<a id="v14-results"></a>

### 工途智答 · 文字 v14 首次直答对照


2026-12-15　[输入与训练设计](#v14) · [汇总指标](docs/text-qa-v14/metrics.json) · [签审版本的公开清单](docs/text-qa-v14/manifest.json)

**两组均未达到 98%。保留 v13 一轮作为开发基线，v14 A 作为后续参数对照。** v14 B 的验证损失更低，但开发准确率下降了 5.56 个百分点。维持现有服务。

#### 同一基座独立训练

| 方案 | 可训练参数 | 更新步数 | 损失验证 | 训练原题首次直答 | 开发回归首次直答 | 基础选择与建议 |
|---|---:|---:|---:|---:|---:|---:|
| v13 一轮 | 4,456,448 | 28 | 3.0034 | 165/224（73.66%） | 130/144（90.28%） | 13/16 |
| v14 A | 4,456,448 | 28 | 2.9950 | 171/224（76.34%） | 130/144（90.28%） | 13/16 |
| v14 B | 6,029,312 | 28 | 2.8747 | 171/224（76.34%） | 122/144（84.72%） | 10/16 |

A 用 16 个完整注意力投影，B 增加 24 个线性注意力输出投影。实测两组共同投影的初值摘要相同，训练顺序逐项一致，每组均遍历 224 条样本一次。学习率均从 5e-5 线性衰减，使用同样的 28 次更新。每组重新加载该组的正式适配器，自由首答 144 道开发题、224 道训练原题，再补测 7 道旧措辞。两组共 750 条回答均非空、自然结束。开发按原 120 道和补充 24 道合计，至少通过 142 道。旧措辞和训练题都不计入开发分母。基础选择与建议为训练原题子集。

| 方案 | 原题核心错误 / 缺项 / 追加错误 | 开发核心错误 / 缺项 / 追加错误 | 开发较 v13 一轮改对 / 退步 |
|---|---:|---:|---:|
| v13 一轮 | 27 / 9 / 23 | 7 / 3 / 4 | — |
| v14 A | 25 / 8 / 20 | 7 / 2 / 5 | 0 / 0 |
| v14 B | 23 / 11 / 19 | 12 / 3 / 7 | 1 / 9 |

#### 哪些进步能够保留

- 217 道原样保留题，历史一轮、A、B 分别通过 164、166、167 道。7 道修订题，A 通过 5 道，B 通过 4 道。给这两组换回 7 道旧问法后均只通过 1 道。该题在两组的新问法下都失分。旧问法存在本次修订试图消除的歧义，只用于诊断。
- A 与 B 的原题总分相同。B 改对 11 道，也失去 11 道。A 的 14 道开发失分与历史一轮完全重合。B 的开发平均回答从 A 的 29.40 字符降到 23.58 字符，专业核心错误增加了 5 道。更短的回答未带来更高正确率。
- v13 既往三种轮数都答错且本次保留原文的 25 道原题中，A、B 各只修复 1 道，修复的题不同。此前持续失分的 9 道开发题均未改对。

#### 参考答案对训练产生了什么作用

独立生成完成后才进行诊断。用同一套训练参考答案逐步给出正确前文，检查模型能否预测下一词元。基座列来自在 A 组运行中停用适配器的前向计算。未把这些诊断当作基座自由首答。

| 诊断 | 基座 | A | B |
|---|---:|---:|---:|
| 正文词元首选命中 | 1460/3385 | 1610/3385 | 1661/3385 |
| 参考答案首词元命中 | 55/224 | 63/224 | 66/224 |
| 参考答案末尾结束符命中 | 171/224 | 221/224 | 223/224 |
| 正文平均负对数似然 | 3.1362 | 2.5654 | 2.4710 |

在上述持续失分的 25 道原题上，两组逐题的参考正文损失均低于基座，独立回答仍各错 24 道。参考答案获得更高概率，模型从自己生成的前文继续作答时仍可能选错术语或原理。首词元可能只是普通起句，同义表达也会产生不同词元。诊断不能直接衡量知识记忆率。

#### 判断与下一步

本轮不扩大适配范围。下一项建议只对照学习率变化方式，保留 A 的数据、初始化、顺序和步数。当前第 28 步学习率只有第 1 步的约 1/28，前期也存在持续错题。可以用相同学习率总和的恒定值约 2.5893e-5 对照，再根据各阶段题目得失决定是否值得调整。这只是待验证方案。

每组一个种子，B 同时改变投影位置和容量。v13 与 v14 的初始化方式有差异，不能将跨版增量全部归给修订。144 道题已反复用于开发，是回归集。按题意接受同义和正确补充，专业错误、必要缺项和错误补充不通过。结果为本地逐题技术复核，未经过独立行业专家复签。未使用检索、锁定卷或线上服务切换。

首次 CUDA 单步完成后，回载脚本对输入返回值的数量假设有误。修正并核验配置后，复用同一份已校验单步权重回载，正式两组从基座独立训练。未从单步权重继续训练。

[返回目录](#guide)

<a id="vision-index"></a>

### 电子制造视觉开发封板复盘


工途智答视觉阶段在三份固定开发卷上得分 **127/129（98.45%）**，达到合计 98% 的阶段目标。旧 53 张为 52/53，前一批 38 张为 38/38，另取 38 张为 37/38。分项为焊点 36/37、全板 16/16、异常定位 75/76。最后一轮改对两张正常裸板，新增退步 0 张，旧卷 18 张实拍真桥连均保留正确。待复核计入分母。

这个成绩来自**开发卷上的固定证据流程，部分参照由人工确定**。此前冻结方案在另取的独立 50 张上为 38/50，当时的同卷复测也为 38/50。最终开发版本的独立泛化和自动获得参照仍需单列验收。

#### 验证过的提升路径

| 阶段 | 结果与学到的东西 |
| --- | --- |
| 可判读性和标签 | 先不看标签审 112 张，再核对来源、成像条件、标注和用途。利用同件不同光照与取景处理遮挡、反光、失焦和过暗。争议或不可判样本隔离。正式分母按图及实体组，近重复、多光照和换序只做诊断。 |
| 权重对照 | 同一 53 张上，基座 36/53、旧末版 40/53、另训小包 36/53。加裸板专项到 41/53，焊点专项再训仍是 41/53。框专项出框由 2/8 提升至 5/8，但两卷综合 76/91 降至 74/91。主 LoRA 与候选框 LoRA 保持分工。 |
| 选项偏差 | 同图换序时，模型可能固定字母并改变语义。改为先看图判桥连或分隔，再映射选项，旧卷从 41/53 到 46/53。语义稳定性需与准确率一起测。 |
| 图像增强 | 全局附提亮、放大或两者叠加都使整卷掉分。只给可触发的暗色焊点加温和提亮副图，得到 48/53。裸板先取原图点与局部框，再投回原图计算区域，得到 52/53。 |
| 第一次跨图批次检验 | 独立 50 张为 38/50，典型错误是正常焊点误报和裸板漏检。低分辨率触发条件遗漏了尺寸更大的误报，已有框也可能因位置不同或旧路径只校正已判异常而没有发挥作用。后续规则用另取的开发图迭代。 |
| 先限定复判，再逐步收敛 | 一次全局改判曾把旧卷 18 张真桥连都判成分隔。改为局部和同源母图两尺度互证，再用点框共识、真实跨隙线、规则孔缘和连通铜线抑制误报。第一批 38 张开发卷由 24/38 逐步到 27/38、29/38、38/38，旧卷保持 52/53。 |
| 拟合金属对 | 先找到题目中的同一对端子，在其内侧范围判断有没有贯通间隙，排除旁边暗带、丝印和公共外壳。后一批另取 38 张中改对四张焊点误报。实拍真桥连、人工细连接和降采样压力测试分别统计。 |
| 裸板细节与正常参照 | 分块找缺陷，把候选框投回原图。依据细铜颈、同板规则孔或相邻平直线判断铜连、孔内外观异常和线边凸出。大范围直接提示会把 14 张原本正确的正常裸板转待复核，因此需要可重复的物理证据。仅凭框位置、色泽或一句模型描述不能认定缺陷。 |
| 最后清理误报 | 后一批 38 张从 28/38 经配对焊点和裸板局部复判升到 35/38。最后在同一 T 形导体的对称圆角和同板重复焊盘上找到正常参照，修复两次错误的点定位升级，达到 37/38。还有一张暗斑与孔状结构无法区分，保留待复核。 |

#### 可复用的执行约定

1. **冻结输入和评分再改动。** 按来源板号、字节和像素指纹处理重复，先固定图、题、评分键和匹配口径。弃答或待复核占分母，按三类正确图数之和除以全部图数。
2. **用反例守住收益。** 暗图、真桥连、正常孔、边缘区和不同方向必须回归。记录修复、退步、漏检、误报、错区、待复核和无效输出。单道图改好后，验证相邻正常结构是否被误判。
3. **把可解释证据绑定到对象与坐标。** 每个点或框记录原图映射。正常参照管理所属板、相同结构、取景边界与对齐方式。通过换序检查模型是否在描述同一对象。原生像素可验证的连接或边缘变化优先留证据，电气导通、材料成分或工艺处置另有验收依据。
4. **区分推理来源。** 标明整卷新推理、仅触发分支重跑、归档证据回放与人工参照的参与范围。主 LoRA、辅助 LoRA、分支规则、变换参数与逐题输出均应绑定可核对版本。
5. **分离开发和独立验收。** 开发分只描述迭代过的固定卷。独立验收使用事先封存的新板、固定入口、冻结评分键与首次输出。公开保留方法、聚合分数和边界，逐图输入、真值和具有用途限制的材料按其授权归档。

下一阶段的 [音频执行计划](#audio-plan)沿用固定基线、分层回归及盲卷规则。

[返回目录](#guide)

<a id="audio-plan"></a>

### 工途智答最后一个模态 · 音频执行与验收计划

> 原计划已执行到 v8。当前结果见[三模态成绩](#models)。


音频阶段包含 **ASR 语音识别**和 **TTS 语音播报**。执行顺序为环境核对、冻结现场转写基线、建立播报基线，再验证「说话 → 核对转写 → 现有问答 → 播报」的完整链路。文字和视觉沿用各自已经封板的开发版本。本文是开工计划，音频跑分与权重更新随后按阶段登记。

#### 1. 现有基线与固定候选

| 项目 | 有效的已有证据 | 本阶段第一项验证 |
| --- | --- | --- |
| 云端普通话 ASR | Qwen3-ASR-1.7B 的 AISHELL-1 开发评估为 120 条、4 位说话人，中文字符错误率 0.50%，规范化整句 112/120。 | 在既定冻结版本上建立真实场景的术语、数字与单位基线。 |
| Mac 本地 ASR | 8-bit 后端的 THCHS-30 本地锁定结果为 50 条，CER 2.04%，规范化整句 27/50。 | 本地流程用于采集、听校、界面核对。跨后端比较使用相同输入与独立回执。 |
| 现场语音 | 已有 24 条现场采词提示、空白登记模板和 100 条合成候选。 | 先获取有用途记录的实录及逐条人工参考稿。合成、公共普通话和现场数据分别计分。 |
| TTS | 已有处理器核对记录。 | 在独立云端环境用固定官方音色完成首个可回听 WAV，记录模型、实测采样率、生成耗时及显存。 |

ASR 使用项目已核对的 `Qwen/Qwen3-ASR-1.7B` 修订 `7278e1e70fe206f11671096ffdd38061171dd6e5`。官方 SFT 输入是 WAV 与其转写组成的 JSONL，现场数据由项目清单转换。LoRA 的目标模块、反传、保存与重新加载须在该模型上验证。[固定 ASR 模型](https://huggingface.co/Qwen/Qwen3-ASR-1.7B/tree/7278e1e70fe206f11671096ffdd38061171dd6e5) · [官方 ASR 训练入口](https://github.com/QwenLM/Qwen3-ASR/tree/main/finetuning)

TTS 候选为 `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` 修订 `0c0e3051f131929182e2c023b9537f8b1c68adfe`。首轮用模型支持的预设中文音色和 `generate_custom_voice`，并保存原正文、实际送去播报的内容及配置。[固定 TTS 模型](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice/tree/0c0e3051f131929182e2c023b9537f8b1c68adfe) · [官方调用示例](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice#custom-voice-generate)

#### 2. 数据准备和冻卷

- **Mac 保存原始录音和听校稿。** 一条登记关联匿名说话人、会话、噪声场景、设备或麦克风、录音分段、原始稿、评分稿、标准术语、数字与单位真值、SHA-256、许可用途及拆分。送入 ASR 的统一副本采用 16 kHz 单声道 PCM WAV，原始录音另存。语音端点裁切前后均保留样本关系。
- **第一个采集批次做摸底。** 计划约 10 名获授权说话人、每人约 20 条，覆盖正常办公室、产线背景、麦克风距离和语速差异。以说话人隔离训练与开发，连同同一会话、同原件和近重复脚本一起划分。锁定验收另纳入未参与优化的说话人和会话。首批数量不足时照实报告各桶分母，训练和验收结论按实际覆盖给出。
- **术语和风险句分层。** 覆盖 PCBA、SMT、SPI、AOI、AXI、ICT、FCT、MES、QMS，含字母逐读、中英混读、位号、设备型号、故障码、上下限、正负号、小数、温度、电压、电流、尺寸和单位。另保留静音、非语音噪声、截断和多说话人干扰，以检查幻觉、缺字及失败提示。
- **评分规则先定再盲推理。** 原稿与规范化稿并存。预先冻结可等价的简繁、空白、标点和术语写法，型号中的字符顺序、数字符号、量级及单位保留严格语义。参考稿分开存放，推理包只装获准的输入。首次输出、失败、弃答、计分前后摘要与回退路径都进入运行回执。

#### 3. ASR 顺序、门槛和对照

| 顺序 | 工作和交付 | 可进入下一步的证据 |
| --- | --- | --- |
| A0 | Mac 数据登记和听校，云端 ASR 环境锁定 | 授权和分组可追溯，输入、真值及版本摘要一致，模型身份、权重、环境和解码配置入档。 |
| A1 | 跑固定基座的现场开发卷 | 保存首答、置信或失败信息。按术语、型号、数值单位、噪声和语速拆错，通用普通话历史结果单报。 |
| A2 | 验证最小术语上下文与显式确认流程 | 同一卷比较基座、术语提示和上下文限制，记录新增误识别和静音凭空输出。对不能确认的术语显示原转写供核对。领域适配只在可复现短板存在时进入 A3。 |
| A3 | 给有授权的数据做领域适配对照 | 已验证目标模块、CUDA 单步、保存回载与可复现推理。比较相同数据和解码条件下的基座及候选。保留提示版本与权重版本的独立分数。 |
| A4 | 冻结候选，跑现场锁定卷 | 同一批首次结果统一评分，按声学条件拆分，输出错误行、改对和退步。 |

建议将 **≥98%** 设为现场锁定卷约定术语的逐次命中率目标，报告正确/参考术语次数并列出凭空插入的专业词。建议让锁定卷至少包含 200 次术语出现，覆盖至少 4 位未参与优化的说话人。同步报告字符错误率 `(替代+删除+插入)/参考字符`、整句匹配、型号和数字单位整项准确率、失败或弃答、静音误出文本、实时率及延迟。关键量值翻号、量级改变或单位变更逐条复核。未经确认的语音结果以可编辑文本交给用户核对后再提交到问答。

#### 4. TTS 顺序、门槛和对照

1. **先用预设音色做最小链路。** 语音合成使用独立环境，固定一个中性清晰的中文音色、语速风格和生成设置。验证单句和短批，保存可读 WAV、试听与生成日志。
2. **冻结 30 句开发试播。** 工艺短答、型号和数字单位、预警及操作确认各 10 句。为缩写、字母串、型号、序号、故障码、正负号、小数和计量单位建立书写与朗读对照。显示原文和实际播报文本的对应关系可追溯。通过对比检查提示、读音展开和分段带来的收益与退步。
3. **再用独立 30 句做听验。** 包含未参与选择音色或读音规则的词和句式。听验以人工复核为准，分别记录完整性、错读、漏读、重复、截断、停顿及数字和单位实读。ASR 回听用于辅助排查。关键型号、阈值、正负号或单位有错读时，先修短句和读音规则，再同句对照。锁定听验的关键项要求完整准确，常规项报告合格率及分母。
4. **完成可停止和可回退的播放。** 检查浏览器播放、连续短句、停止、片段接续、并发请求、超时、失败提示和重试。留首段可播放延迟、总时延、输出采样率、显存和合成失败数。音频不可用时可继续看文字。历史 Mac 本机发声与云端 TTS 单列。

#### 5. 三端职责与整链验收

| 位置 | 交付 |
| --- | --- |
| Mac | 采集及听校台账、审批、原件与脱敏映射、开发和锁定评分键、播放核对页、失败与回退记录。 |
| GPU 云端 | ASR / TTS 分环境运行，按批准输入推理、适配或合成。保存权重修订、环境锁、首答、耗时、显存和可授权回传的产物摘要。先逐个加载，再按实测资源验证并驻或按需加载。 |
| GitHub | 可公开的执行计划、接口数据形状、处理与评测源码、合成或授权示例、聚合结果与复现说明。现场原声、转写原件、锁定参考和私有产物按获准用途由项目维护。 |

整链走查至少包含正常问答、低置信转写修正、单位核对、噪声或空语音、TTS 中断、超时回退与连续两次请求。模型回复和 TTS 播报逐项对上术语、数字及单位。记录各段和全程时延、失败和恢复。文字和视觉继续做既有联调保护，开发回放与以后独立验收分别归档。进入交付前冻结具体修订、接口和评分口径并保存首轮独立结果。

[返回目录](#guide)

<!-- gongtu-public-end -->
