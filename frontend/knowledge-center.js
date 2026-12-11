const base = "/knowledge-center";
const reviewNames = {confirmed: "已确认", rejected: "已排除", needs_evidence: "需补证"};
const statusNames = {awaiting_upload: "待上传", queued: "排队中", running: "识读中", failed: "待重试", succeeded: "待查看"};
const scopeFields = [
  ["factory_id", "工厂", "text", "", true], ["line_id", "产线", "text", "", true],
  ["equipment_id", "设备编号", "text", "", true], ["equipment_model", "设备型号", "text", "", true]
];
const timeFields = [
  ["since", "开始时间（ISO 8601，含时区）", "text", "", true],
  ["until", "结束时间（ISO 8601，含时区）", "text", "", true]
];
const mediaFields = [...scopeFields, ["product_sn", "产品 SN", "text", "", true],
  ["process_code", "工序", "text", "", true], ["source_system", "来源系统", "text", "", true], ...timeFields];

export function knowledgeCenter(ui) {
  const {root, toolbar, get, post, upload, query, path, openForm, action, card, entry, create, evidenceDetails,
    canWrite, canReview, actor, localTime, show, note} = ui;
  let summaryPanel;

  function panel(title) {
    const value = card(title);
    root.replaceChildren(value);
    return value;
  }

  function multiline(text) {
    return (text || "").split("\n").map(line => line.trim()).filter(Boolean);
  }

  async function summary() {
    const data = await get(base + "/summary");
    const section = card("主管工作队列");
    if (summaryPanel?.isConnected) summaryPanel.replaceWith(section);
    else root.prepend(section);
    summaryPanel = section;
    const all = create("div", undefined, "ledger-actions");
    all.append(action("批次漏收 " + data.unreceived, listBatches),
      action("识读失败 " + (data.image_counts.failed || 0), listBatches),
      action("待复判图片 " + data.images_awaiting_review, () => imageCatalog({}, true)),
      action("待审核或发布文档 " + (data.documents_awaiting_review + data.documents_awaiting_publication), pending),
      action("文档解析失败 " + data.document_failures, () => pending(true)));
    section.append(all);
    for (const batch of data.batches.filter(row => row.uploaded < row.expected || row.failed).slice(0, 4)) {
      entry(section, batch.title, batch.capture_day + " · 已收 " + batch.uploaded + "/" + batch.expected +
        " · 失败 " + batch.failed, action("处理批次", () => batchDetails(batch.id), "text-button"));
    }
  }

  async function pending(failures = false) {
    const data = await get(base + "/summary");
    const view = panel(failures ? "需要处理的文档解析" : "待审核与待发布文档");
    const rows = failures ? data.attention_documents : data.pending_documents;
    if (!rows.length) view.append(create("p", "当前无待处理条目", "muted"));
    for (const row of rows) entry(view, row.title + " · v" + row.version,
      row.error || (row.state === "approved" ? "待发布" : "待审核"),
      action("打开文档", () => show(row.document_id, row.version), "text-button"));
  }

  async function listBatches() {
    const data = await get(base + "/visual-batches");
    const view = panel("每日图片批次");
    if (!data.batches.length) view.append(create("p", "暂无可见批次", "muted"));
    for (const row of data.batches) entry(view, row.title, row.capture_day + " · 已收 " + row.uploaded + "/" + row.expected +
      " · 已识读 " + row.recognized + " · 失败 " + row.failed,
    action("查看批次 " + row.title, () => batchDetails(row.id), "text-button"));
  }

  function readImport() {
    openForm("导入每日图片批次", [["manifest", "批次清单 JSON", "file"],
      ["images", "选择清单对应的图片", "files", "", true]], async (_, raw) => {
      const manifest = JSON.parse(await raw.get("manifest").text());
      if (!Array.isArray(manifest.images)) throw new Error("清单必须包含 images 数组");
      const existingFiles = new Map(raw.getAll("images").filter(file => file.size).map(file => [file.name, file]));
      const fileNames = manifest.images.map(item => item.filename || item.image_id);
      manifest.images = manifest.images.map(({filename, ...item}) => item);
      const batch = await post(base + "/visual-batches", manifest);
      const errors = [];
      for (const row of batch.items.filter(item => item.state === "awaiting_upload")) {
        const filename = fileNames[row.position - 1];
        const file = existingFiles.get(filename) || [...existingFiles.values()].find(value =>
          value.name.replace(/\.[^.]+$/, "") === filename);
        if (!file) continue;
        try { await pushImage(batch.id, row.position, file); }
        catch (error) { errors.push(row.metadata.image_id + " " + error.message); }
      }
      return {id: batch.id, errors};
    }, "保存清单并上传", async (batch) => {
      await batchDetails(batch.id);
      if (batch.errors.length) note(batch.errors.join("；"), true);
    });
  }

  function pushImage(batch, position, file) {
    const body = new FormData();
    body.append("file", file);
    return upload(base + "/visual-batches/" + batch + "/items/" + position, body);
  }

  async function pullMES(id) {
    const batch = await get(base + "/visual-batches/" + id);
    const errors = [];
    for (const item of batch.items.filter(row => row.state === "awaiting_upload" && row.metadata.source_system === "mes")) {
      try { await post(base + "/visual-batches/" + id + "/items/" + item.position + "/from-mes", {}); }
      catch (error) { errors.push(item.metadata.image_id + " " + error.message); }
    }
    await batchDetails(id);
    if (errors.length) note(errors.join("；"), true);
  }

  function readMES() {
    openForm("从 MES 收取当日图片", [["capture_day", "采集日期（北京时间）", "date"],
      ["factory_id", "工厂", "text", "", true], ["line_id", "产线", "text", "", true]],
    (input) => post(base + "/visual-batches/mes", {...input,
      request_key: ["MES", input.capture_day, input.factory_id || "all", input.line_id || "all"].join("/").slice(0, 100)}),
    "读取已同步原件", (batch) => pullMES(batch.id));
  }

  async function batchDetails(id) {
    const batch = await get(base + "/visual-batches/" + id);
    const view = panel(batch.title);
    const counts = batch.items.reduce((result, item) => {
      result[item.state] = (result[item.state] || 0) + 1;
      return result;
    }, {});
    view.append(create("p", batch.capture_day + " · 已收 " + batch.uploaded + "/" + batch.expected +
      " · 已识读 " + (counts.succeeded || 0) + " · 失败 " + (counts.failed || 0)),
    action("刷新批次进度", () => batchDetails(id)), action("返回批次列表", listBatches));
    if (canWrite() && batch.items.some(row => row.state === "awaiting_upload" && row.metadata.source_system === "mes")) {
      view.append(action("继续收取 MES 原件", () => pullMES(id)));
    }
    for (const row of batch.items) {
      const name = row.metadata.image_id;
      const controls = create("div", undefined, "ledger-actions");
      if (row.id) controls.append(action("打开 " + name, () => imageDetails(row.id), "text-button"));
      if (canWrite() && row.state === "awaiting_upload") {
        controls.append(action("补传 " + name, () => openForm("补传 " + name, [["file", "清单中的原件", "file"]],
          (_, raw) => pushImage(id, row.position, raw.get("file")), "提交原件", () => batchDetails(id)), "text-button"));
      }
      if (canWrite() && row.state === "failed") controls.append(action("重试识读 " + name, async () => {
        await post("/tasks/" + row.job_id + "/retry", {});
        await batchDetails(id);
      }, "text-button"));
      entry(view, name, [row.metadata.image_type, row.metadata.equipment_id, statusNames[row.state], row.error].filter(Boolean).join(" · "), controls);
    }
  }

  async function imageCatalog(filters = {}, waiting = false) {
    const data = await get(base + "/images?" + query(waiting ? {...filters, review_state: "awaiting_review"} : filters));
    const view = panel(waiting ? "待复判图片" : "工业图片档案");
    view.append(action("按制造信息筛选", () => openForm("筛选图片档案", mediaFields,
      (values) => Promise.resolve(values), "筛选", (values) => imageCatalog(values, waiting))));
    if (!data.images.length) view.append(create("p", "暂无匹配图档", "muted"));
    for (const row of data.images) entry(view, row.metadata.image_id, [
      row.metadata.factory_id, row.metadata.line_id, row.metadata.equipment_id, row.metadata.process_code,
      row.review ? reviewNames[row.review] : statusNames[row.state]
    ].join(" · "), action("打开 " + row.metadata.image_id, () => imageDetails(row.id), "text-button"));
  }

  async function imageDetails(id) {
    const row = await get(base + "/images/" + id);
    const view = panel(row.metadata.image_id);
    const stage = row.processing;
    view.append(create("p", [row.metadata.image_type, row.metadata.equipment_id, row.metadata.product_sn,
      statusNames[stage.state], localTime(row.metadata.capture_time)].join(" · ")));
    const original = create("a", "下载图片原件", "button secondary");
    original.href = row.original_url;
    original.download = "";
    const preview = create("img");
    preview.src = row.original_url + "?preview=true";
    preview.alt = "原件派生预览 " + row.metadata.image_id;
    preview.className = "knowledge-preview";
    view.append(original, action("刷新识读状态", () => imageDetails(id)), preview, evidenceDetails(row.metadata));
    if (stage.result) {
      view.append(create("h3", "模型观察 · 待人工核对"),
        create("p", stage.result.description || "当前识读未提取有效描述"));
      for (const fact of stage.result.facts) view.append(create("p", fact));
      view.append(evidenceDetails({model: stage.result.model, revision: stage.result.revision,
        candidates: stage.result.candidates, uncertainties: stage.result.uncertainties}));
    }
    if (stage.error) view.append(create("p", stage.error, "muted"), evidenceDetails(stage.failures));
    const latest = row.reviews.at(-1);
    for (const record of row.reviews) entry(view, "复判 v" + record.revision + " · " + reviewNames[record.decision],
      [record.actor, localTime(record.created_at), record.body.note, ...record.body.confirmed_facts].join(" · "));
    if (canReview() && actor.username !== row.owner && stage.state === "succeeded") {
      view.append(action("登记人工复判", () => openForm("登记人工复判", [
        ["decision", "审核决定", reviewNames], ["confirmed_facts", "人工确认事实（逐行）", "textarea", "", true],
        ["note", "复判依据", "textarea"]
      ], (input) => post(base + "/images/" + id + "/reviews", {...input, expected_revision: latest?.revision || 0,
        confirmed_facts: multiline(input.confirmed_facts)}), "提交复判", () => imageDetails(id)), "button primary"));
    }
    if (canWrite() && latest?.decision === "confirmed") {
      view.append(action("生成视觉案例草稿", () => openForm("生成视觉案例草稿", [["title", "案例标题"],
        ["visibility", "可见范围", {shared: "工作区共享", restricted: "仅负责人和审阅人员"}]],
      (input) => post(base + "/images/" + id + "/cases", {...input, expected_review: latest.revision}), "生成草稿",
      (item) => show(item.document_id, item.version))));
    }
    for (const item of row.cases) view.append(action("查看视觉案例 v" + item.version,
      () => show(item.document_id, item.version), "text-button"));
  }

  function similarImages() {
    openForm("按图查已发布案例", [["image", "查询图片", "file"], ...mediaFields], (input, raw) => {
      const filters = {...input};
      delete filters.image;
      const body = new FormData();
      body.append("file", raw.get("image"));
      return upload(base + "/images/appearance?" + query(filters), body);
    }, "查找相似外观", (result) => {
      const view = panel("相似外观案例");
      if (!result.results.length) view.append(create("p", "暂无匹配的已发布视觉案例", "muted"));
      for (const row of result.results) entry(view, row.image_metadata.image_id,
        [row.source_ref, row.locator, "知识 v" + row.version, "外观相似度 " + row.appearance_score].join(" · "),
        action("查看已发布案例", () => show(row.document_id, row.version), "text-button"));
    });
  }

  function alarmCard() {
    openForm("创建报警知识卡", [["title", "卡片标题"], ["equipment_model", "设备型号"],
      ["manufacturer", "设备厂家", "text", "", true], ["alarm_code", "报警代码"],
      ["description", "报警描述", "textarea"], ["trigger", "触发条件", "textarea"],
      ["possible_causes", "待核原因（逐行）", "textarea"], ["checks", "排查步骤（逐行）", "textarea"],
      ["manual_document_id", "已发布手册 ID"], ["manual_version", "手册知识版本", "number"], ["manual_locator", "原文位置"],
      ["applicable_version", "适用设备或程序版本"],
      ["visibility", "可见范围", {shared: "工作区共享", restricted: "仅负责人和审阅人员"}]],
    (values) => post(base + "/alarm-cards", {...values, manual_version: Number(values.manual_version),
      possible_causes: multiline(values.possible_causes), checks: multiline(values.checks)}), "创建审核草稿",
    (item) => show(item.id, item.versions[0].version));
  }

  function equipmentEvents() {
    const [start, end] = timeFields.map(([key, label]) => [key, label, "text"]);
    openForm("查询设备运行和报警", [["kind", "记录", {alarm: "报警和处置", telemetry: "运行数据", status: "设备状态"}],
      ...scopeFields, start, end, ["code", "报警代码或测点", "text", "", true]],
    (values) => get(base + "/equipment-events?" + query(values)), "查询结构化记录", (result) => {
      const view = panel("设备运行和报警");
      if (!result.records.length) view.append(create("p", "该时窗暂无记录", "muted"));
      if (result.truncated) view.append(create("p", "显示最近 200 条，请缩小时间窗", "muted"));
      for (const row of result.records) {
        const item = row.fields || row;
        const heading = item.alarm_code || item.code || item.measurement_code || item.point_id || item.state;
        entry(view, heading, [item.equipment_id, localTime(row.event_time || item.occurred_at), item.value, item.unit,
          item.handling_status || "", row.registry].filter(value => value != null && value !== "").join(" · "));
        view.append(evidenceDetails(row));
      }
    });
  }

  async function activity() {
    const data = await get(base + "/activity");
    const view = panel("知识更新日志");
    if (!data.records.length) view.append(create("p", "暂无可见更新", "muted"));
    const labels = {"knowledge.uploaded": "归档原件", "knowledge.parsed": "解析完成", "knowledge.approve": "审核通过",
      "knowledge.publish": "发布知识", "knowledge.retire": "版本失效", "knowledge.rollback": "回退版本",
      "knowledge.reject": "退回草稿", "knowledge.image_batch_created": "建立图片批次", "knowledge.image_received": "接收图片",
      "knowledge.image_recognized": "完成识读", "knowledge.image_reviewed": "人工复判", "learning.proposed": "创建经验草稿"};
    for (const row of data.records) entry(view, labels[row.action] || row.action,
      [row.actor, localTime(row.created_at), row.resource].join(" · "), evidenceDetails(row.detail));
  }

  if (canWrite()) toolbar.append(action("从 MES 收图", readMES), action("导入每日图片", readImport),
    action("新建报警知识卡", alarmCard));
  toolbar.append(action("图片批次", listBatches), action("图片档案", () => imageCatalog()),
    action("按图检索", similarImages), action("设备运行和报警", equipmentEvents), action("知识更新日志", activity));
  return {summary};
}
