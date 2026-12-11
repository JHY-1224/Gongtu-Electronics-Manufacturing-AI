const prefix = "/decision";
const labels = {
  review_alert: "优先核查", review_alarm: "查看报警", collect_evidence: "待补运行证据",
  routine_review: "按计划复核", pass: "通过", fail: "未通过", unknown: "缺测或未判定"
};
const stageLabel = {PRINT: "印刷", PLACE: "贴装", REFLOW: "回流焊", SPI: "SPI", AOI: "AOI", AXI: "AXI", ICT: "ICT", FCT: "FCT"};
const metricLabels = {
  paste_volume: "锡膏体积", paste_area: "锡膏面积", paste_height: "锡膏高度", offset_x: "锡膏横向偏移",
  offset_y: "锡膏纵向偏移", peak_temperature: "实板峰值温度", time_above_liquidus: "液相线以上时间",
  heating_rate: "升温速率", cooling_rate: "降温速率"
};
const ratioText = (data) => !data || data.ratio == null ? "暂无可判定结果" :
  (data.ratio * 100).toFixed(1) + "% · " + data.numerator + "/" + data.denominator;

export function decisionCenter(ui) {
  const {root, toolbar, get, post, query, navigate, openForm, action, card, entry, create,
    evidenceDetails, canWrite, canReview, localTime, note} = ui;

  function view(title) {
    const panel = card(title);
    root.replaceChildren(panel);
    return panel;
  }

  function optionalLines(options) {
    return options.map(([key, label, value = ""]) => [key, label, "text", value, true]);
  }

  function dates(initial, optional = false) {
    return [["since", "开始时间（含时区）", "text", initial.since || "", optional],
      ["until", "截止时间（含时区）", "text", initial.until || "", optional]];
  }

  function link(label, url) {
    if (!url || !url.startsWith("/")) return null;
    const anchor = create("a", label, "text-button");
    anchor.href = url;
    anchor.target = "_blank";
    anchor.rel = "noopener";
    return anchor;
  }

  function boardTarget(board) {
    return {work_order_id: board.work_order, product_sn: board.sn, board_id: board.board_id};
  }

  function chart(title, series, bounds = {}) {
    const panel = create("div", undefined, "decision-chart");
    const values = series.filter(Number.isFinite);
    if (!values.length) return create("p", "暂无有效序列", "muted");
    panel.append(create("h3", title));
    const canvas = create("canvas");
    canvas.width = 700;
    canvas.height = 170;
    const limits = [bounds.lower, bounds.upper].filter(Number.isFinite);
    const domain = [...values, ...limits];
    const min = Math.min(...domain);
    const max = Math.max(...domain);
    const span = max - min || 1;
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", title + " · " + values.length + " 个样本 · 范围 " + min + " 至 " + max);
    const ctx = canvas.getContext("2d");
    const x = (i) => 22 + i * 654 / Math.max(1, series.length - 1);
    const y = (value) => 146 - (value - min) * 122 / span;
    ctx.strokeStyle = "#a95b2d";
    ctx.setLineDash([6, 4]);
    for (const boundary of limits) {
      ctx.beginPath();
      ctx.moveTo(x(0), y(boundary));
      ctx.lineTo(676, y(boundary));
      ctx.stroke();
    }
    ctx.setLineDash([]);
    ctx.strokeStyle = "#176856";
    ctx.lineWidth = 2;
    ctx.beginPath();
    series.forEach((value, i) => {
      if (!Number.isFinite(value)) return;
      if (i && Number.isFinite(series[i - 1])) ctx.lineTo(x(i), y(value));
      else ctx.moveTo(x(i), y(value));
    });
    ctx.stroke();
    ctx.fillStyle = "#176856";
    series.forEach((value, i) => {
      if (Number.isFinite(value)) ctx.fillRect(x(i) - 1, y(value) - 1, 3, 3);
    });
    panel.append(canvas, create("small", "最小 " + Math.min(...values) + " · 最大 " + Math.max(...values)));
    return panel;
  }

  async function dashboard(params) {
    const data = await get(prefix + "/dashboard?" + query(params));
    const header = view("制造运营驾驶舱");
    const scope = {since: data.since, until: data.until};
    header.append(create("p", [data.environment === "demo" ? "DEMO" : "", localTime(data.since) + " 至 " + localTime(data.until),
      data.scope_basis === "selected_window" ? "所选窗口" : "以最新同步记录为截止"].filter(Boolean).join(" · "), "muted"));
    const options = Object.fromEntries(data.orders.map(item => [item.work_order, item.work_order + " · " + item.model_id]));
    toolbar.append(action("选择工单和时窗", () => openForm("选择工单和时窗",
      [["work_order", "工单", options, data.work_order || "", true], ...dates(params, true)],
      filter => Promise.resolve(filter), "查看", filter => navigate("dashboard",
        Object.fromEntries(Object.entries(filter).filter(([, value]) => value != null))))));
    const production = card(data.work_order ? "工单 " + data.work_order : "当前工单");
    const run = data.manufacture;
    if (run) {
      const drill = () => showProcess({...scope, work_order: data.work_order}, true);
      const stats = create("div", undefined, "decision-stats");
      for (const [label, value] of [["生产过站覆盖", ratioText(data.production_coverage)], ["已检测板数", String(data.coverage.numerator)],
        ["一次通过率", ratioText(run.first_pass)], ["工序末次通过率", ratioText(run.observed_yield)]]) {
        const cell = create("div");
        cell.append(create("span", label, "muted"), create("strong", value));
        stats.append(cell);
      }
      production.append(stats, action("查看工序计算依据", drill, "text-button"));
      const missing = run.boards.filter(row => row.missing_stages.length || row.route_missing);
      production.append(create("h3", "缺测板 " + missing.length));
      for (const row of missing) entry(production, row.sn, row.board_id + " · " +
        (row.route_missing ? "缺已核对工艺路线" : row.missing_stages.join("、")),
        action("追溯 " + row.sn, () => navigate("process", boardTarget(row)), "text-button"));
      if (run.aoi_trend.length) production.append(chart("AOI 人工确认缺陷趋势（UTC 日）",
        run.aoi_trend.map(item => item.human_confirmed || 0)), action("查看缺陷事件与原始数据", drill, "text-button"));
    } else {
      production.append(create("p", "暂无已同步工单", "muted"), action("查看连接", () => navigate("integrations")));
    }

    const devices = card("设备状态与维护核查");
    if (!data.equipment.length) devices.append(create("p", "暂无已同步设备状态", "muted"));
    for (const device of data.equipment) {
      const title = device.equipment_id + " · " + labels[device.priority.status];
      const state = device.status?.state || "缺监测状态";
      entry(devices, title, [state, localTime(device.status?.time)].filter(Boolean).join(" · "),
        action("分析 " + device.equipment_id,
          () => showEquipment({...scope, equipment_id: device.equipment_id, registry: "gateway"}, true), "text-button"));
    }
    header.append(production, devices);

    const handling = card("待处理事项");
    if (canWrite()) handling.append(action("异常补证工作队列", () => navigate("evidence-work"), "text-button"));
    const totalAlarms = data.recent_gateway_alarms.length + data.pending_local_alarms.length;
    handling.append(create("h3", "报警证据 " + totalAlarms));
    for (const item of [...data.pending_local_alarms, ...data.recent_gateway_alarms]) {
      entry(handling, item.code || item.alarm_code, [item.equipment_id, localTime(item.time), item.handling_status].filter(Boolean).join(" · "),
        link("查看报警原记录", item.reference.url));
    }
    if (data.pending_local_alarms.length) handling.append(action("处置台账报警", () => navigate("alarms"), "text-button"));
    handling.append(create("h3", "待审核或补证诊断 " + data.pending_diagnostics.length));
    for (const task of data.pending_diagnostics) entry(handling, task.title, localTime(task.updated_at),
      action("打开诊断", () => navigate("tasks", {diagnostic_run_id: task.id}), "text-button"));
    const work = data.knowledge_workload;
    entry(handling, "待复判图片 " + work.images_awaiting_review,
      "待审文档 " + work.documents_awaiting_review + " · 待发布 " + work.documents_awaiting_publication + " · 解析失败 " + work.document_failures,
      action("打开知识工作队列", () => navigate("knowledge"), "text-button"));
    header.append(handling);
  }

  function askProcess(initial = {}) {
    openForm("专业工艺分析", [...optionalLines([["work_order", "工单", initial.work_order], ["batch", "批次", initial.batch],
      ["sn", "产品 SN", initial.sn], ["board_id", "板号", initial.board_id], ["compare_work_order", "对照工单"], ["compare_batch", "对照批次"]]),
      ["stage", "工序", stageLabel, "", true], ...dates(initial)],
    input => get(prefix + "/process?" + query(input)), "计算工艺指标", renderProcess);
  }

  async function showProcess(input, showBack = false) {
    const result = await get(prefix + "/process?" + query(input));
    renderProcess(result, showBack);
  }

  function renderProcess(data, showBack = false) {
    const panel = view("专业工艺分析");
    panel.append(create("p", "DEMO · " + data.population.boards + " 板 · 计算 " + data.calculation_version, "muted"));
    if (showBack) panel.append(action("返回驾驶舱", () => navigate("dashboard", {
      work_order: data.scope.work_order, since: data.scope.since, until: data.scope.until
    })));
    const stats = card("板级质量指标");
    entry(stats, "一次通过率", ratioText(data.first_pass) + " · 未知 " + data.first_pass.unknown);
    entry(stats, "末次检测通过率", ratioText(data.observed_yield) + " · 未知 " + data.observed_yield.unknown);
    entry(stats, "返修率", ratioText(data.repaired_boards));
    entry(stats, "复测通过率", ratioText(data.retest_pass) + " · 未知 " + data.retest_pass.unknown);
    for (const stage of data.stage_yield) entry(stats, stage.stage,
      "首次 " + ratioText(stage.first_pass) + " · 末次 " + ratioText(stage.observed_yield) + " · 首次缺证 " + stage.first_pass.unknown);
    stats.append(evidenceDetails(data.definitions));
    if (data.comparison) {
      const other = data.comparison;
      const comparison = other.scope.batch ? "对照批次 " + other.scope.batch : "对照工单 " + other.scope.work_order;
      entry(stats, comparison,
        other.population.boards + " 板 · 一次通过率 " + ratioText(other.first_pass) + " · 返修率 " + ratioText(other.repaired_boards));
      stats.append(evidenceDetails({scope: other.scope, stages: other.stage_yield, defects: other.aoi_defects}));
    }
    panel.append(stats);
    if (data.parameters.length) {
      const process = card("工艺参数、控制图与已审核规格");
      for (const parameter of data.parameters) {
        const metric = metricLabels[parameter.scope.feature] || parameter.scope.feature;
        entry(process, metric, [parameter.scope.equipment_id, parameter.scope.recipe_revision || "配方未登记",
          parameter.statistics.count + " 项", "单位 " + parameter.scope.unit].join(" · "));
        if (parameter.trend.length) process.append(chart("参数趋势", parameter.trend.map(item => item.value),
          parameter.spc.status === "exploratory" ? parameter.spc : {}));
        process.append(create("p", parameter.spc.status === "exploratory" ?
          "控制限由本组 I-MR 计算 · 个体异常 " + parameter.spc.outside_i.length :
          "控制图所需的采样顺序或有效数据不足", "muted"));
        if (parameter.spc.moving_ranges) process.append(chart("移动极差", parameter.spc.moving_ranges,
          {lower: parameter.spc.mr_lower, upper: parameter.spc.mr_upper}));
        for (const spec of parameter.specification) entry(process, "已审核规格 r" + spec.revision,
          (spec.lower || "无下限") + " – " + (spec.upper || "无上限") + " · " + spec.environment,
          link("查看规格出处", "/api/platform/knowledge/" + spec.source.id + "/versions/" + spec.source.version + "/original"));
        if (!parameter.specification.length) process.append(create("p", "暂无适用于该组的审核规格", "muted"));
        for (const item of parameter.anomalies.slice(0, 20)) entry(process, item.board_id,
          String(item.value) + " · " + (item.specification_result === "above_upper" ? "高于规格上限" : "低于规格下限"),
          link("查看量测原件", item.record.url));
        process.append(evidenceDetails({measurements: parameter.statistics, missing: parameter.missing,
          spc: parameter.spc, capacity: parameter.capability, specificationResults: parameter.window_counts}));
      }
      panel.append(process);
    }
    const thermal = card("同板回流工艺");
    for (const item of data.reflow.slice(0, 30)) {
      entry(thermal, item.board.sn, item.status === "measured" ?
        "峰值 " + item.result.peak_c + " °C · DEMO 液相线以上 " + item.result.time_above_liquidus_s + " 秒" :
        item.reason, link("回流过站", item.pass_reference?.url));
      if (item.curve) thermal.append(evidenceDetails({points: item.curve, sources: item.source, result: item.result}));
    }
    if (!data.reflow.length) thermal.append(create("p", "暂无可关联的板温过站测量", "muted"));
    panel.append(thermal);
    const defects = card("缺陷分布与同板关联");
    for (const row of data.aoi_defects) entry(defects, row.category, "已确认事件 " + row.confirmed_events);
    entry(defects, "AOI 设备报警的人工排除比例", ratioText(data.visual_review.false_call_rate) +
      " · 尚未定性 " + data.visual_review.false_call_rate.unknown);
    defects.append(evidenceDetails({trend: data.aoi_trend, review: data.visual_review, association: data.associations}));
    panel.append(defects);
    const boards = card("单板原始口径");
    for (const row of data.boards) entry(boards, row.sn,
      row.board_id + " · 初检 " + labels[row.first_pass] + " · 缺测 " + (row.missing_stages.join("、") || "0"),
      action("追溯 " + row.sn, () => navigate("process", boardTarget(row)), "text-button"));
    panel.append(boards);
  }

  function approveWindow() {
    const fields = [["model_id", "产品型号"], ["step", "工序", stageLabel], ["equipment_id", "工艺设备"],
      ["recipe_revision", "适用配方版本"], ["feature", "规范化测量项"], ["unit", "单位"],
      ["lower", "规格下限", "number", "", true], ["upper", "规格上限", "number", "", true],
      ["effective_from", "生效时间（含时区）"], ["spec_document_id", "已发布规格文档 ID"],
      ["spec_version", "知识版本", "number", "1"], ["spec_locator", "原文位置"],
      ["expected_revision", "现行规格修订", "number", "0"], ["environment", "适用环境", {demo:"DEMO", production:"生产档案"}],
      ["review_reason", "审核依据", "textarea"], ["capability_basis", "能力前提的审核依据", "textarea", "", true]];
    openForm("登记已审核工艺规格", fields, input => post(prefix + "/process/windows", {
      ...input, spec_version: Number(input.spec_version), expected_revision: Number(input.expected_revision)
    }), "保存规格修订", result => note("规格修订 r" + result.revision + " 已保存。"));
  }

  function askEquipment(initial = {}) {
    openForm("设备专业分析", [["registry","来源",{gateway:"设备网关",ledger:"设备台账"},initial.registry || "gateway"],
      ["equipment_id","设备编号","text",initial.equipment_id || ""], ...dates(initial),
      ...optionalLines([["point_id","测点或代码"],["baseline_since","基线开始时间"],["baseline_until","基线截止时间"],
        ["maintenance_ref","已确认维修回执"]]), ["rolling_size","滑窗样本数","number","3"],
      ["cadence_s","采样周期（秒）","number","",true]], input => get(prefix + "/equipment?" + query(input)),
    "分析设备", renderEquipment);
  }

  async function showEquipment(input, back) {
    const result = await get(prefix + "/equipment?" + query(input));
    renderEquipment(result, back);
  }

  function renderEquipment(data, back = false) {
    const panel = view("设备专业分析 · " + data.equipment.equipment_id);
    panel.append(create("p", [data.environment, data.equipment.model, labels[data.priority.status]].filter(Boolean).join(" · ")));
    if (back) panel.append(action("返回驾驶舱", () => navigate("dashboard")));
    const measures = card("运行趋势与测点证据");
    for (const [code, item] of Object.entries(data.points)) {
      entry(measures, code, [item.statistics.count + " 项有效数据", "缺测 " + item.quality.missing, "迟到 " + item.quality.late,
        "越限 " + item.outside, "连续越限 " + item.longest_violation_run].join(" · "));
      if (item.baseline?.state === "unusual_vs_baseline") measures.append(create("p", "相对所选历史基线出现明显偏移"));
      if (item.points.length) measures.append(chart(code + " · " + (item.unit || "单位待核"),
        item.points.map(row => row.value), {lower: Number(item.limit?.lower ?? NaN), upper: Number(item.limit?.upper ?? NaN)}));
      measures.append(evidenceDetails(item));
    }
    if (!Object.keys(data.points).length) measures.append(create("p", "暂无连续测点数据", "muted"));
    panel.append(measures);
    const events = card("报警、状态与维修");
    for (const evt of data.equipment_alarms) entry(events, evt.code || evt.alarm_code, localTime(evt.time),
      link("报警原记录", evt.reference.url));
    for (const status of data.state_records) {
      const show = status.kind === "waveform" ? action("分析波形频谱", async () => {
        const report = await get(prefix + "/equipment/" + encodeURIComponent(data.equipment.equipment_id) +
          "/signals/" + encodeURIComponent(status.id) + "/spectrum");
        const graph = view("波形频谱");
        graph.append(create("p", "采样率 " + report.sample_rate_hz + " Hz · " + report.samples + " 点"));
        for (const peak of report.peaks) entry(graph, peak.frequency_hz + " Hz", String(peak.amplitude));
        graph.append(link("查看归档波形", "/api/platform/decision/equipment/" + encodeURIComponent(data.equipment.equipment_id) +
          "/signals/" + encodeURIComponent(status.id)), evidenceDetails(report));
      }, "text-button") : null;
      entry(events, status.state || status.code || status.point_id, [status.kind, status.value, localTime(status.time || status.occurred_at)]
        .filter(value => value != null).join(" · "), show);
    }
    for (const item of data.confirmed_maintenance) entry(events, item.work_order || item.work_order_ref, localTime(item.time));
    events.append(evidenceDetails({associations: data.associations, alarmKnowledge: data.applicable_alarm_knowledge,
      alarmFrequency: data.alarm_frequency}));
    for (const image of data.thermal_evidence) entry(events, "热像原件", image.review || "待复判",
      link("打开热像", image.original_url));
    panel.append(events);
  }

  function ingestSignal() {
    openForm("登记类型化设备证据", [["equipment_id","设备编号"],["file","状态或波形 JSON","file"]],
      async (input, raw) => post(prefix + "/equipment/" + encodeURIComponent(input.equipment_id) + "/signals",
        JSON.parse(await raw.get("file").text())), "归档证据", value => note("设备证据 " + value.id + " 已可查阅。"));
  }

  function askVisual(initial) {
    openForm("同板视觉比较", [["work_order","工单","text",initial.work_order],["sn","产品 SN","text",initial.sn],
      ["board_id","板号","text",initial.board_id],["control_sn","同线同批对照板 SN","text","",true],
      ["stage","检测工序",{SPI:"SPI",AOI:"AOI",AXI:"AXI"},"",true],...dates(initial)],
    input => get(prefix + "/visual?" + query(input)), "核对同板原件", renderVisual);
  }

  function renderVisual(data) {
    const panel = view("同板视觉比较 · " + data.board.sn);
    function records(items, title) {
      const group = card(title);
      if (!items.length) group.append(create("p", "暂无符合身份的检测证据", "muted"));
      for (const item of items) {
        const modality = item.modality === "xray" ? "X 射线覆盖区" : "可见表面";
        const headline = [item.stage, item.side, item.location, modality].filter(Boolean).join(" · ");
        entry(group, headline, [labels[item.machine_result], item.human_review].filter(Boolean).join(" · "),
          link("查看原件", item.original_url || item.source?.url));
        if (item.preview_url) {
          const image = create("img");
          image.src = item.preview_url;
          image.alt = headline;
          image.loading = "lazy";
          image.className = "knowledge-preview";
          group.append(image);
        }
        group.append(evidenceDetails(item));
      }
      panel.append(group);
    }
    records(data.records, "同板检测");
    records(data.workspace.ledger || [], "工作区复判与定位");
    for (const item of data.workspace.image_archive || []) entry(panel, item.metadata.image_id,
      [item.metadata.image_type, item.review || item.state].join(" · "), link("下载图档原件", item.original_url));
    if (data.control) records(data.control.records, "对照板 " + data.control.board.sn);
    const examples = card("已发布相关案例");
    for (const item of data.cases) entry(examples, item.title, "v" + item.version + " · " + item.locator,
      link("打开案例依据", item.original_url));
    examples.append(evidenceDetails({points: data.point_groups, reflow: data.verified_board_temperature}));
    panel.append(examples);
    const operating = card("同板过站时间内的设备运行记录");
    for (const item of data.equipment_context) {
      entry(operating, item.equipment_id, item.state === "observed" ?
        item.observed_count + " 条同设备测量 · 按过站时窗核对" : "暂无可挂接的设备运行记录",
        link("查看过站原记录", item.passage.url));
      for (const row of item.readings.slice(0, 10)) entry(operating, row.measurement_code,
        [row.value, row.unit, row.quality_code].filter(Boolean).join(" · "), link("查看运行原记录", row.reference.url));
      operating.append(evidenceDetails(item));
    }
    panel.append(operating);
  }

  return {dashboard, askProcess, askEquipment, approveWindow, ingestSignal, askVisual,
    processTools(initial) {
      toolbar.append(action("专业工艺分析", () => askProcess(initial)));
      if (canReview()) toolbar.append(action("登记已审核工艺规格", approveWindow));
    },
    equipmentTools(initial) {
      toolbar.append(action("设备专业分析", () => askEquipment(initial)));
      if (canWrite()) toolbar.append(action("归档状态或波形", ingestSignal));
    }};
}
