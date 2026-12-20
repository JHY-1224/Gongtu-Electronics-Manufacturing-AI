import {createPlatform, platformLabels} from "./enterprise.js?v=073";

const $ = (id) => document.getElementById(id);
const state = {
  mode: "text", image: null, example: false, linkedInspection: null,
  selectedInspection: null, recording: null, answering: false, transcribing: false, voiceDraft: false, speechRecord: null,
  listRequest: 0, detailRequest: 0
};
const machineLabels = {pass: "通过", fail: "报警", unknown: "未提供"};
const reviewLabels = {confirmed_defect: "确认缺陷", false_call: "设备误报", reinspect: "需复检"};
const aoiReviewLabels = {...reviewLabels, false_call: "人工排除同点缺陷"};
const measurementLabels = {
  not_measured: "未录入", no_limits: "未提供限值", below_lower: "低于下限",
  above_upper: "高于上限", within_limits: "在限值内"
};
const workflowLabels = {
  awaiting_aoi: "待 AOI 复判", dismissed: "人工排除", awaiting_rework: "待返修",
  awaiting_retest: "待 AOI 复测", verified: "同点复测通过"
};
const workflowSteps = {
  awaiting_aoi: "aoi-review", awaiting_rework: "rework", awaiting_retest: "retest"
};
const stepLabels = {"aoi-review": "AOI 人工复判", rework: "返修完工", retest: "返修后 AOI 复测"};
const retestLabels = {pass: "通过", fail: "未通过", inconclusive: "证据不足"};
const axiCategories = {
  void: "疑似空洞", bridge: "疑似桥连", insufficient_solder: "疑似少锡",
  suspected_open: "疑似开焊", other: "其他可疑影像"
};
const axiView = {unspecified: "未提供", top_down: "俯视", oblique: "斜视", cross_section: "切层"};
const axiOrigins = {manual: "人工框选", device: "设备坐标", base_model: "模型候选"};
const axiReviews = {...reviewLabels, false_call: "排除候选"};

function create(tag, text, className) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (className) el.className = className;
  return el;
}

async function request(path, options) {
  const response = await fetch(path, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail;
    const message = typeof detail === "string" ? detail :
      Array.isArray(detail) ? detail.map((x) => x.msg).join("，") :
      detail?.errors?.join("，") || detail?.message || "服务未能完成请求";
    throw new Error(message);
  }
  return body;
}

function setStatus(target, text, failed = false) {
  target.textContent = text;
  target.classList.toggle("failure", failed);
}

async function updateModels() {
  const top = $("top-status");
  try {
    const data = await request("/api/status");
    let count = 0;
    for (const node of document.querySelectorAll("[data-engine]")) {
      const ready = data.models[node.dataset.engine]?.available &&
        (node.dataset.engine !== "speech" || data.models.tts?.available);
      node.textContent = ready ? "服务可用" : "未连接";
      node.classList.toggle("ready", !!ready);
      node.classList.toggle("missing", !ready);
      if (ready) count += 1;
    }
    top.classList.toggle("ready", count === 3);
    top.classList.toggle("partial", count !== 3);
    top.querySelector("span").textContent = data.busy ? "工途推理中" : "工途微调 " + count + " / 3";
  } catch {
    top.classList.remove("ready");
    top.classList.add("partial");
    top.querySelector("span").textContent = "服务连接失败";
    for (const node of document.querySelectorAll("[data-engine]")) {
      node.textContent = "连接失败";
      node.classList.remove("ready");
      node.classList.add("missing");
    }
  }
}

function stopRecording(discard = false) {
  const rec = state.recording;
  if (!rec) return;
  rec.discard = discard;
  if (rec.media.state !== "inactive") rec.media.stop();
}

const compact = matchMedia("(max-width: 790px)");
const sidebar = $("workbench-nav"), toggle = $("toggle-nav");
let collapsed = false;
function navigation(open = false) {
  const mobile = compact.matches;
  const expanded = mobile ? open : !collapsed;
  sidebar.classList.toggle("collapsed", !mobile && collapsed);
  toggle.setAttribute("aria-expanded", String(expanded));
  toggle.title = expanded ? "收起导航" : "展开导航";
  toggle.setAttribute("aria-label", toggle.title);
  $("nav-shade").hidden = !mobile || !open;
  sidebar.inert = mobile && !open;
  if (mobile) {
    document.querySelector(".topbar").prepend(toggle);
    document.querySelector(".top-actions").prepend($("return-chat"));
  } else {
    sidebar.prepend(toggle, $("return-chat"));
  }
}
toggle.addEventListener("click", () => {
  if (!compact.matches) collapsed = !collapsed;
  navigation($("nav-shade").hidden);
  toggle.focus();
});
$("nav-shade").addEventListener("click", () => { navigation(); toggle.focus(); });
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !$("nav-shade").hidden) {
    navigation();
    toggle.focus();
  }
});
compact.addEventListener("change", () => navigation());
$("workbench-help").addEventListener("click", () => $("guide-dialog").showModal());
navigation();

function page(name, params = {}, fromHistory = false) {
  if (!$("nav-shade").hidden) navigation();
  const isAssistant = name === "assistant";
  const isInspection = name === "inspection";
  if (!isAssistant) stopRecording(true);
  $("assistant-page").hidden = !isAssistant;
  $("inspection-page").hidden = !isInspection;
  $("platform-page").hidden = isAssistant || isInspection;
  $("route-label").textContent = platformLabels[name];
  const search = new URLSearchParams(params).toString();
  const hash = "#" + name + (search ? "?" + search : "");
  if (location.hash !== hash && !fromHistory) history.pushState(null, "", hash);
  for (const nav of document.querySelectorAll("[data-page]")) {
    const active = nav.dataset.page === (name === "evidence-work" ? "tasks" : name);
    nav.classList.toggle("active", active);
    if (active) nav.setAttribute("aria-current", "page");
    else nav.removeAttribute("aria-current");
  }
  if (isInspection) loadInspections();
  return platform.open(name, Object.fromEntries(new URLSearchParams(params)));
}

function updateAttachment() {
  const linked = state.linkedInspection;
  const name = linked ? linked.board_id + " · " + linked.event_id :
    state.image?.name || (state.example ? "DEMO · 模拟 AOI 图" : "");
  $("attachment").hidden = !name;
  $("attachment-label").textContent = name;
}

function resetImage() {
  state.image = null;
  state.example = false;
  $("question-image").value = "";
}

function setMode(mode) {
  if (mode !== "speech") stopRecording(true);
  if (mode !== "vision" && !state.linkedInspection?.image_url) resetImage();
  state.mode = mode;
  $("image-input").hidden = mode !== "vision" || !!state.linkedInspection?.image_url;
  $("audio-input").hidden = mode !== "speech";
  for (const el of document.querySelectorAll("[data-mode]")) {
    const pressed = el.dataset.mode === mode;
    el.classList.toggle("active", pressed);
    el.setAttribute("aria-pressed", String(pressed));
  }
  updateAttachment();
}

function showAnswer(data) {
  $("answer-text").textContent = data.answer.replace(/^#{1,6} +/gm, "").replace(/\*\*([^*]+)\*\*/g, "$1");
  const timing = (data.elapsed_ms / 1000).toFixed(1) + " 秒";
  const shortModel = data.answer_source === "calculation" ? "按项目公式计算" :
    (data.model_stages?.length ? "Qwen3-VL-8B → Qwen3.5-9B" : "Qwen3.5-9B");
  $("answer-meta").textContent = shortModel + " · " + timing +
    (data.input_source === "speech" ? " · 语音稿" : "") +
    (data.finish_reason === "length" ? " · 达到输出上限" : "");
  const refs = (data.references || []).map((item) => {
    const label = "[" + item.mark + "] " + item.title + (item.cited ? "" : " · 参考");
    const el = create(item.url ? "a" : "span", label, "reference");
    if (item.url) {
      el.href = item.url;
      el.target = "_blank";
      el.rel = "noreferrer";
    }
    return el;
  });
  $("answer-refs").replaceChildren(...refs);
  $("answer-card").hidden = false;
}

$("ask-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.answering || state.transcribing || state.recording) return;
  const question = $("question").value.trim();
  if (!question && !state.image && !state.example && !state.linkedInspection) {
    setStatus($("input-status"), "请先输入问题或选择证据。", true);
    $("question").focus();
    return;
  }
  const form = new FormData();
  form.append("question", question);
  form.append("input_source", state.voiceDraft && question ? "speech" : "typed");
  if (state.voiceDraft && state.speechRecord && question) form.append("speech_record_id", state.speechRecord);
  if (state.image) form.append("image", state.image);
  if (state.example) form.append("example", "true");
  if (state.linkedInspection) form.append("inspection_id", state.linkedInspection.id);
  state.answering = true;
  $("send").disabled = true;
  $("answer-card").hidden = true;
  setStatus($("input-status"), "正在调用工途微调服务…");
  try {
    showAnswer(await request("/api/assistant/ask", {method: "POST", body: form}));
    setStatus($("input-status"), "分析完成");
  } catch (error) {
    setStatus($("input-status"), error.message, true);
  } finally {
    state.answering = false;
    $("send").disabled = false;
    updateModels();
  }
});

async function transcribe(file) {
  if (!file || state.transcribing || state.answering) return;
  state.transcribing = true;
  $("send").disabled = true;
  $("record").disabled = true;
  $("question-audio").disabled = true;
  const form = new FormData();
  form.append("audio", file);
  setStatus($("voice-status"), "工途 Qwen3-ASR 正在转写…");
  try {
    const data = await request("/api/assistant/transcribe", {method: "POST", body: form});
    $("question").value = data.transcript.slice(0, 2000);
    state.voiceDraft = true;
    state.speechRecord = data.speech_record_id;
    const corrections = data.term_corrections?.length || 0;
    const candidates = [...new Set([
      ...(data.term_corrections || []).filter(item => item.requires_confirmation)
        .map(item => `${item.source}→${item.replacement}`),
      ...(data.identifier_suggestions || []).map(item => `${item.source}（可能 ${item.candidate}）`),
    ])];
    const review = (candidates.length ? ` 待核对 ${candidates.join("、")}。` : "") +
      (data.auxiliary_error || data.retry_error ? " 辅助复核未完成，请回听核对。" : "");
    setStatus($("voice-status"), corrections
      ? `机器稿已按术语及位号规则校正 ${corrections} 处。请回听核对板号、术语和数字，再提交分析。${review}`
      : `已填入机器转写稿。请核对板号与术语，再提交分析。${review}`);
    $("question").focus();
  } catch (error) {
    setStatus($("voice-status"), error.message, true);
  } finally {
    state.transcribing = false;
    $("send").disabled = false;
    $("record").disabled = false;
    $("question-audio").disabled = false;
    $("question-audio").value = "";
  }
}

$("record").addEventListener("click", async () => {
  if (state.recording) {
    stopRecording();
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
    setStatus($("voice-status"), "该浏览器暂不可录音，请上传语音文件。", true);
    return;
  }
  let stream;
  $("record").disabled = true;
  try {
    stream = await navigator.mediaDevices.getUserMedia({audio: true});
    if (state.mode !== "speech" || $("assistant-page").hidden) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    const recorder = new MediaRecorder(stream);
    const session = {media: recorder, discard: false};
    state.recording = session;
    const chunks = [];
    recorder.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
    recorder.onstop = () => {
      clearTimeout(session.timer);
      stream.getTracks().forEach((track) => track.stop());
      state.recording = null;
      $("record").textContent = "开始录音";
      if (session.discard) {
        setStatus($("voice-status"), "录音已关闭。");
        return;
      }
      const mime = recorder.mimeType || chunks[0]?.type || "audio/webm";
      const suffix = mime.includes("mp4") ? "m4a" : mime.includes("ogg") ? "ogg" : "webm";
      transcribe(new File(chunks, "voice." + suffix, {type: mime}));
    };
    recorder.onerror = () => {
      stopRecording(true);
      setStatus($("voice-status"), "录音中断，请上传语音文件。", true);
    };
    recorder.start();
    session.timer = setTimeout(() => stopRecording(), 59000);
    $("record").textContent = "结束并转写";
    setStatus($("voice-status"), "正在录音…");
  } catch {
    stream?.getTracks().forEach((track) => track.stop());
    state.recording = null;
    setStatus($("voice-status"), "无法访问麦克风，请检查权限或上传语音文件。", true);
  } finally {
    $("record").disabled = false;
  }
});

function renderRows(records) {
  const rows = records.map((record) => {
    const tr = create("tr");
    tr.classList.toggle("selected", record.id === state.selectedInspection?.id);
    tr.dataset.inspectionId = record.id;
    const identifying = create("td");
    const link = create("button", record.board_id);
    link.type = "button";
    link.addEventListener("click", () => selectInspection(record.id));
    if (record.axi) identifying.append(platform.selectFrame(record), " ");
    identifying.append(link, create("small", [record.event_id, record.location].filter(Boolean).join(" · ")));
    const status = record.axi ? (record.axi.candidate_count
      ? record.axi.reviewed_count + " / " + record.axi.candidate_count + " 已登记复判" : "待定位") :
      record.workflow ? workflowLabels[record.workflow.state] :
      record.review ? reviewLabels[record.review.decision] : "待复判";
    tr.append(identifying, create("td", record.stage),
      create("td", machineLabels[record.machine_result]),
      create("td", status));
    return tr;
  });
  $("inspection-rows").replaceChildren(...rows);
  $("ledger-empty").hidden = records.length > 0;
  $("ledger-empty").textContent = "没有匹配的检测记录。";
}

async function loadInspections() {
  const version = ++state.listRequest;
  const criteria = new URLSearchParams();
  if ($("stage-filter").value) criteria.set("stage", $("stage-filter").value);
  if ($("board-filter").value.trim()) criteria.set("board", $("board-filter").value.trim());
  if ($("side-filter").value) criteria.set("side", $("side-filter").value);
  if ($("location-filter").value.trim()) criteria.set("location", $("location-filter").value.trim());
  try {
    const body = await request("/api/inspections?" + criteria);
    if (version === state.listRequest) renderRows(body.records);
  } catch (error) {
    if (version !== state.listRequest) return;
    $("ledger-empty").hidden = false;
    $("ledger-empty").textContent = error.message;
  }
}

function renderDetail(row) {
  const changedSelection = row.id !== state.selectedInspection?.id;
  state.selectedInspection = row;
  for (const tr of $("inspection-rows").rows) {
    tr.classList.toggle("selected", tr.dataset.inspectionId === row.id);
  }
  $("detail-empty").hidden = true;
  $("detail-content").hidden = false;
  $("detail-head").textContent = row.board_id + " / " + row.stage;
  const values = [
    ["检测事件", row.event_id], ["来源", row.source], ["批次", row.lot || "未提供"],
    ["板面 / 位号", (row.side === "top" ? "正面" : "背面") + " / " + (row.location || "整板")],
    ["机器判定", machineLabels[row.machine_result]]
  ];
  if (row.inspected_at) values.push(["检测时间", row.inspected_at]);
  for (const [label, field] of [["产品 SN", "product_sn"], ["工单", "work_order"], ["设备", "equipment_id"], ["工序", "process"]]) {
    if (row[field]) values.push([label, row[field]]);
  }
  if (row.recipe_revision) values.push(["配方版本", row.recipe_revision]);
  if (row.panel_id) values.push(["拼板 / 板位", row.panel_id + " / " + row.panel_position]);
  if (row.evidence_sha256) values.push(["原件 SHA-256", row.evidence_sha256]);
  $("detail-facts").replaceChildren(...values.map(([label, value]) => {
    const line = create("dl");
    line.append(create("dt", label), create("dd", value));
    return line;
  }));
  const img = $("detail-image");
  img.hidden = !row.image_url || Boolean(row.axi);
  if (!img.hidden) img.src = row.image_url;
  else img.removeAttribute("src");
  renderMeasurements(row.measurement_checks);
  renderWorkflow(row);
  renderAxi(row, changedSelection);
  $("add-review").hidden = Boolean(row.workflow || row.axi);
  $("review-history").replaceChildren(...row.review_history.toReversed().map((review) => {
    const node = create("article");
    node.append(create("strong", "第 " + review.revision + " 次 · " + reviewLabels[review.decision] + " · " + review.reviewer),
      create("p", review.note));
    return node;
  }));
}

const axiCanvas = $("axi-image");
const axiContext = axiCanvas.getContext("2d");
let axiRaster = null;
let activeBox = null;
let drawingAxi = false;
let pointerBox = null;

function axiIdentity(row) {
  return {
    board_id: row.board_id, side: row.side, location: row.location,
    image_sha256: row.evidence_sha256
  };
}

function openInspectionLink(label, id) {
  const button = create("button", label, "text-button");
  button.type = "button";
  button.addEventListener("click", () => selectInspection(id));
  return button;
}

function axiMessage(text, error = false) {
  setStatus($("axi-message"), text, error);
  $("axi-message").hidden = !text;
}

function renderAxi(row, changedSelection) {
  $("axi-detail").hidden = !row.axi;
  $("axi-import").hidden = !row.location || Boolean(row.axi);
  const links = $("axi-links");
  links.hidden = !row.axi && !row.axi_links?.length;
  links.replaceChildren(...(row.axi ? [openInspectionLink("回到关联的台账点位", row.axi.target_id)] :
    (row.axi_links || []).map((link) => openInspectionLink("AXI · " + link.image_id + " · " + axiView[link.view], link.id))));
  if (!row.axi) return;
  const meta = row.axi;
  $("axi-frame-review").textContent = row.review ? "追加整图复判" : "整图复判";
  $("axi-frame-review-status").textContent = row.review
    ? "整图复判 " + row.review.revision + " · " + axiReviews[row.review.decision] : "待整图复判";
  if (changedSelection) {
    activeBox = null;
    pointerBox = null;
    drawingAxi = false;
    $("axi-draw").setAttribute("aria-pressed", "false");
    axiMessage("");
  }
  $("axi-original").href = meta.original_url;
  const facts = [
    ["图号", meta.image_id], ["视图 / 覆盖", axiView[meta.view] + " / " + (meta.image_scope === "whole_board" ? "整板" : "局部视场")],
    ["像素坐标", meta.width + " × " + meta.height + " · 原图方向"],
    ["来源类型", meta.provenance === "research_sample" ? "研究样例" : "设备导出"]
  ];
  if (meta.source_ref) facts.push(["来源索引", meta.source_ref]);
  $("axi-meta").replaceChildren(...facts.map(([label, value]) => {
    const line = create("dl");
    line.append(create("dt", label), create("dd", value));
    return line;
  }));
  if (meta.candidates.length && !meta.candidates.some((item) => item.id === activeBox)) {
    activeBox = meta.candidates[0].id;
  }
  $("axi-locations").replaceChildren(...meta.candidates.map((item, index) => {
    const result = create("li");
    result.classList.toggle("active", item.id === activeBox);
    const selectBox = create("button", (index + 1) + "  " + axiCategories[item.category], "text-button");
    selectBox.type = "button";
    selectBox.addEventListener("click", () => {
      activeBox = item.id;
      for (const other of $("axi-locations").children) other.classList.toggle("active", other === result);
      repaintAxi();
    });
    result.append(selectBox, create("small", [axiOrigins[item.origin], item.origin_ref, "[" + item.box.join(", ") + "]"].join(" · ")));
    result.append(create("p", item.note));
    if (item.review_history.length) {
      const history = create("details");
      history.append(create("summary", "复判 " + item.review.revision + " · " + axiReviews[item.review.decision]));
      for (const review of item.review_history.toReversed()) {
        history.append(create("small", "第 " + review.revision + " 次 · " + review.reviewer + " · " + axiReviews[review.decision]));
        history.append(create("p", review.note));
      }
      result.append(history);
    }
    const button = create("button", item.review ? "追加复判" : "人工复判", "button secondary");
    button.type = "button";
    button.addEventListener("click", () => openAxiReview(row, item, index + 1));
    result.append(button);
    return result;
  }));
  if (axiRaster?.path !== row.image_url) {
    const image = new Image();
    axiRaster = {path: row.image_url, image};
    axiCanvas.hidden = true;
    image.onload = () => {
      if (axiRaster?.image !== image || state.selectedInspection?.id !== row.id) return;
      axiCanvas.width = image.naturalWidth;
      axiCanvas.height = image.naturalHeight;
      axiCanvas.hidden = false;
      repaintAxi();
    };
    image.onerror = () => {
      if (state.selectedInspection?.id === row.id) axiMessage("AXI 预览读取失败，请重新打开该记录。", true);
      if (axiRaster?.image === image) axiRaster = null;
    };
    image.src = row.image_url;
  } else {
    axiCanvas.hidden = !axiRaster.image.naturalWidth;
    if (!axiCanvas.hidden && (axiCanvas.width !== axiRaster.image.naturalWidth || axiCanvas.height !== axiRaster.image.naturalHeight)) {
      axiCanvas.width = axiRaster.image.naturalWidth;
      axiCanvas.height = axiRaster.image.naturalHeight;
    }
    repaintAxi();
  }
}

function repaintAxi() {
  const row = state.selectedInspection;
  if (!row?.axi || !axiRaster?.image.naturalWidth || axiRaster.path !== row.image_url) return;
  axiContext.drawImage(axiRaster.image, 0, 0, axiCanvas.width, axiCanvas.height);
  const scaleX = axiCanvas.width / row.axi.width;
  const scaleY = axiCanvas.height / row.axi.height;
  const color = {confirmed_defect: "#ff7466", false_call: "#e0e2e3", reinspect: "#ffdb74"};
  const fontSize = Math.max(10, Math.round(axiCanvas.width / 42));
  axiContext.font = "bold " + fontSize + "px sans-serif";
  function paint([x1, y1, x2, y2], stroke, active, number) {
    const x = x1 * scaleX, y = y1 * scaleY;
    axiContext.lineWidth = Math.max(1, axiCanvas.width / (active ? 220 : 460));
    axiContext.strokeStyle = stroke;
    axiContext.strokeRect(x, y, (x2 - x1) * scaleX, (y2 - y1) * scaleY);
    if (number) {
      const width = axiContext.measureText(number).width + 6;
      axiContext.fillStyle = stroke;
      axiContext.fillRect(x, y, width, fontSize + 3);
      axiContext.fillStyle = "#112020";
      axiContext.fillText(number, x + 3, y + fontSize);
    }
  }
  row.axi.candidates.forEach((item, i) =>
    paint(item.box, color[item.review?.decision] || "#8df3ff", item.id === activeBox, String(i + 1)));
  if (pointerBox) paint(originalBox(pointerBox.start, pointerBox.end), "#ffffff", true);
}

function renderMeasurements(measurements) {
  const panel = $("detail-measurements");
  panel.hidden = !measurements.length;
  if (!measurements.length) return;
  const table = create("table");
  table.append(create("caption", "检测量测"));
  const header = table.createTHead().insertRow();
  for (const name of ["测量项", "实测值", "下限 / 上限", "核对"]) header.append(create("th", name));
  const rows = table.createTBody();
  for (const m of measurements) {
    const tr = rows.insertRow();
    tr.append(create("td", m.feature), create("td", m.value + " " + m.unit),
      create("td", (m.lower ?? "—") + " / " + (m.upper ?? "—")),
      create("td", measurementLabels[m.result], ["below_lower", "above_upper"].includes(m.result) ? "outside" : ""));
  }
  panel.replaceChildren(table);
}

function renderWorkflow(row) {
  const flow = row.workflow;
  $("workflow").hidden = !flow;
  const originals = $("detail-imports");
  originals.hidden = !row.spi_imports?.length;
  originals.replaceChildren(...(row.spi_imports || []).map((file) => {
    const link = create("a", file.filename, "text-button");
    link.href = "/api/inspections/spi/imports/" + file.sha256;
    link.download = "";
    link.title = file.sha256;
    const line = create("div");
    line.append(create("span", "SPI 原件"), link, create("small", file.sha256.slice(0, 12) + "…"));
    return line;
  }));
  if (!flow) return;
  $("workflow-state").replaceChildren(create("span", workflowLabels[flow.state], "workflow-badge " + flow.state));
  const step = workflowSteps[flow.state];
  $("workflow-action").hidden = !step;
  $("workflow-action").textContent = step ? "登记" + stepLabels[step] : "";
  $("workflow-hint").textContent = flow.state === "verified" ? "结论范围仅限本次复测焊盘。" :
    flow.state === "dismissed" ? "该点已由人工排除，保留 SPI 初检与复判依据。" : "";
  $("workflow-hint").hidden = !$("workflow-hint").textContent;
  $("workflow-history").replaceChildren(...flow.history.map((action) => {
    const item = create("li");
    const decision = (action.step === "retest" ? retestLabels : aoiReviewLabels)[action.decision];
    const heading = stepLabels[action.step] + (decision ? " · " + decision : "");
    item.append(create("strong", heading));
    item.append(create("small", [action.completed_at || action.observed_at, action.operator || action.reviewer].join(" · ")));
    const origin = action.work_order || action.source + " / " + action.event_id;
    item.append(create("small", origin + " · 证据 " + action.evidence_ref));
    if (action.step !== "rework") {
      const coverage = action.step === "retest" ? (action.coverage_complete ? " · 同点覆盖完整" : " · 覆盖不完整") : "";
      item.append(create("small", "设备判定：" + machineLabels[action.machine_result] + coverage));
    }
    item.append(create("p", action.note));
    if (action.aoi_inspection_id) {
      const button = create("button", "查看关联 AOI 记录", "text-button");
      button.type = "button";
      button.addEventListener("click", () => selectInspection(action.aoi_inspection_id));
      item.append(button);
    }
    return item;
  }));
}

async function selectInspection(ident) {
  const version = ++state.detailRequest;
  try {
    const row = await request("/api/inspections/" + encodeURIComponent(ident));
    if (version === state.detailRequest) renderDetail(row);
  } catch (error) {
    if (version !== state.detailRequest) return;
    $("detail-empty").textContent = error.message;
    $("detail-empty").hidden = false;
    $("detail-content").hidden = true;
    state.selectedInspection = null;
  }
}

function value(data, field) {
  return String(data.get(field) ?? "").trim();
}
function openDialog(id) {
  const dialog = $(id);
  const form = dialog.querySelector("form");
  form.reset();
  setStatus(form.querySelector(".form-message"), "");
  dialog.showModal();
}

async function submitDialog(event, send, onSaved = (record) => {
  state.detailRequest += 1;
  renderDetail(record);
  loadInspections();
}) {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = form.querySelector("[type=submit]");
  const status = form.querySelector(".form-message");
  submit.disabled = true;
  setStatus(status, "正在保存…");
  try {
    const result = await send(new FormData(form));
    form.closest("dialog").close();
    onSaved(result);
  } catch (error) {
    setStatus(status, error.message, true);
  } finally {
    submit.disabled = false;
  }
}

$("event-form").addEventListener("submit", (event) => submitDialog(event, (data) => {
  const fields = ["source", "event_id", "board_id", "stage", "side", "machine_result"];
  const entry = Object.fromEntries(fields.map((key) => [key, value(data, key)]));
  entry.lot = value(data, "lot") || null;
  entry.location = value(data, "location") || null;
  entry.inspected_at = value(data, "inspected_at") || null;
  for (const key of ["product_sn", "work_order", "equipment_id", "process"]) entry[key] = value(data, key) || null;
  const m = ["feature", "unit", "value", "lower", "upper"];
  if (m.some((key) => value(data, key))) {
    entry.measurement = Object.fromEntries(m.map((key) => [key, value(data, key) || null]));
  }
  const multipart = new FormData();
  multipart.append("event", JSON.stringify(entry));
  const image = data.get("image");
  if (image?.size) multipart.append("image", image);
  return request("/api/inspections", {method: "POST", body: multipart});
}));

$("spi-form").addEventListener("submit", (event) => submitDialog(event, (form) =>
  request("/api/inspections/spi/import", {method: "POST", body: form}), (result) => {
    $("stage-filter").value = "SPI";
    $("board-filter").value = "";
    $("side-filter").value = "";
    $("location-filter").value = "";
    const message = $("ledger-message");
    message.hidden = false;
    message.textContent = "SPI 导入完成 · 新增 " + result.created + " 条 · 已存在 " + result.existing + " 条。";
    selectInspection(result.inspection_ids[0]);
    loadInspections();
  }));

function jsonPost(path, body) {
  return request(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
}

let axiImportTarget;
$("axi-import").addEventListener("click", () => {
  axiImportTarget = state.selectedInspection;
  $("axi-import-context").textContent = [axiImportTarget.board_id, axiImportTarget.event_id, axiImportTarget.location].join(" / ");
  openDialog("axi-import-dialog");
  const fields = $("axi-import-form").elements;
  fields.side.value = axiImportTarget.side;
  fields.location.value = axiImportTarget.location;
});
$("axi-import-form").addEventListener("submit", (event) => submitDialog(event, (form) => {
  const entry = Object.fromEntries([...form].filter(([key]) => key !== "file").map(([key, text]) => [key, text.trim()]));
  entry.inspected_at ||= null;
  entry.source_ref ||= null;
  const multipart = new FormData();
  multipart.append("event", JSON.stringify(entry));
  multipart.append("file", form.get("file"));
  return request("/api/inspections/" + axiImportTarget.id + "/axi", {method: "POST", body: multipart});
}, (row) => {
  $("stage-filter").value = "AXI";
  $("board-filter").value = row.board_id;
  $("side-filter").value = row.side;
  $("location-filter").value = row.location;
  $("ledger-message").hidden = false;
  $("ledger-message").textContent = "AXI 原图已关联 · " + row.axi.image_id;
  state.detailRequest += 1;
  renderDetail(row);
  loadInspections();
}));

function originalBox(start, end) {
  return [
    Math.floor(Math.min(start.x, end.x)), Math.floor(Math.min(start.y, end.y)),
    Math.ceil(Math.max(start.x, end.x)), Math.ceil(Math.max(start.y, end.y))
  ];
}
function axiPointer(event) {
  const bounds = axiCanvas.getBoundingClientRect();
  const {width, height} = state.selectedInspection.axi;
  const x = (event.clientX - bounds.left) * width / bounds.width;
  const y = (event.clientY - bounds.top) * height / bounds.height;
  return {x: Math.min(width, Math.max(0, x)), y: Math.min(height, Math.max(0, y))};
}

let axiLocationTarget;
function openAxiLocation(box) {
  axiLocationTarget = state.selectedInspection;
  const meta = axiLocationTarget.axi;
  $("axi-location-context").textContent = meta.image_id + " · 原图 " + meta.width + " × " + meta.height + " 像素 · 左上为原点";
  openDialog("axi-location-dialog");
  const fields = $("axi-location-form").elements;
  for (const [i, key] of ["x1", "y1", "x2", "y2"].entries()) {
    fields[key].max = (i % 2 === 0 ? meta.width : meta.height);
    if (box) fields[key].value = box[i];
  }
}

$("axi-add-location").addEventListener("click", () => openAxiLocation());
$("axi-draw").addEventListener("click", () => {
  if (axiCanvas.hidden || !axiRaster?.image.naturalWidth) return;
  drawingAxi = !drawingAxi;
  $("axi-draw").setAttribute("aria-pressed", String(drawingAxi));
  axiMessage(drawingAxi ? "在原图预览上拖出一个框。" : "");
});
axiCanvas.addEventListener("pointerdown", (event) => {
  if (!drawingAxi || !event.isPrimary || event.button !== 0) return;
  const point = axiPointer(event);
  pointerBox = {start: point, end: point};
  axiCanvas.setPointerCapture(event.pointerId);
});
axiCanvas.addEventListener("pointermove", (event) => {
  if (!pointerBox || !event.isPrimary) return;
  pointerBox.end = axiPointer(event);
  repaintAxi();
});
axiCanvas.addEventListener("pointercancel", () => {
  pointerBox = null;
  repaintAxi();
});
axiCanvas.addEventListener("pointerup", (event) => {
  if (!pointerBox || !event.isPrimary) return;
  const end = axiPointer(event);
  const start = pointerBox.start;
  pointerBox = null;
  repaintAxi();
  if (Math.abs(end.x - start.x) < 1 || Math.abs(end.y - start.y) < 1) return;
  drawingAxi = false;
  $("axi-draw").setAttribute("aria-pressed", "false");
  axiMessage("");
  openAxiLocation(originalBox(start, end));
});
$("axi-location-form").addEventListener("submit", (event) => submitDialog(event, async (form) => {
  const payload = {...axiIdentity(axiLocationTarget), origin: value(form, "origin"), origin_ref: value(form, "origin_ref"),
    category: value(form, "category"), note: value(form, "note"),
    box: ["x1", "y1", "x2", "y2"].map((key) => Number(value(form, key)))};
  const result = await jsonPost("/api/inspections/" + axiLocationTarget.id + "/axi/locations", payload);
  activeBox = result.location_ids[0];
  return result.inspection;
}));

let axiReviewTarget;
function openAxiReview(row, candidate, index) {
  axiReviewTarget = {row, candidate};
  $("axi-review-title").textContent = candidate ? "AXI 定位框人工复判" : "AXI 整图复判";
  if (candidate) {
    activeBox = candidate.id;
    repaintAxi();
  }
  const scope = candidate ? "框 " + index + " [" + candidate.box.join(", ") + "]" : "整图 " + row.axi.image_id;
  $("axi-review-context").textContent = row.board_id + " / " + row.location + " · " + scope;
  openDialog("axi-review-dialog");
}
$("axi-frame-review").addEventListener("click", () => openAxiReview(state.selectedInspection));
$("axi-review-form").addEventListener("submit", (event) => submitDialog(event, (form) => {
  const {row, candidate} = axiReviewTarget;
  const review = candidate ? candidate.review : row.review;
  const body = {...axiIdentity(row), board_id: value(form, "board_id"), reviewer: value(form, "reviewer"),
    decision: value(form, "decision"), note: value(form, "note"), expected_revision: review?.revision || 0};
  const endpoint = candidate ? "/locations/" + candidate.id + "/reviews" : "/frame-reviews";
  return jsonPost("/api/inspections/" + row.id + "/axi" + endpoint, body);
}));

$("axi-suggest").addEventListener("click", async () => {
  const row = state.selectedInspection;
  const button = $("axi-suggest");
  const selected = () => state.selectedInspection?.id === row.id;
  button.disabled = true;
  axiMessage("工途视觉模型正在定位…");
  try {
    const result = await jsonPost("/api/inspections/" + row.id + "/axi/suggest", axiIdentity(row));
    if (selected()) {
      // Read again so a concurrent human review isn't replaced by an earlier response.
      await selectInspection(row.id);
      if (selected()) axiMessage(result.location_ids.length
        ? "返回 " + result.location_ids.length + " 个候选 · 新增 " + result.created + " 个。请逐框复判。"
        : "模型未给出候选。可使用设备坐标或人工框选。");
    }
    loadInspections();
  } catch (error) {
    if (selected()) axiMessage(error.message, true);
  } finally {
    button.disabled = false;
    updateModels();
  }
});

const aoiFields = [
  ["source", "AOI 设备来源"], ["event_id", "AOI 事件号"],
  ["observed_at", "实际检测时间（含时区）"], ["reviewer", "人工复核人"],
  ["machine_result", "AOI 设备判定", machineLabels]
];
const actionFields = {
  "aoi-review": [...aoiFields, ["decision", "人工复判结论", aoiReviewLabels]],
  rework: [["work_order", "返修单号"], ["operator", "返修人"], ["completed_at", "返修完工时间（含时区）"]],
  retest: [...aoiFields, ["coverage_complete", "同点证据覆盖", {false: "不完整", true: "完整"}],
    ["decision", "复测结论", {inconclusive: "证据不足", ...retestLabels}]]
};
function actionField([name, title, options]) {
  const label = create("label", title);
  const input = create(options ? "select" : "input");
  input.name = name;
  input.required = true;
  if (options) {
    const placeholder = create("option", "请选择");
    placeholder.value = "";
    input.append(placeholder);
    for (const [value, text] of Object.entries(options)) {
      const option = create("option", text);
      option.value = value;
      input.append(option);
    }
  } else {
    input.maxLength = 100;
    if (name.endsWith("_at")) input.placeholder = "2026-12-10T09:14:00+08:00";
  }
  label.append(input);
  return label;
}

let workflowTarget;
$("workflow-action").addEventListener("click", () => {
  const selected = state.selectedInspection;
  const step = workflowSteps[selected.workflow.state];
  if (!step) return;
  workflowTarget = {id: selected.id, revision: selected.workflow.revision, step};
  $("workflow-dialog-title").textContent = "登记" + stepLabels[step];
  $("workflow-context").textContent = [selected.board_id, selected.lot, selected.location, selected.event_id].join(" / ");
  $("workflow-fields").replaceChildren(...actionFields[step].map(actionField));
  const form = $("workflow-form");
  openDialog("workflow-dialog");
  form.elements.lot.value = selected.lot;
  form.elements.side.value = selected.side;
  form.elements.location.value = selected.location;
});
$("workflow-form").addEventListener("submit", (event) => submitDialog(event, (data) => {
  const {step, id, revision} = workflowTarget;
  const body = Object.fromEntries([...data].map(([name, text]) => [name, text.trim()]));
  if (step === "retest") body.coverage_complete = body.coverage_complete === "true";
  body.expected_revision = revision;
  return request("/api/inspections/" + id + "/workflow/" + step, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
  });
}));

let reviewTarget;
$("add-review").addEventListener("click", () => {
  reviewTarget = state.selectedInspection;
  $("review-context").textContent = reviewTarget.board_id + " / " + reviewTarget.event_id;
  openDialog("review-dialog");
});
$("review-form").addEventListener("submit", (event) => submitDialog(event, (data) => {
  const captured = reviewTarget;
  const body = {
    board_id: value(data, "board_id"), reviewer: value(data, "reviewer"),
    decision: value(data, "decision"), note: value(data, "note"),
    event_id: captured.event_id, side: captured.side, location: captured.location,
    expected_revision: captured.review?.revision || 0
  };
  return request("/api/inspections/" + captured.id + "/reviews", {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
  });
}));

$("analyze-inspection").addEventListener("click", () => {
  state.voiceDraft = false;
  state.linkedInspection = state.selectedInspection;
  resetImage();
  page("assistant");
  setMode(state.linkedInspection.image_url ? "vision" : "text");
  $("question").value = "请根据这条同板检测记录，说明可确认的事实、证据缺口和下一步复核动作。";
  $("question").focus();
});
$("use-example").addEventListener("click", () => {
  state.voiceDraft = false;
  state.linkedInspection = null;
  resetImage();
  state.example = true;
  setMode("vision");
  $("question").value = "这张装联板光学图上能观察到哪些器件与接口？还需什么证据复核焊接质量？";
  $("question").focus();
});
$("clear-attachment").addEventListener("click", () => {
  resetImage();
  state.linkedInspection = null;
  setMode(state.mode);
});
$("question-image").addEventListener("change", (event) => {
  state.image = event.target.files[0] || null;
  state.example = false;
  updateAttachment();
});
$("question-audio").addEventListener("change", (event) => transcribe(event.target.files[0]));
$("filter").addEventListener("submit", (event) => { event.preventDefault(); loadInspections(); });
$("new-inspection").addEventListener("click", () => openDialog("event-dialog"));
$("mapped-inspection").addEventListener("click", () => platform.mappedImport());
$("import-spi").addEventListener("click", () => openDialog("spi-dialog"));
$("open-ledger").addEventListener("click", () => page("inspection"));
$("reload-status").addEventListener("click", updateModels);
for (const el of document.querySelectorAll(".close-dialog")) {
  el.addEventListener("click", () => el.closest("dialog").close());
}
for (const el of document.querySelectorAll("[data-page]")) el.addEventListener("click", () => page(el.dataset.page));
for (const el of document.querySelectorAll("[data-mode]")) el.addEventListener("click", () => setMode(el.dataset.mode));
for (const el of document.querySelectorAll("[data-question]")) {
  el.addEventListener("click", () => {
    state.voiceDraft = false;
    $("question").value = el.dataset.question;
    $("question").focus();
  });
}
$("question").addEventListener("input", () => {
  if (!$("question").value.trim()) state.voiceDraft = false;
});
window.addEventListener("pagehide", () => stopRecording(true));
let wasLoggedIn = false;
const platform = createPlatform({request, create, navigate: page, onAuth: (loggedIn) => {
  if (loggedIn !== wasLoggedIn) window.dispatchEvent(new Event("gongtu-auth-change"));
  $("answer-tts").hidden = !loggedIn;
  if (!loggedIn && wasLoggedIn) {
    state.speechRecord = null;
    $("answer-card").hidden = true;
    $("answer-audio").hidden = true;
    $("answer-audio").pause();
    $("answer-audio").removeAttribute("src");
    $("question").value = "";
    state.voiceDraft = false;
    state.linkedInspection = null;
    resetImage();
    updateAttachment();
  }
  wasLoggedIn = loggedIn;
}});
let speechUrl;
$("answer-tts").addEventListener("click", async () => {
  const button = $("answer-tts"), player = $("answer-audio");
  button.disabled = true;
  try {
    const response = await fetch("/api/platform/tts", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text: $("answer-text").textContent.trim().slice(0, 1600)})
    });
    if (!response.ok) {
      const error = await response.json();
      throw new Error(error.detail || "语音播报失败");
    }
    if (speechUrl) URL.revokeObjectURL(speechUrl);
    speechUrl = URL.createObjectURL(await response.blob());
    player.src = speechUrl;
    player.hidden = false;
  } catch (error) {
    setStatus($("input-status"), error.message, true);
  } finally { button.disabled = false; }
});
function openLocation() {
  const [target, search] = location.hash.slice(1).split("?", 2);
  if (Object.hasOwn(platformLabels, target)) page(target, new URLSearchParams(search), true);
  else {
    page("assistant", {}, true);
    if (!location.hash || location.hash === "#chat") {
      stopRecording(true);
      $("assistant-page").hidden = true;
    }
  }
}
openLocation();
window.addEventListener("hashchange", openLocation);
updateModels();
