import {knowledgeCenter} from "./knowledge-center.js?v=070";
import {decisionCenter} from "./decision.js?v=072";

export const platformLabels = {
  dashboard: "制造运营驾驶舱",
  assistant: "AI 智能助手", process: "制造工艺中心", inspection: "质量检测中心",
  equipment: "设备运维中心", alarms: "智能预警中心", knowledge: "企业知识中心",
  tasks: "Agent 任务中心", "evidence-work": "异常补证工作队列", integrations: "企业系统集成", audit: "权限和审计管理"
};

const roles = {viewer: "查阅", operator: "操作", reviewer: "审阅", admin: "管理"};
const jobStates = {queued: "待处理", running: "处理中", succeeded: "已生成", failed: "失败"};
const documentStates = {draft: "草稿", approved: "已审核", published: "已发布", rejected: "退回", retired: "已失效"};
const severity = {info: "提示", minor: "轻微", major: "严重", critical: "紧急"};
const types = {
  placement: "贴片机", printer: "印刷机", spi: "SPI", aoi: "AOI", xray: "X-Ray", reflow_oven: "回流炉",
  motor: "电机", fan: "风机", inverter: "变频器", cabinet: "配电柜", ups: "UPS", transformer: "变压器"
};
const metrics = {
  voltage: "电压", current: "电流", temperature: "温度", power: "功率", load: "负荷",
  speed: "转速", vibration: "振动", pressure: "压力", flow: "流量", alarm_state: "报警状态"
};
const diagnosticRoutes = {
  process: "工艺分析", image: "图片检测", equipment: "设备诊断", alarm: "报警分析",
  knowledge: "知识查询", trace: "质量追溯", maintenance: "维修建议", alert: "预警处理"
};

export function createPlatform({request, create, navigate, onAuth}) {
  const $ = (id) => document.getElementById(id);
  const content = $("platform-content"), actions = $("platform-actions"), status = $("platform-status");
  const form = $("enterprise-form"), dialog = $("enterprise-dialog");
  const basket = new Map();
  let actor = null, current = "", routeParams = {}, generation = 0, submission = null;
  const canWrite = () => actor && actor.role !== "viewer";
  const canReview = () => actor && ["reviewer", "admin"].includes(actor.role);
  const path = (url) => "/api/platform" + url;
  const get = (url) => request(path(url));
  const post = (url, body) => request(path(url), {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
  });
  const upload = (url, body) => request(path(url), {method: "POST", body});
  const query = (value) => new URLSearchParams(Object.fromEntries(Object.entries(value).filter(([, v]) => v !== null)));
  const stages = ["SPI", "AOI", "AXI", "ICT", "FCT"];
  const boardIdentity = ({work_order_id, product_sn, board_id}) => ({work_order_id, product_sn, board_id});
  const rowStatus = {
    available: "有记录", not_found: "暂无记录", pending: "待处理", awaiting_evidence: "待补证",
    evidence_available: "已有新增证据", pass: "通过", fail: "未通过", accepted: "已接受",
    confirmed_defect: "已确认缺陷", false_call: "人工排除", reinspect: "需复检", closed: "已结案",
    needs_evidence: "需要补证", inconclusive: "证据不足"
  };
  const localTime = (value) => value ? new Date(value).toLocaleString("zh-CN", {hour12: false}) : "";

  function note(text, failure = false, element = status) {
    element.textContent = text;
    element.hidden = !text;
    element.classList.toggle("failure", failure);
  }
  function action(text, click, css = "button secondary") {
    const button = create("button", text, css);
    button.type = "button";
    button.addEventListener("click", async () => {
      try { await click(); } catch (error) { note(error.message, true); }
    });
    return button;
  }
  function card(title) {
    const el = create("section", undefined, "card platform-card");
    el.append(create("h2", title));
    return el;
  }
  function entry(parent, title, info, button) {
    const row = create("div", undefined, "platform-entry");
    const text = create("div");
    text.append(create("strong", title));
    if (info) text.append(create("small", info));
    row.append(text);
    if (button) row.append(button);
    parent.append(row);
  }
  function report(value) {
    return create("pre", typeof value === "string" ? value : JSON.stringify(value, null, 2), "platform-report");
  }
  function evidenceDetails(value) {
    const panel = create("details");
    panel.append(create("summary", "查看结构化证据"), report(value));
    return panel;
  }
  function columns(root, left, right) {
    const grid = create("div", undefined, "platform-layout");
    grid.append(left, right);
    root.append(grid);
  }
  function openForm(title, fields, send, button = "保存", after = null) {
    $("enterprise-dialog-title").textContent = title;
    $("enterprise-fields").replaceChildren(...fields.map(([key, label, type = "text", value = "", optional = false]) => {
      const element = create("label", label);
      const input = create(typeof type === "object" ? "select" : type === "textarea" ? "textarea" : "input");
      input.name = key;
      input.required = !optional && type !== "checkbox";
      if (typeof type === "object") {
        if (optional) input.append(new Option("不选择", ""));
        for (const [code, text] of Object.entries(type)) input.append(new Option(text, code));
      } else if (type === "textarea") {
        input.rows = 3;
        input.maxLength = 5000;
      } else {
        input.type = type === "files" ? "file" : type;
        if (type === "files") input.multiple = true;
        if (type === "number") input.step = "any";
        if (type === "text") input.maxLength = 100;
        if (type === "password") input.autocomplete = "current-password";
      }
      if (value !== "") input.value = value;
      element.append(input);
      return element;
    }));
    $("enterprise-submit").textContent = button;
    note("", false, form.querySelector(".form-message"));
    submission = {send, after};
    dialog.showModal();
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!submission) return;
    const {send, after} = submission, button = $("enterprise-submit");
    button.disabled = true;
    try {
      const values = new FormData(form);
      const body = Object.fromEntries([...values].map(([key, value]) => [
        key, typeof value === "string" ? value.trim() || null : value
      ]));
      const result = await send(body, values);
      dialog.close();
      if (after) await after(result);
    } catch (error) {
      if (dialog.open) note(error.message, true, form.querySelector(".form-message"));
      else note(error.message, true);
    } finally { button.disabled = false; }
  });
  async function session() {
    actor = (await get("/session")).actor;
    $("staff-label").textContent = actor ? actor.display_name + " · " + roles[actor.role] : "登录";
    onAuth(Boolean(actor));
  }
  function login() {
    openForm("登录企业工作台", [["username", "账号"], ["password", "口令", "password"]],
      (_, raw) => post("/session", Object.fromEntries(raw)), "登录", async () => {
        await session();
        if (current) await open(current, routeParams);
        else await navigate("dashboard");
      });
  }
  $("staff-session").addEventListener("click", () => {
    if (!actor) { login(); return; }
    openForm("退出当前账号", [], () => post("/session/logout", {}), "退出", async () => {
      basket.clear();
      $("batch-selection").textContent = "0";
      await session();
      await navigate("assistant");
    });
  });

  async function knowledge(root, toolbar) {
    const data = await get("/knowledge");
    toolbar.append(action("专业空间", () => open("knowledge")));
    const left = card("专业空间"), right = card("知识版本");
    columns(root, left, right);
    function uploadKnowledge(doc) {
      openForm(doc ? "上传新版本" : "上传知识原件", [
        ["space", "专业空间", data.spaces, doc?.space || ""], ["title", "标题", "text", doc?.title || ""],
        ["source_ref", "来源或文档编号"], ["source_version", "来源版本"], ["published_date", "发布日期", "date"],
        ["acquired_date", "获取日期", "date"], ["license", "许可证或使用授权"],
        ["kind", "资料类型",
          {document: "资料", inspection_report: "检测报告", maintenance_order: "维修工单"}],
        ["process_ref", "关联工序", "text", "", true], ["device_ref", "关联设备", "text", "", true],
        ["equipment_model", "设备型号", "text", "", true], ["factory_id", "工厂", "text", "", true],
        ["product_model", "适用产品型号", "text", "", true], ["recipe_revision", "适用配方版本", "text", "", true],
        ["line_id", "产线", "text", "", true], ["product_sn", "产品 SN", "text", "", true],
        ["source_system", "来源系统", "text", "", true],
        ["visibility", "可见范围", {shared: "工作区共享", restricted: "仅负责人和审阅人员"}],
        ["inspection_id", "已复判检测记录 ID（图像）", "text", "", true], ["file", "原件", "file"]
      ], (values, body) => {
        const {file, ...metadata} = values;
        metadata.document_id = doc?.id || null;
        const data = new FormData();
        data.append("metadata", JSON.stringify(metadata));
        data.append("file", body.get("file"));
        return upload("/knowledge-center/documents", data);
      }, "归档并排队解析", (item) => show(item.id, item.versions[0].version));
    }
    async function show(id, which) {
      if (!right.isConnected) {
        root.replaceChildren();
        columns(root, left, right);
      }
      const prefix = "/knowledge/" + encodeURIComponent(id);
      const doc = await get(which ? prefix + "/versions/" + which : prefix);
      const version = which || doc.active_version || doc.versions[0]?.version;
      if (!which && version) { await show(id, version); return; }
      const row = doc.versions.find((item) => item.version === version);
      right.replaceChildren(create("h2", doc.title));
      if (!row) return;
      right.append(create("p", data.spaces[doc.space] + " · v" + version + " · " + documentStates[row.state]));
      right.append(create("p", "来源 " + row.source_ref));
      right.append(create("p", [doc.id, row.metadata.source_version, row.metadata.license,
        row.metadata.published_date, row.metadata.acquired_date].filter(Boolean).join(" · "), "muted"));
      const processing = row.processing.job;
      right.append(create("p", row.processing.status === "ready" ? "提取方式 " + row.processing.method :
        (processing ? jobStates[processing.state] + " · " + (processing.error || "已保全原件") : row.processing.message)));
      const controls = create("div", undefined, "detail-actions");
      const original = create("a", "下载原件", "button secondary");
      original.href = path(prefix + "/versions/" + version + "/original");
      original.download = "";
      controls.append(original, action("刷新解析状态", () => show(id, version)));
      if (processing?.state === "failed" && canWrite()) controls.append(action("重试解析", async () => {
        await post("/tasks/" + processing.batch_id + "/retry", {}); await show(id, version);
      }));
      if (canWrite() && (canReview() || actor.username === doc.owner) &&
          !["alarm_card", "visual_case", "experience"].includes(row.metadata.kind)) {
        controls.append(action("上传新版本", () => uploadKnowledge(doc)));
      }
      if (canReview() && actor.username !== row.uploader) {
        const options = {draft: [["approve", "通过审核"], ["reject", "退回"]], approved: [["publish", "发布"]],
          published: [["retire", "设为失效"]], retired: [["rollback", "回退到此版本"]]};
        for (const [decision, label] of options[row.state] || []) {
          if (decision === "approve" && row.processing.status !== "ready") continue;
          controls.append(action(label, () => openForm(label, [["reason", "审核依据", "textarea"]],
            (item) => post(prefix + "/versions/" + version + "/decision", {
              action: decision, expected_active: doc.active_version, reason: item.reason
            }), label, () => show(id, version))));
        }
      }
      right.append(controls);
      for (const item of doc.versions) entry(right, "v" + item.version + " · " + documentStates[item.state], item.filename,
        action("查看 v" + item.version, () => show(id, item.version), "text-button"));
      if (row.processing.manual) right.append(action("查看原手册", () =>
        show(row.processing.manual.document_id, row.processing.manual.version), "text-button"));
      for (const part of (doc.chunks || []).slice(0, 12)) right.append(create("p", part.locator, "muted"), report(part.text));
    }
    function listings(selected) {
      left.replaceChildren(create("h2", "专业空间"));
      const select = create("select");
      select.setAttribute("aria-label", "筛选专业空间");
      select.append(new Option("全部空间", ""));
      for (const [key, label] of Object.entries(data.spaces)) select.append(new Option(label, key));
      select.value = selected;
      select.addEventListener("change", () => listings(select.value));
      left.append(select);
      const docs = data.documents.filter((item) => !selected || item.space === selected);
      if (!docs.length) left.append(create("p", "该空间暂无可见文档。", "muted"));
      for (const doc of docs) entry(left, doc.title, data.spaces[doc.space], action("查看 " + doc.title, () => show(doc.id), "text-button"));
    }
    toolbar.append(action("检索已发布知识", () => openForm("检索已发布知识", [
      ["q", "关键词"], ["space", "空间", data.spaces, "", true], ["mode", "检索方式",
        {hybrid: "混合", full_text: "全文", keyword: "关键词", vector: "向量"}],
      ["equipment_model", "设备型号", "text", "", true], ["device_ref", "设备编号", "text", "", true],
      ["process_ref", "工序", "text", "", true], ["factory_id", "工厂", "text", "", true],
      ["line_id", "产线", "text", "", true], ["product_sn", "产品 SN", "text", "", true],
      ["source_system", "来源系统", "text", "", true], ["source_version", "来源版本", "text", "", true],
      ["since", "开始时间（带时区）", "text", "", true], ["until", "结束时间（带时区）", "text", "", true]
    ], (input) => get("/knowledge/search?" + query(input)), "检索", (result) => {
      if (!right.isConnected) { root.replaceChildren(); columns(root, left, right); }
      right.replaceChildren(create("h2", "检索结果"));
      if (!result.results.length) right.append(create("p", "没有命中。", "muted"));
      for (const item of result.results) entry(right, item.title + " · v" + item.version, item.source_ref + " · " + item.locator,
        action("查看来源", () => show(item.id, item.version), "text-button"));
    })));
    if (canWrite()) {
      toolbar.append(action("生成经验候选", () => openForm("基于既有证据生成经验候选", [
        ["source_kind", "来源类型", {closed_quality_case: "已关闭质量案件", confirmed_maintenance: "已确认维修",
          retested_fault: "已完成复测案例", reviewed_process_anomaly: "已审核工艺异常",
          demo_quality_case: "DEMO 质量结案", demo_maintenance: "DEMO 维修案例"}],
        ["source_id", "案件 ID、维修工单号、复测源编号或诊断 Run"], ["equipment_id", "维修所涉设备", "text", "", true],
        ["title", "候选标题"], ["supporting", "支持证据（逐行）", "textarea"],
        ["process_ref", "关联工序", "text", "", true], ["confirmed_cause", "人工核对的原因", "textarea", "", true],
        ["measures", "人工核对的措施（逐行）", "textarea", "", true],
        ["contrary", "反向证据（逐行）", "textarea", "", true], ["unknown", "尚缺信息（逐行）", "textarea"]
      ], (item) => {
        const lists = {};
        for (const key of ["supporting", "contrary", "unknown", "measures"]) lists[key] = item[key]?.split("\n").map((row) => row.trim()).filter(Boolean) || [];
        return post("/learning", {...item, ...lists});
      }, "生成草稿", (item) => show(item.document.id, item.document.versions[0].version))));
      toolbar.append(action("上传专业文档", () => uploadKnowledge(), "button primary"));
    }
    if (canReview()) toolbar.append(action("执行检索回归", () => openForm("检索回归", [
      ["query", "固定问题"], ["expected_document_id", "预期来源文档 ID"]
    ], (item) => post("/knowledge/evaluate", {cases: [item]}), "验证", (result) => {
      if (!right.isConnected) { root.replaceChildren(); columns(root, left, right); }
      right.replaceChildren(create("h2", "检索回归结果"), report(result));
    })));
    const center = knowledgeCenter({root, toolbar, get, post, upload, query, path, openForm, action, card, entry, create,
      evidenceDetails, canWrite, canReview, actor, jobStates, localTime, show, note});
    listings("");
    await center.summary();
  }

  function mappedImport() {
    if (!actor) { login(); return; }
    openForm("导入 SPI / AOI 设备导出", [
      ["stage", "工序", {SPI: "SPI", AOI: "AOI"}], ["source", "设备来源"],
      ["mapping", "字段映射 JSON（目标字段对应源列名）", "textarea", "", true], ["file", "CSV、XLSX 或 JSON", "file"]
    ], (item, body) => {
      const data = new FormData();
      data.append("mapping", JSON.stringify({source: item.source, stage: item.stage, fields: item.mapping ? JSON.parse(item.mapping) : {}}));
      data.append("file", body.get("file"));
      return upload("/quality/imports", data);
    }, "导入", (result) => {
      if (current) note("导入完成，新建 " + result.created + " 条，已存在 " + result.existing + " 条。");
      else {
        $("ledger-message").hidden = false;
        $("ledger-message").textContent = "导入完成 · " + result.created + " 条新记录";
        navigate("inspection");
      }
    });
  }
  async function process(root, toolbar, params) {
    const time = {since: demoSince, until: demoUntil};
    const decision = decisionModule(root, toolbar);
    if (params.work_order_id || params.product_sn || params.board_id || params.diagnostic_run_id) {
      await boardWorkflow(root, params);
      toolbar.append(action("同板视觉比较", () => decision.askVisual({
        work_order: params.work_order_id, sn: params.product_sn, board_id: params.board_id, ...time
      })));
      toolbar.append(action("重新查询产品", () => navigate("process")));
      return;
    }
    decision.processTools(time);
    toolbar.append(action("DEMO 产品追溯", () => traceProduct(root)));
    const daily = await get("/quality/trend");
    const left = card("近期检测趋势"), right = card("回流焊分析");
    columns(root, left, right);
    for (const point of daily.daily) entry(left, point.day + " · " + point.stage,
      point.events + " 条检测 / " + point.machine_fail + " 条设备报警");
    for (const point of daily.defect_boxes) entry(left, point.day + " · AXI " + point.category,
      point.candidates + " 个定位框 / 人工确认 " + point.confirmed + " / 排除 " + point.excluded);
    if (!daily.daily.length) left.append(create("p", "暂无可统计的检测事件。", "muted"));
    toolbar.append(action("回流板温分析", () => openForm("回流焊板温分析", [
      ["equipment_id", "设备编号"], ["point_id", "板温测点"], ["board_id", "板号"], ["work_order", "工单号"],
      ["liquidus_c", "液相线温度 °C", "number"], ["since", "开始时间（带时区）"], ["until", "结束时间（带时区）"]
    ], (values) => get("/process/reflow?" + query(values)), "计算", (value) => {
      right.replaceChildren(create("h2", "回流焊分析"), create("p", value.board_id + " · 峰值 " + value.peak_c +
        " °C · 液相线以上 " + value.time_above_liquidus_s + " 秒"), report(value));
    })));
    if (canWrite()) toolbar.append(action("映射并导入检测", mappedImport, "button primary"));
    if (canReview()) toolbar.append(action("登记质量结案", () => openForm("登记质量结案", [
      ["inspection_id", "已完成复测或人工排除的检测记录 ID"], ["evidence_ref", "现场证据编号"],
      ["conclusion", "人工结案依据", "textarea"]
    ], (values) => post("/quality/cases/close", values), "登记结案", (value) => {
      right.replaceChildren(create("h2", "质量结案回执"), report(value));
    })));
  }

  function historyPlot(result) {
    const view = create("div");
    const good = result.samples.filter((item) => item.quality === "good" && item.value_type === "measured");
    if (!good.length) return create("p", "当前时间段没有有效实测。", "muted");
    const values = good.map((item) => Number(item.value));
    const min = Math.min(...values), max = Math.max(...values);
    const first = Date.parse(good[0].occurred_at), last = Date.parse(good.at(-1).occurred_at);
    const canvas = create("canvas", undefined, "platform-chart");
    canvas.width = 650;
    canvas.height = 150;
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", "时间序列曲线，最小 " + min + " 最大 " + max + " " + result.point.unit);
    const ctx = canvas.getContext("2d");
    ctx.strokeStyle = "#0053c6";
    ctx.lineWidth = 2;
    ctx.beginPath();
    good.forEach((value, index) => {
      const x = 18 + (Date.parse(value.occurred_at) - first) / Math.max(last - first, 1) * 610;
      const y = 130 - (values[index] - min) / (max - min || 1) * 108;
      if (index) ctx.lineTo(x, y);
      else ctx.moveTo(x, y);
    });
    ctx.stroke();
    view.append(canvas, create("p", good.length + " 条有效实测 · " + min + "–" + max + " " + result.point.unit +
      " · " + result.samples.filter((item) => item.variation).length + " 处波动"));
    for (const item of result.samples.slice(-8)) entry(view, item.value + " " + item.unit, item.occurred_at + " · " + item.source);
    return view;
  }
  function operationsImport(kind, after) {
    const label = kind === "alarm" ? "导入历史报警" : "导入运行数据";
    openForm(label, [["source", "来源标识"], ["file", "CSV、XLSX 或 JSON", "file"]],
      (_, values) => upload("/operations/imports/" + kind, values), "导入", async (result) => {
        await after();
        note("新增 " + result.created + " 条记录 · 报警证据 " + result.alarm_ids.length + " 条。");
      });
  }
  async function equipment(root, toolbar) {
    const decision = decisionModule(root, toolbar);
    const time = {since: demoSince, until: demoUntil};
    decision.equipmentTools(time);
    toolbar.append(action("DEMO 网关历史", () => gatewayHistory(root)));
    const data = await get("/equipment");
    const left = card("设备档案"), right = card("测点与维护");
    columns(root, left, right);
    async function select(id) {
      const url = "/equipment/" + encodeURIComponent(id);
      const item = await get(url);
      right.replaceChildren(create("h2", item.name), create("p", item.manufacturer + " " + item.model + " · " + item.factory + " / " + item.line));
      right.append(action("专业分析 " + id, () => decision.askEquipment({...time, equipment_id:id, registry:"ledger"})));
      if (canWrite()) {
        right.append(action("登记测点", () => openForm("登记测点", [
          ["point_id", "测点编号"], ["metric", "指标", metrics], ["unit", "单位"],
          ["value_kind", "量值类型", {continuous:"连续量", boolean:"布尔", enum:"枚举", waveform:"采样波形"}],
          ["enum_values", "允许的枚举状态（逗号分隔）", "text", "", true],
          ["expected_interval_s", "预期采样间隔（秒）", "number", "", true],
          ["component", "部件", Object.fromEntries(item.components.map((key) => [key, key])), "", true],
          ["thermal_scope", "温度来源", {board: "板载热电偶", air: "炉内空气", setpoint: "设定值"}, "", true],
          ["variation_limit", "相邻变化阈值", "number", "", true]
        ], (data) => post(url + "/points", {...data,
          enum_values:data.enum_values?.split(/[，,]/).map(value => value.trim()).filter(Boolean) || []
        }), "登记", () => select(id))));
        right.append(action("登记维护回执", () => openForm("登记维护回执", [
          ["work_order", "维修工单"], ["completed_at", "完工时间（带时区）"],
          ["outcome", "维护结果", "textarea"], ["evidence_ref", "证据编号"], ["confirmed", "专业人员已核对", "checkbox"]
        ], (data) => post(url + "/maintenance", {...data, confirmed: data.confirmed === "on"}), "登记", () => select(id))));
      }
      const history = create("div");
      for (const point of item.points) entry(right, point.point_id + " · " + metrics[point.metric], point.unit,
        action("历史回放", () => openForm("历史回放 " + point.point_id, [
          ["since", "起始时间（带时区）", "text", "", true], ["until", "结束时间（带时区）", "text", "", true]
        ], (values) => get(url + "/points/" + encodeURIComponent(point.point_id) + "/history?" + query(values)),
        "回放", (data) => history.replaceChildren(historyPlot(data)))));
      for (const record of item.maintenance) entry(right, record.work_order, record.outcome +
        (record.confirmed ? " · 已确认" : " · 待确认"), canReview() && !record.confirmed ? action("确认维修回执", () =>
        openForm("确认维修回执", [["note", "核对依据", "textarea"]],
          (body) => post(url + "/maintenance/" + encodeURIComponent(record.work_order) + "/confirm", body),
          "确认回执", () => select(id)), "text-button") : null);
      right.append(history);
    }
    for (const item of data.assets) entry(left, item.name, item.equipment_id + " · " + types[item.equipment_type],
      action("查看 " + item.name, () => select(item.equipment_id), "text-button"));
    if (!data.assets.length) left.append(create("p", "暂无设备资产。", "muted"));
    if (canWrite()) {
      toolbar.append(action("导入运行数据", () => operationsImport("telemetry", () => open("equipment"))));
      toolbar.append(action("登记设备", () => openForm("登记设备", [
        ["equipment_id", "设备编号"], ["equipment_type", "设备类型", types], ["name", "设备名称"], ["manufacturer", "厂家"],
        ["model", "型号"], ["firmware_version", "固件或适用版本", "text", "", true],
        ["factory", "工厂"], ["line", "产线"], ["components", "部件（逗号分隔）", "text", "", true]
      ], (body) => post("/equipment", {...body, components: body.components?.split(/[，,]/).map((item) => item.trim()).filter(Boolean) || []}),
      "登记", () => open("equipment")), "button primary"));
    }
  }
  async function alarms(root, toolbar) {
    toolbar.append(action("DEMO 网关预警", () => gatewayHistory(root, "")));
    const left = card("报警事件"), right = card("处置详情");
    columns(root, left, right);
    async function refreshAlarms() {
      const data = await get("/alarms");
      left.replaceChildren(create("h2", "报警事件"), create("p", data.events.length + " 条事件 · " +
        data.groups.length + " 组归并 · " + data.inbox.length + " 条未确认重大预警"));
      for (const item of data.events) entry(left, item.alarm_code, item.equipment_id + " · " + severity[item.severity],
        action("查看", () => show(item.id), "text-button"));
    }
    async function show(id) {
      const url = "/alarms/" + id;
      const item = await get(url);
      right.replaceChildren(create("h2", item.alarm_code + " · " + severity[item.severity]),
        create("p", item.alarm_description),
        create("p", item.equipment_id + " · " + item.occurred_at + " · " + (item.origin === "rule" ? "规则报警" : "设备导入")),
        create("p", (item.acknowledgement_status === "acknowledged" ? "已确认" : "待确认") + " · " +
          {open: "待处置", in_progress: "处置中", resolved: "已处置"}[item.handling_status]));
      for (const event of item.history) entry(right, event.actor + " · " + event.created_at, event.note);
      right.append(evidenceDetails(item));
      if (canWrite() && item.handling_status !== "resolved") {
        const [code, label] = item.acknowledgement_status === "unacknowledged" ? ["acknowledge", "确认报警"] :
          item.handling_status === "open" ? ["assign", "开始处置"] : ["resolve", "登记处置完成"];
        right.append(action(label, () => openForm(label, [["note", "处置依据", "textarea"]],
          (body) => post(url + "/actions", {action: code, expected_revision: item.revision, note: body.note}),
          label, async () => { await refreshAlarms(); await show(id); })));
      }
    }
    await refreshAlarms();
    if (canWrite()) toolbar.append(action("导入报警", () => operationsImport("alarm", () => open("alarms"))));
    if (canReview()) toolbar.append(action("配置限值规则", () => openForm("配置限值规则", [
      ["rule_id", "规则编号"], ["equipment_id", "设备编号"], ["point_id", "测点编号"],
      ["expected_version", "当前版本", "number", "0"], ["lower", "下限", "number", "", true],
      ["upper", "上限", "number", "", true], ["severity", "严重程度", severity]
    ], (body) => post("/alarms/rules", {...body, expected_version: Number(body.expected_version)}), "保存", (item) => {
      note("规则 " + item.rule_id + " v" + item.version + " 已保存。");
    }), "button primary"));
  }
  // The server already scopes this list to the signed-in account (latest 100).
  function taskList(root, tabs, batches, left, right, params, createTask) {
    const kinds = {diagnostic:"诊断任务", axi:"视觉批次", knowledge_document:"知识文档", knowledge_image:"知识图片"};
    const scopes = [action("全部任务", () => choose(false)), action("含失败项", () => choose(true))];
    tabs.append(...scopes);
    const filters = create("div", undefined, "task-filters");
    const search = create("input");
    search.type = "search";
    search.placeholder = "搜索任务名称";
    search.setAttribute("aria-label", search.placeholder);
    function filter(title, values) {
      const select = create("select");
      select.setAttribute("aria-label", title);
      select.add(new Option(title, ""));
      for (const [value,label] of Object.entries(values)) select.add(new Option(label,value));
      select.onchange = render;
      return select;
    }
    const category = filter("任务类型",kinds);
    const progress = filter("执行进度",{active:"未完成",finished:"已结束"});
    const reset = action("清除筛选", clear, "text-button");
    const count = create("span");
    count.setAttribute("role","status");
    const field = create("label", undefined, "task-search");
    field.append(search);
    filters.append(category, progress, field, reset, count);
    const results = create("div");
    root.append(filters, results);
    let failures = false;
    function clear() {
      search.value = category.value = progress.value = "";
      choose(false);
    }
    function choose(value) {
      failures = value;
      scopes.forEach((button,i)=>button.setAttribute("aria-pressed",String(Boolean(i) === failures)));
      render();
    }
    function render() {
      const word = search.value.trim().toLowerCase();
      const filtered = failures || category.value || progress.value || word;
      reset.hidden = !filtered;
      const matches = batches.filter(item => {
        const done = item.succeeded + item.failed >= item.total;
        return (!failures || item.failed > 0) && (!category.value || item.kind === category.value)
          && (!progress.value || progress.value === (done ? "finished" : "active"))
          && item.title.toLowerCase().includes(word);
      });
      count.textContent = matches.length + " 个结果" + (batches.length === 100 ? "（最近 100 项）" : "");
      results.replaceChildren();
      left.replaceChildren(create("h2","任务和视觉批次"));
      if (!matches.length && !params.diagnostic_run_id) {
        const empty = create("section",undefined,"task-empty");
        const title = filtered ? "没有符合条件的任务" : "暂时没有任务";
        const image = create("img");
        image.src = "/assets/task-empty.svg";
        image.alt = "";
        empty.append(image,create("h2",title),create("p",filtered ? "试试其他关键词，或清除筛选条件。" :
          createTask ? "新建诊断或提交视觉批次后，在这里跟踪进度、查看结果。" : "可查看的诊断任务和视觉批次会显示在这里。"));
        empty.append(filtered ? action("清除筛选条件",clear,"button primary") :
          createTask ? action("新建诊断",createTask,"button primary") :
          action("前往驾驶舱",()=>navigate("dashboard"),"button primary"));
        results.append(empty);
        return;
      }
      if (!matches.length) left.append(create("p","没有符合条件的任务","muted"));
      for (const item of matches) {
        const info = [kinds[item.kind] || item.kind, item.succeeded + " / " + item.total + " 完成",
          item.failed + " 失败", localTime(item.created_at)].join(" · ");
        entry(left, item.title, info, action("查看 " + item.title,
          () => navigate("tasks", {diagnostic_run_id: item.id}), "text-button"));
        const row = left.lastElementChild;
        row.classList.toggle("active-task",item.id === params.diagnostic_run_id);
        const view = row.querySelector("button");
        view.setAttribute("aria-label", view.textContent);
        view.classList.add("view-task");
      }
      if (params.diagnostic_run_id) columns(results,left,right);
      else results.append(left);
    }
    search.oninput = render;
    choose(false);
  }
  async function tasks(root, toolbar, params, tabs) {
    const data = await get("/tasks");
    if (!root.isConnected) return;
    const left = card("任务和视觉批次"), right = card("处理结果");
    async function show(id) {
      const url = "/tasks/" + id;
      const batch = await get(url);
      right.replaceChildren(create("h2", batch.title), action("刷新状态", () => show(id)));
      if (batch.report_revision) reportHistory(right, batch.report_revision, params);
      const result = batch.items[0]?.result;
      if (batch.query_batches?.length) {
        const complete = batch.query_batches.filter(item => item.state === "succeeded");
        const covered = complete.reduce((sum, item) => sum + item.coverage.length, 0);
        right.append(create("p", "已完成 " + complete.length + " 个查询批次 · 已覆盖 " + covered + " 板"),
          evidenceDetails(batch.query_batches));
      }
      if (batch.kind === "diagnostic" && result) {
        if (result.environment === "demo") {
          right.append(create("p", "DEMO · 合成证据", "status-chip"));
          if (result.visual?.original_verified) {
            const link = create("a", "查看已核验的 AOI 原图", "text-button");
            link.href = path("/source-image/aoi/" + encodeURIComponent(result.visual.id));
            right.append(link);
          }
          if (result.product_count != null) {
            const incomplete = result.product_results.filter(board => board.missing_inspection_stages?.length);
            const covered = result.product_results.filter(board => board.inspection_count > 0).length;
            const scope = batch.items[0].body.sn || batch.items[0].body.board_id ? "当前报告范围" : "工单";
            right.append(create("p", scope + "共 " + result.product_count + " 板 · 已覆盖 " + covered +
              " 板 · " + incomplete.length + " 板缺检测记录"));
            if (incomplete.length) {
              const missing = create("details");
              missing.append(create("summary", "查看缺测板"));
              for (const board of incomplete) {
                const workOrder = board.work_order || batch.items[0].body.work_order;
                const controls = workOrder ? action("追溯 " + board.sn, () => navigate("process", {
                  work_order_id: workOrder, product_sn: board.sn, board_id: board.board_id, diagnostic_run_id: id
                }), "text-button") : null;
                entry(missing, board.sn, board.board_id + " · 缺 " + board.missing_inspection_stages.join("、"), controls);
              }
              right.append(missing);
            }
            right.append(evidenceDetails(result.product_results));
          }
          right.append(evidenceDetails({risk: result.risk, draft: result.draft, profile: result.process_profile,
            cohort: result.cohort, visual: result.visual, model: result.model_run}));
          if (result.professional_tools?.length) {
            const tools = card("专业分析证据");
            tools.append(create("p", "因果状态待独立核验", "muted"), evidenceDetails(result.investigation));
            for (const receipt of result.professional_tools) {
              entry(tools, receipt.tool, [receipt.version, receipt.state === "executed" ? "已执行" : receipt.reason,
                receipt.elapsed_ms + " ms"].filter(Boolean).join(" · "));
              tools.append(evidenceDetails({inputs:receipt.inputs, output:receipt.output, sources:receipt.sources}));
            }
            right.append(tools);
          }
          if (result.route === "joint" && params.diagnostic_run_id === id && params.board_id) {
            const data = await get("/production/traceability/workflow?" + query({
              ...boardIdentity(params), diagnostic_run_id: id
            }));
            right.append(diagnosisContext(data, false));
          }
        }
        for (const [key, title] of Object.entries({
          observations: "异常现象", known_facts: "已知事实", sources: "数据来源", possible_causes: "可能原因",
          supporting_evidence: "支持证据", contrary_evidence: "反向证据", missing_information: "缺失信息",
          next_checks: "下一步检查建议", human_review_status: "人工审核状态"
        })) {
          const value = result[key];
          const reviewLabels = {pending: "待审核", accepted: "已接受", needs_evidence: "需要补证"};
          if (Array.isArray(value) && value.length && typeof value[0] === "object") {
            const sourceNames = {alarm: "报警", equipment: "设备", telemetry: "运行时序", knowledge: "已发布知识",
              published_knowledge: "已发布知识", inspection: "检测事件", axi_location: "AXI定位", maintenance: "维修回执"};
            const summary = value.map((item) =>
              [sourceNames[item.type], item.data?.title || item.data?.event_id || item.data?.equipment_id ||
                item.data?.alarm_code || item.text || item.reason || item.id].filter(Boolean).join(" · ")
            ).filter(Boolean).join("；");
            right.append(create("p", title), create("p", summary || value.length + " 条结构化证据", "muted"), evidenceDetails(value));
          } else {
            const content = Array.isArray(value) ? (value.join("；") || "暂无记录") : (reviewLabels[value] || value);
            right.append(create("p", title), create("p", content, "muted"));
          }
        }
        if (canReview() && actor.username !== batch.owner) right.append(action("人工审阅", () => openForm("人工审阅诊断", [
          ["decision", "意见", {accepted: "接受报告", needs_evidence: "需要补证"}], ["note", "依据", "textarea"]
        ], (input) => post("/diagnostics/" + id + "/reviews", {...input, expected_revision: batch.review_history.length}),
        "提交审阅", () => show(id))));
      } else {
        for (const item of batch.items) entry(right, item.position + " · " + jobStates[item.state],
          [item.error || item.result?.model || "尝试 " + item.attempts + " 次",
            item.image_review ? "整图复判 v" + item.image_review.revision : ""].filter(Boolean).join(" · "));
      }
      if (canWrite() && batch.items.some((item) => item.state === "failed")) {
        right.append(action("重试失败项", async () => { await post(url + "/retry", {}); await show(id); }));
      }
    }
    if (canWrite()) toolbar.append(action("DEMO 业务诊断", () => {
      const key = crypto.randomUUID();
      openForm("DEMO · 质量与设备诊断", [["scenario", "业务场景", {
        quality: "PCBA 质量异常", equipment: "设备异常预警", joint: "质量设备联合诊断"
      }], ["question", "检查问题", "textarea", "核对焊桥、回流和风机运行证据"],
      ["sn", "产品 SN（质量和联合场景）", "text", "", true], ["board_id", "板号（可替代 SN）", "text", "", true],
      ["work_order", "生产工单（联合场景可单独使用）", "text", "", true], ["equipment_id", "设备编号（设备场景必填）", "text", "", true],
      ...demoWindow, ["use_model", "调用工途模型生成待人审建议", "checkbox"]],
      (values) => post("/diagnostic-scenarios", {...values, request_key: key, use_model: values.use_model === "on"}),
      "提交诊断", (batch) => navigate("tasks", {diagnostic_run_id: batch.id}));
    }));
    const createTask = () => {
      const key = crypto.randomUUID();
      openForm("新建证据诊断", [
        ["route", "任务类型", diagnosticRoutes], ["question", "问题", "textarea"],
        ["inspection_id", "检测记录 ID", "text", "", true], ["equipment_id", "设备编号", "text", "", true],
        ["point_id", "测点编号", "text", "", true], ["alarm_id", "报警记录 ID", "text", "", true],
        ["use_model", "调用工途模型生成待验证建议", "checkbox"]
      ], (input) => post("/diagnostics", {...input, request_key: key, use_model: input.use_model === "on"}),
      "加入队列", (batch) => navigate("tasks", {diagnostic_run_id: batch.id}));
    };
    if (canWrite()) toolbar.append(action("新建诊断", createTask, "button primary"));
    else toolbar.querySelector("button").className = "button primary";
    taskList(root, tabs, data.batches, left, right, params, canWrite() ? createTask : null);
    if (params.diagnostic_run_id) await show(params.diagnostic_run_id);
  }

  function evidenceLink(row, label = "查看原始记录") {
    const link = create("a", label, "text-button");
    link.href = path("/source-original/" + encodeURIComponent(row.source) + "/" + encodeURIComponent(row.id)) +
      "?" + query({resource: row.resource});
    link.target = "_blank";
    link.rel = "noopener";
    return link;
  }

  function evidenceEntry(parent, row) {
    entry(parent, row.id, [row.stage || row.resource, "来源 " + row.source,
      "更新 " + localTime(row.updated_at)].join(" · "), evidenceLink(row));
  }

  function reportHistory(parent, revision, params) {
    parent.append(create("p", "诊断报告 v" + revision.version + " · Run " + revision.run_id));
    if (revision.history.length > 1) {
      const history = create("details");
      history.append(create("summary", "报告版本历史"));
      for (const item of revision.history) {
        const target = {...params, diagnostic_run_id: item.run_id};
        entry(history, "v" + item.version, [item.run_id, localTime(item.created_at)].filter(Boolean).join(" · "),
          item.run_id !== revision.run_id ? action("查看 v" + item.version, () => navigate("tasks", target), "text-button") : null);
      }
      parent.append(history);
    }
    if (revision.evidence.length) {
      const evidence = create("details");
      evidence.append(create("summary", "本版使用的补充证据"));
      for (const row of revision.evidence) evidenceEntry(evidence, row);
      parent.append(evidence);
    }
  }

  function diagnosisContext(data, fromTrace) {
    const item = data.diagnosis;
    const panel = card(fromTrace ? "原联合诊断任务" : "同板新增证据");
    const target = {...data.identity, diagnostic_run_id: item.run_id};
    entry(panel, item.title, "报告 v" + item.version + " · " + localTime(item.reported_at) + " · Run " + item.run_id,
      fromTrace ? action("返回原联合诊断", () => navigate("tasks", target), "button primary") :
        action("查看同板追溯", () => navigate("process", target), "text-button"));
    panel.append(create("p", item.next_run_id ? "已提交后续报告修订" : item.needs_revision ? "有新增证据，建议重新诊断" :
      item.new_evidence.length ? "新增证据超出本次可修订时间窗，请按新时间窗创建诊断" : "暂无新增证据，当前无需重新诊断"));
    for (const row of item.new_evidence) evidenceEntry(panel, row);
    if (item.next_run_id) panel.append(action("查看后续报告", () =>
      navigate("tasks", {...target, diagnostic_run_id: item.next_run_id})));
    if (canWrite() && item.needs_revision) panel.append(action("用新增证据重新诊断", async () => {
      const batch = await post("/diagnostic-scenarios/" + encodeURIComponent(item.run_id) + "/revisions", data.identity);
      await navigate("tasks", {...target, diagnostic_run_id: batch.id});
    }, "button primary"));
    return panel;
  }

  const workStates = {unassigned: "待分派", assigned: "待认领", in_progress: "处理中", submitted: "待验收", accepted: "已验收"};
  const workActions = {assign: "指派", claim: "认领", handoff: "交接", remind: "登记催办", submit: "提交本轮证据",
    accept: "验收通过", reject: "退回补证", reopen: "再开一轮"};

  function workStatus(task) {
    return [workStates[task.state], task.overdue ? "已超期" : "", "第 " + task.round + " 轮",
      "责任人 " + (task.assignee || "待分派"), "验收人 " + (task.reviewer || "待指定"),
      task.due_at ? "截至 " + localTime(task.due_at) : "待设截止"].filter(Boolean).join(" · ");
  }

  async function workAction(task, command, refresh) {
    const fields = [];
    if (["assign", "handoff"].includes(command)) {
      const {staff} = await get("/production/evidence-work/staff");
      const selection = (list) => Object.fromEntries(list.map((item) => [item.username, item.display_name + " · " + item.username]));
      fields.push(["assignee", "接手人", selection(staff), command === "assign" ? task.assignee || "" : ""]);
      if (canReview()) fields.push(["reviewer", "验收人（留空沿用当前）",
        selection(staff.filter((item) => ["reviewer", "admin"].includes(item.role))), task.reviewer || "", true]);
    }
    const maySetDue = canReview() && ["assign", "handoff", "reject", "reopen"].includes(command);
    if (maySetDue || (command === "claim" && !task.due_at)) {
      fields.push(["due_at", "截止时间（例如 2026-12-12T17:00:00+08:00）", "text", "",
        command !== "claim" && (command !== "assign" || Boolean(task.due_at))]);
    }
    fields.push(["note", "处理说明", "textarea"]);
    const request_key = crypto.randomUUID();
    openForm(workActions[command], fields, (body) => post("/production/evidence-work/" + encodeURIComponent(task.task_id) + "/actions",
      {...body, action: command, request_key, expected_revision: task.revision}), workActions[command], refresh);
  }

  async function evidenceWork(root, toolbar, params) {
    const panel = card("异常补证工作队列");
    root.append(panel);
    if (!canWrite()) {
      panel.append(create("p", "当前账号可从同板追溯查看记录。"));
      return;
    }
    const mode = params.mode || "all", offset = Number(params.offset || 0);
    for (const [value, label] of [["all", "可处理任务"], ["mine", "我的任务"], ["overdue", "超期任务"]]) {
      toolbar.append(action(label, () => navigate("evidence-work", {mode: value})));
    }
    const {tasks: items, truncated} = await get("/production/evidence-work?" + query({mode, offset}));
    if (!items.length) panel.append(create("p", "当前筛选没有补证任务"));
    for (const task of items) {
      entry(panel, task.product_sn + " · " + task.stage, task.note + " · " + workStatus(task),
        action("进入同板处置", () => navigate("process", boardIdentity(task)), "text-button"));
    }
    if (offset > 0) toolbar.append(action("上一页", () => navigate("evidence-work", {mode, offset: offset - 50})));
    if (truncated) toolbar.append(action("下一页", () => navigate("evidence-work", {mode, offset: offset + 50})));
  }

  async function boardWorkflow(root, params) {
    const target = {...boardIdentity(params), diagnostic_run_id: params.diagnostic_run_id || null};
    if (!target.work_order_id || !target.product_sn || !target.board_id) {
      throw new Error("同板追溯需要完整的工单、产品 SN 和板号。");
    }
    const data = await get("/production/traceability/workflow?" + query(target));
    const {sections, trace} = data;
    const header = card("DEMO · 同板产品追溯");
    entry(header, data.identity.product_sn, [data.identity.board_id, data.identity.work_order_id, trace.product.fields.line_id].join(" · "));
    root.replaceChildren(header);
    if (data.diagnosis) root.append(diagnosisContext(data, true));

    const handling = card("处置与补证");
    for (const task of data.evidence_tasks) {
      const status = task.coordination;
      entry(handling, task.stage + " · " + rowStatus[task.status], [task.note, workStatus(status)].join(" · "));
      const commands = create("div", undefined, "ledger-actions");
      for (const command of status.available_actions) {
        commands.append(action(workActions[command], () => workAction(status, command, () => boardWorkflow(root, params)), "text-button"));
      }
      handling.append(commands);
      for (const row of task.evidence) evidenceEntry(handling, row);
      if (status.history.length) {
        const history = create("details");
        history.append(create("summary", "补证轮次与交接记录"));
        for (const item of status.history) entry(history, workActions[item.action] + " · 第 " + item.round + " 轮",
          [item.actor, localTime(item.at), item.note, item.resulting_assignee ? "接手 " + item.resulting_assignee : ""].filter(Boolean).join(" · "));
        for (const submission of status.prior_submissions) {
          history.append(create("p", "第 " + submission.round + " 轮已提交证据"));
          for (const row of submission.evidence) evidenceEntry(history, row);
        }
        handling.append(history);
      }
    }
    if (!data.evidence_tasks.length) handling.append(create("p", "暂无补证任务", "muted"));
    if (canWrite()) handling.append(action("创建补证任务", () => {
      const missing = stages.find(stage => sections.inspections[stage].status === "not_found") || "";
      openForm("创建补证任务", [["stage", "工序", Object.fromEntries(stages.map(stage => [stage, stage])), missing],
        ["note", "补证要求", "textarea"]], (body) => post("/production/traceability/evidence-tasks", {...target, ...body}),
      "提交补证", () => boardWorkflow(root, params));
    }, "button primary"));
    root.append(handling);

    function section(title, value, statusLabel = rowStatus[value.status]) {
      const panel = card(title);
      panel.append(create("p", statusLabel, "muted"));
      root.append(panel);
      return panel;
    }
    const cases = section("质量异常案件", sections.quality_cases);
    for (const item of sections.quality_cases.records) {
      const linked = data.case_links.some(row => row.case_source === item.source && row.case_id === item.id);
      const control = !linked && canWrite() ? action("关联案件 " + item.id, async () => {
        await post("/production/traceability/case-links", {...target, case_source: item.source, case_id: item.id});
        await boardWorkflow(root, params);
      }, "text-button") : null;
      entry(cases, item.id, [item.source, rowStatus[item.state] || item.state, rowStatus[item.review] || item.review,
        linked ? "已关联" : "", localTime(item.time)].filter(Boolean).join(" · "), control);
      cases.append(evidenceDetails(item.evidence));
    }
    for (const [key, title] of [["repairs", "返修状态"], ["retests", "复测状态"]]) {
      const group = sections[key], panel = section(title, group);
      for (const row of group.mes) {
        const item = row.fields;
        entry(panel, row.source_record_id, [item.work_order_ref, rowStatus[item.result] || item.result, item.evidence,
          localTime(row.event_time)].filter(Boolean).join(" · "), evidenceLink(referenceFor(row)));
      }
      for (const row of group.ledger) entry(panel, row.fields.work_order || row.inspection_id,
        [rowStatus[row.fields.decision], localTime(row.created_at)].filter(Boolean).join(" · "), evidenceDetails(row));
    }
    const reviews = section("人工审核状态", sections.reviews);
    for (const row of sections.reviews.records) entry(reviews, row.id,
      [rowStatus[row.decision] || row.decision, row.source, localTime(row.time)].join(" · "));

    const summary = section("产品基本信息", sections.product);
    summary.append(evidenceDetails(sections.product.data));
    for (const [key, title] of [["order", "生产工单"], ["process", "工艺路线与过站"], ["materials", "物料批次"], ["bom", "BOM"]]) {
      const value = sections[key];
      const labels = {available: "BOM 已配置", empty: "暂无 BOM", not_found: "BOM 未配置", error: "BOM 数据暂不可用"};
      const panel = section(title, value, key === "bom" ? labels[value.status] : undefined);
      if (value.data || value.records?.length || value.route) panel.append(evidenceDetails(value.data || value));
    }
    const detection = card("工序检测");
    root.append(detection);
    for (const stage of stages) {
      const group = sections.inspections[stage];
      detection.append(create("h3", stage + " · " + rowStatus[group.status]));
      for (const row of group.mes) {
        entry(detection, row.source_record_id, [row.fields.location, rowStatus[row.fields.machine_result] ||
          row.fields.machine_result, localTime(row.event_time)].join(" · "), evidenceLink(referenceFor(row)));
      }
      for (const item of group.ledger) entry(detection, item.event_id, "本机台账 · " + item.location, evidenceDetails(item));
    }
    const source = section("图片与原始证据", sections.evidence);
    if (!sections.evidence.images.length && !sections.evidence.ledger_images.length) {
      source.append(create("p", "暂无关联图片", "muted"));
    }
    for (const row of sections.evidence.images) entry(source, row.id, row.stage, imageLinks(row.stage, row.id));
    for (const row of sections.evidence.ledger_images) {
      const link = create("a", "查看台账图片", "text-button");
      link.href = row.image_url;
      link.target = "_blank";
      link.rel = "noopener";
      entry(source, row.event_id, row.stage, link);
    }
    const originals = create("details");
    originals.append(create("summary", "原始业务记录"));
    for (const row of sections.evidence.records) evidenceEntry(originals, row);
    source.append(originals);
    const timeline = card("处置时间线");
    const eventNames = {inspections: "检测", quality_cases: "案件", repairs: "返修", retests: "复测",
      "aoi-review": "AOI 复判", rework: "返修", retest: "复测", evidence_requested: "创建补证",
      evidence_available: "收到补证", case_linked: "关联案件"};
    for (const item of data.timeline) entry(timeline, eventNames[item.kind] + " · " + item.id,
      [localTime(item.time), item.source, rowStatus[item.status] || item.status].filter(Boolean).join(" · "));
    if (!data.timeline.length) timeline.append(create("p", "暂无处置记录", "muted"));
    root.append(timeline);
  }

  function referenceFor(row) {
    return {source: row.source, resource: row.resource, id: row.source_record_id};
  }

  function imageLinks(stage, id) {
    const url = path("/source-image/" + stage.toLowerCase() + "/" + encodeURIComponent(id));
    const links = create("div", undefined, "ledger-actions");
    const preview = create("a", "预览", "text-button");
    preview.href = url + "?preview=true";
    preview.target = "_blank";
    preview.rel = "noopener";
    const download = create("a", "下载原图", "text-button");
    download.href = url;
    download.download = "";
    links.append(preview, download);
    return links;
  }
  const demoSince = "2026-12-10T01:10:00Z", demoUntil = "2026-12-10T01:45:00Z";
  const demoWindow = [["since", "窗口开始（带时区）", "text", demoSince], ["until", "窗口结束（带时区）", "text", demoUntil]];
  function traceProduct(root) {
    let filters;
    const fetchPage = (page, snapshot = null) => get("/production/traceability?" +
      query({...filters, page, snapshot}));
    openForm("DEMO · 产品生产追溯", [
      ["sn", "产品 SN", "text", "SN-DEMO-001", true], ["board_id", "板号", "text", "", true],
      ["work_order", "生产工单", "text", "", true], ["equipment_id", "设备编号", "text", "", true], ...demoWindow
    ], (body) => { filters = body; return fetchPage(1); }, "查询追溯", (value) => {
      const detail = card("DEMO · 产品追溯");
      const heading = detail.firstElementChild;
      const bom = {available: "BOM 已配置", empty: "暂无 BOM", not_found: "BOM 未配置", error: "BOM 数据暂不可用"};
      function show(value) {
        detail.replaceChildren(heading);
        const pager = create("div", undefined, "ledger-actions");
        pager.append(create("p", "第 " + value.page + " 页 · 共 " + value.total + " 板"));
        if (value.page > 1) pager.append(action("上一页", async () => show(await fetchPage(value.page - 1, value.snapshot))));
        if (value.has_more) pager.append(action("下一页", async () => show(await fetchPage(value.page + 1, value.snapshot))));
        detail.append(pager);
        for (const trace of value.traces) {
          const product = trace.product.fields;
          entry(detail, product.sn, [product.board_id, product.work_order, product.line_id, bom[trace.bom_status]].filter(Boolean).join(" · "),
            action("打开同板追溯 " + product.sn, () => navigate("process", {
              work_order_id: product.work_order, product_sn: product.sn, board_id: product.board_id
            }), "text-button"));
          for (const test of trace.inspections) {
            const item = test.fields;
            const images = item.image ? imageLinks(item.stage, test.source_record_id) : null;
            entry(detail, item.stage + " · " + item.location, test.source_record_id + " · " + item.machine_result, images);
          }
          detail.append(create("p", trace.missing_information.join("；"), "muted"), evidenceDetails(trace));
        }
        if (!value.traces.length) detail.append(create("p", value.missing_information.join("；"), "muted"));
      }
      show(value);
      root.prepend(detail);
    });
  }
  function gatewayHistory(root, initialCode = "FAN_I") {
    openForm("DEMO · 网关设备历史", [["equipment_id", "设备编号", "text", "REFLOW-01"],
      ["code", "测量代码", "text", initialCode, true], ...demoWindow],
    ({equipment_id, ...values}) => get("/gateway/equipment/" + encodeURIComponent(equipment_id) + "/history?" + query(values)),
    "查询历史", (value) => {
      const panel = card("DEMO · 网关运行历史");
      panel.append(create("p", value.measurements.length + " 条测量 · " + value.alarms.length + " 条报警"));
      const risk = {warning: "演示规则预警", no_rule_violation: "有效样本内未触发规则", unknown: "缺少可判定的规则或样本"};
      panel.append(create("p", risk[value.risk] + " · " + value.rule_version));
      if (value.rule_observations.length) panel.append(create("p", value.rule_observations.join("；"), "muted"));
      const codes = new Set(value.measurements.map((item) => item.fields.measurement_code));
      if (codes.size === 1) panel.append(historyPlot({point: {unit: value.measurements[0].fields.unit},
        samples: value.measurements.map((item) => ({
          quality: item.fields.quality_code, value_type: "measured", value: item.fields.value, unit: item.fields.unit,
          occurred_at: item.event_time, source: item.source_record_id
        }))}));
      for (const item of value.measurements) {
        const f = item.fields;
        entry(panel, f.measurement_code + " · " + (f.value ?? "缺失") + " " + f.unit,
          [item.event_time, f.quality_code, f.late ? "迟到" : "", item.source_record_id].filter(Boolean).join(" · "));
      }
      const missing = [...value.missing_information, ...value.rule_missing];
      if (missing.length) panel.append(create("p", missing.join("；"), "muted"));
      panel.append(evidenceDetails({asset: value.asset, statuses: value.statuses, alarms: value.alarms, maintenance: value.maintenance}));
      root.prepend(panel);
    });
  }
  async function integrations(root) {
    const [data, connectionData] = await Promise.all([get("/integrations"), get("/connections")]);
    const connections = card("DEMO · 企业数据连接中心");
    root.append(connections);
    for (const connected of connectionData.connections) {
      const title = connected.source === "mes" ? "MES 连接" : "设备数据接入";
      const controls = create("div", undefined, "ledger-actions");
      const statusNames = {not_configured: "待配置", configured: "待检查", online: "已连接", error: "连接异常"};
      entry(connections, title, [statusNames[connected.state], connected.url, connected.records + " 条记录",
        connected.rejected + " 条隔离", connected.failed_runs + " 次同步失败", connected.last_sync?.finished_at].filter(Boolean).join(" · "), controls);
      if (Object.keys(connected.sample_quality).length) connections.append(evidenceDetails(connected.sample_quality));
      if (canWrite() && connected.url) {
        const endpoint = "/connections/" + connected.source;
        controls.append(action("检查连接", async () => { await post(endpoint + "/probe", {}); await open("integrations"); }, "text-button"),
          action("同步数据", () => openForm("DEMO · 同步 " + title, connected.can_replay ?
            [["as_of", "回放截止时间（留空同步全部）", "text", "", true]] : [],
          ({as_of}) => post(endpoint + "/sync", {as_of: as_of || null}), "开始同步", async (result) => {
            await open("integrations");
            note("本次入库 " + result.inserted + " 条 · 重复 " + result.duplicate + " · 隔离 " + result.rejected);
          }), "text-button"));
      }
    }
    const diagnostic = create("div", undefined, "ledger-actions");
    connections.append(diagnostic);
    diagnostic.append(action("同步任务", async () => connections.append(evidenceDetails((await get("/connections/sync-runs")).records))));
    if (canReview()) diagnostic.append(action("接口运行日志", async () => connections.append(evidenceDetails(await get("/connections/logs")))));
    diagnostic.append(action("数据映射管理", async () => {
      const mapping = await get("/connections/mappings");
      const detail = card("DEMO · 字段与单位映射");
      detail.append(evidenceDetails(mapping));
      if (actor.role === "admin") for (const [source, value] of Object.entries(mapping.active)) {
        detail.append(action("编辑 " + source + " 映射", () => openForm("编辑 " + source + " 映射",
          [["aliases", "JSON（资源 → 标准字段 → 上游别名）", "textarea", JSON.stringify(value.aliases, null, 2)]],
          (input) => post("/connections/" + source + "/mappings", {expected_version: value.version, aliases: JSON.parse(input.aliases)}),
          "保存新版本", () => open("integrations"))));
      }
      connections.append(detail);
    }));
    const left = card("模拟 Adapter"), right = card("模拟命令与回执");
    columns(root, left, right);
    for (const adapter of data.adapters) entry(left, adapter.name, Object.keys(adapter.mapping).join(" · "), canWrite()
      ? action("模拟申请", () => {
        const key = crypto.randomUUID();
        openForm(adapter.name + " 模拟申请", [
          ...Object.entries(adapter.mapping).map(([source, target]) => [source, target + " / " + source]),
          ["reason", "申请依据", "textarea"]
        ], ({reason, ...record}) => post("/integrations/commands", {request_key: key, provider: adapter.id, reason, record}),
        "提交模拟申请", () => open("integrations"));
      }, "text-button") : null);
    const detail = create("div");
    async function show(id) {
      const url = "/integrations/commands/" + id;
      const item = await get(url);
      detail.replaceChildren(report(item));
      const next = item.state === "pending" && canReview() && actor.username !== item.owner ? ["approve", "批准模拟命令"] :
        item.state === "approved" && actor.role === "admin" && ![item.owner, item.approved_by].includes(actor.username)
          ? ["dispatch", "模拟执行并核验回执"] : null;
      if (next) detail.append(action(next[1], () => openForm(next[1], [["note", "操作依据", "textarea"]],
        (input) => post(url + "/" + next[0], {...input, expected_revision: item.revision}), next[1], () => show(id))));
    }
    for (const cmd of data.commands) entry(right, cmd.provider + " · " + cmd.operation,
      {pending: "待审批", approved: "待模拟执行", verified: "回执已核验"}[cmd.state], action("查看", () => show(cmd.id), "text-button"));
    right.append(detail);
  }
  async function audit(root) {
    const identity = card("当前账号");
    identity.append(create("p", actor.display_name + " · " + roles[actor.role]));
    root.append(identity);
    if (actor.role !== "admin") return;
    const [data, staff] = await Promise.all([get("/audit"), get("/staff")]);
    const accounts = card("工作区账号");
    for (const user of staff.staff) {
      entry(accounts, user.display_name, user.username + " · " + roles[user.role],
        user.username !== actor.username ? action("结束会话", () => openForm("结束 " + user.display_name + " 的会话", [
          ["note", "原因", "textarea"]
        ], (body) => post("/staff/" + encodeURIComponent(user.username) + "/revoke-sessions", body),
        "结束会话", async (result) => { await open("audit"); note("已结束 " + result.revoked + " 个会话。"); }), "text-button") : null);
    }
    const records = card("最近审计");
    for (const item of data.records) entry(records, item.action, item.actor + " · " + item.resource + " · " + item.created_at);
    columns(root, accounts, records);
  }

  function decisionModule(root, toolbar) {
    return decisionCenter({root, toolbar, get, post, query, navigate, openForm, action, card, entry,
      create, evidenceDetails, canWrite, canReview, localTime, note});
  }

  const handlers = {knowledge, process, equipment, alarms, tasks, integrations, audit, "evidence-work": evidenceWork,
    dashboard:(root, toolbar, params) => decisionModule(root,toolbar).dashboard(params)};
  async function open(page, params = {}) {
    current = Object.hasOwn(handlers, page) ? page : "";
    routeParams = params;
    const key = ++generation;
    if (!current) return;
    $("platform-title").textContent = platformLabels[page];
    const tabs = $("platform-tabs");
    tabs.replaceChildren();
    content.replaceChildren();
    const toolbar = create("div", undefined, "ledger-actions");
    actions.replaceChildren(toolbar);
    note("");
    if (!actor) {
      const panel = create("section", undefined, "task-empty");
      const illustration = create("img");
      illustration.src = "/assets/task-empty.svg";
      illustration.alt = "";
      panel.append(illustration, create("h2","登录后访问" + platformLabels[page]),
        create("p","使用工作台账号登录，查看权限范围内的业务数据。"));
      panel.append(action("登录工作台", login, "button primary"));
      content.append(panel);
      return;
    }
    toolbar.append(action("刷新", () => open(page, params)));
    const root = create("div", undefined, "platform-content");
    content.append(root);
    try { await handlers[page](root, toolbar, params, tabs); }
    catch (error) { if (key === generation) note(error.message, true); }
  }
  function selectFrame(row) {
    const checkbox = create("input");
    checkbox.type = "checkbox";
    checkbox.setAttribute("aria-label", "选入视觉批次 " + row.event_id);
    checkbox.checked = basket.has(row.id);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) basket.set(row.id, {inspection_id: row.id, identity: {
        board_id: row.board_id, side: row.side, location: row.location, image_sha256: row.evidence_sha256
      }});
      else basket.delete(row.id);
      $("batch-selection").textContent = basket.size;
    });
    return checkbox;
  }
  $("run-visual-batch").addEventListener("click", () => {
    if (!actor) { login(); return; }
    if (!basket.size) {
      $("ledger-message").hidden = false;
      $("ledger-message").textContent = "先勾选需要分析的 AXI 原图。";
      return;
    }
    const key = crypto.randomUUID();
    openForm("提交视觉批次", [["title", "批次名称"]],
      ({title}) => post("/visual-batches", {title, request_key: key, items: [...basket.values()]}),
      "加入队列", async () => {
        basket.clear();
        $("batch-selection").textContent = "0";
        await navigate("tasks");
      });
  });
  session().then(() => { if (current) open(current, routeParams); }).catch(() => {});
  return {open, selectFrame, mappedImport};
}
