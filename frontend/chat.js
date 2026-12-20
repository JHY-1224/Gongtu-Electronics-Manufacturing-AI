import {examples, icon, shell} from "./chat-view.js?v=3";

const host = document.getElementById("chat-home");
const workbench = document.querySelector(".shell");
const root = host.attachShadow({mode:"open"});
root.innerHTML = shell;
const $ = id => root.getElementById(id);
const input = $("text");
const conversations = [];
let current = null, picks = [], voice = null, recording = null, player = null;
let account, request, sessionCheck = 0, lastWorkspace = "#dashboard";

function element(tag, text, style) {
  const el = document.createElement(tag);
  if (style) el.className = style;
  if (text != null) el.textContent = text;
  return el;
}
function button(title, handler, symbol = "") {
  const b = element("button", title, "text-button");
  b.type = "button";
  if (symbol) b.insertAdjacentHTML("afterbegin", icon(symbol));
  b.onclick = handler;
  return b;
}
async function api(path, options = {}) {
  const res = await fetch("/api/" + path, {cache:"no-store", ...options});
  if (res.ok && res.headers.get("content-type")?.startsWith("audio/")) return res.blob();
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "请求失败，请检查输入和服务状态。");
  return data;
}
function notify(text = "") {
  $("error").hidden = !text;
  $("error").firstElementChild.textContent = text;
}
$("dismiss").onclick = () => notify();
function toggleSide(open) {
  $("side").classList.toggle("open", open);
  $("menu").setAttribute("aria-expanded", String(open));
}
$("menu").onclick = () => toggleSide(true);
$("scrim").onclick = () => toggleSide(false);
$("close").onclick = () => $("panel").close();
function modal(title, ...children) {
  toggleSide(false);
  $("title").textContent = title;
  $("content").replaceChildren(...children);
  $("panel").showModal();
}
$("guide").onclick = () => modal("从一个具体问题开始",
  ...["Enter 发送，Shift + Enter 换行。追问可带入上一轮的简短文字记录，换题请开启新对话。",
      "支持粘贴、拖放或选择最多 3 张静态图片，按顺序逐张分析。追问图片细节时请重新附图。",
      "上传或录制语音后先核对文字，再发送。工途转写在登录后留档，百炼转写仅回填。工途播报使用 Serena。",
      "对话历史只在本页保留，刷新、关闭或换账号后清除。工作台留档独立保存。使用百炼会将确认的内容发送至阿里云。",
      "停止等待不会中断已在服务端运行的推理。配方变更和质量放行仍需现场授权。"].map(s=>element("p",s)));

function refreshControls() {
  const busy = !!request || !!recording;
  input.disabled = busy;
  for (const id of ["new","clear","picture","audio","images","sound","model-picker","use-project"]) $(id).disabled = busy;
  for (const b of root.querySelectorAll(".example-card,.history-item,.remove-image")) b.disabled = busy;
  $("mic").disabled = !!request || !!recording?.stopping;
  $("chat-send").disabled = !!recording || (!request && !input.value.trim() && !picks.length);
  $("chat-send").classList.toggle("stop", !!request);
  $("chat-send").setAttribute("aria-label", request ? "停止等待" : "发送消息");
  $("chat-send").innerHTML = icon(request ? "close" : "arrow");
}
function speechStatus(text = "") {
  $("speech").textContent = text;
  $("speech").hidden = !text;
}
function release(files) {
  files.forEach(f => URL.revokeObjectURL(f.url));
}
function stopAudio() {
  if (!player) return;
  player.pause();
  URL.revokeObjectURL(player.src);
  player.remove();
  player = null;
}
function clearDraft() {
  release(picks);
  picks = [];
  voice = null;
  input.value = "";
  speechStatus();
  notify();
  renderPicks();
}
function dispose(thread) {
  for (const turn of thread.turns) release(turn.images);
}
function resetAccount() {
  request?.abort();
  stopRecording(true);
  stopAudio();
  conversations.forEach(dispose);
  conversations.length = 0;
  $("chat-filter").value = "";
  $("panel").close();
  select(null);
}
async function checkSession() {
  const check = ++sessionCheck;
  try {
    const session = await api("platform/session", {signal:AbortSignal.timeout(10000)});
    if (check !== sessionCheck) return false;
    const actor = session.actor;
    const changed = account && account.actor?.username !== actor?.username;
    if (changed) resetAccount();
    account = session;
    $("account").textContent = actor?.display_name || "访客工作空间";
    $("account-action").textContent = actor ? "账号" : "登录";
    $("user").title = actor ? "在工作台管理账号" : "登录企业工作台";
    $("hint").textContent = session.protected_workspace && !actor ? "请先登录工作台再提问" : "当前页面内保留对话";
    if (changed) notify("账号已切换，上一会话已清除。");
    return !changed;
  } catch {
    if (check === sessionCheck) {
      if (account?.actor) resetAccount();
      account = null;
      $("account").textContent = "会话待确认";
      $("account-action").textContent = "登录";
      notify("无法核对会话，请检查本机服务。");
    }
    return false;
  }
}
function login() {
  location.hash = "dashboard";
  if (!account?.actor) document.getElementById("staff-session").click();
}
$("user").onclick = login;
async function authorize() {
  if (!await checkSession()) return false;
  if (account.protected_workspace && !account.actor) {
    login();
    return false;
  }
  return true;
}
const projectLabel = "工途微调服务";
const cloudProvider = {name:"阿里云百炼"};
const cloudNames = {decision:"是非判断", chat:"文字问答", vision:"图片分析", speech:"录音转写"};
let chosen = null, catalog, serviceCheck, connectionReady = false;

function cloudRoute(images, audio = false) {
  if (audio) return {id:catalog.speech,name:"Paraformer",kind:"speech"};
  if (images.length) return {id:catalog.vision,name:"千问 4 视觉",kind:"vision"};
  return catalog.models.find(m => m.id === "qwen4-35b-a3b") || catalog.models.find(m => m.kind === "chat");
}
function chooseModel(choice) {
  chosen = choice;
  $("model").textContent = choice ? choice.name : projectLabel;
  $("model-picker").title = choice ? "本次使用阿里云百炼" : "选择服务";
  $("model-picker").classList.toggle("cloud-picked", !!choice);
  $("model-picker").querySelector(".status-dot").classList.toggle("online", choice ? !!catalog?.configured : connectionReady);
  $("cloud-hint").hidden = !choice;
  if (choice) $("cloud-label").textContent = "仅本次 · 按内容选择百炼服务，发送前需确认";
}
$("use-project").onclick = () => chooseModel(null);
function modelOption(name, detail, handler, selected = false) {
  const row = button("",handler);
  row.className = "model-option";
  row.setAttribute("aria-pressed", String(selected));
  row.append(element("strong",name),element("small",detail));
  return row;
}
async function openModels(turn = null) {
  await serviceCheck;
  if (request || recording || host.hidden) return;
  if (turn && catalog?.configured && account?.actor) {
    return confirmCloud(cloudRoute(turn.images),turn);
  }
  const project = modelOption(projectLabel + " · 默认",
    connectionReady ? "私有 GPU · 文字、图像、语音" : "未连接 · 不会自动转发到云端", () => {
      chooseModel(null);$("panel").close();input.focus();
    },!chosen);
  project.dataset.provider = "project";
  const cloud = modelOption(cloudProvider.name,
    !catalog?.configured ? "备用服务 · 尚未配置" : !account?.actor ? "登录后使用备用服务" : "备用和参考 · 按输入匹配文字、图片或录音", () => {
      $("panel").close();
      if (!account?.actor) return login();
      chooseModel(cloudProvider);
      input.focus();
    },!!chosen);
  cloud.dataset.provider = "bailian";
  cloud.disabled = !catalog?.configured;
  const rows = [project,cloud];
  const note = element("p","发送前逐次确认。免费额度用尽后可能收费。","model-note");
  const quota = element("a","查看额度 ↗");
  quota.href = "https://bailian.console.aliyun.com/cn-beijing/costing-balance/free-quota";
  quota.target = "_blank";
  quota.rel = "noopener noreferrer";
  note.append(quota);
  rows.push(note);
  rows.push(button("查看服务状态",()=>models(true)));
  modal("选择服务",...rows);
}
async function models(show = false) {
  try {
    const [info, cloud] = await Promise.all([api("status"),api("platform/bailian").catch(()=>null)]);
    catalog = cloud;
    if (!catalog?.configured) chosen = null;
    connectionReady = !!info.models.text?.available;
    root.querySelectorAll(".status-dot").forEach(dot=>dot.classList.toggle("online",connectionReady));
    chooseModel(chosen);
    if (show && !host.hidden) {
      const rows = [];
      for (const [key,label] of [["text","文本问答"],["vision","图片分析"],["speech","语音转写"],["tts","语音播报"]]) {
        const m = info.models[key];
        const p = element("p", label + " · " + (m?.available ? (m.resident ? "已加载" : "按需加载") : "未连接"));
        p.append(element("small", m?.id || "未提供模型标识"));
        rows.push(p);
      }
      modal("模型与连接", ...rows,
        element("p","工途使用私有 GPU。百炼仅接收逐次确认的内容，其他百炼模型只在云端参考中备用。","muted"),
        button("选择服务",()=>openModels()),button("刷新状态", () => models(true)));
    }
  } catch {
    catalog = null;
    connectionReady = false;
    chooseModel(null);
    if (show) notify("模型状态暂时不可用。");
  }
}
root.querySelectorAll(".models").forEach(b => b.onclick = () => openModels());

function confirmCloud(choice, existing = null, recordingFile = null) {
  if (request || recording) return;
  if (!account?.actor) {login();return;}
  const audio = choice.kind === "speech", vision = choice.kind === "vision";
  if (audio && !recordingFile) return notify("请选择上传语音或录音，使用百炼转写。");
  const images = existing ? existing.images : picks;
  if (!audio && (existing?.voice || (!existing && voice))) return notify("语音校对稿请使用项目模型。");
  if (!audio && images.length !== (vision ? 1 : 0)) return notify(vision ?
    "百炼图片分析每次需要一张图片。" : "请先移除图片。");
  const question = existing?.question || input.value.trim() || (vision ? "请描述图中可以确认的现象。" : "");
  if (!audio && !question) return;
  const preview = element("div",audio ? "本次录音 · " + (recordingFile.size/1024).toFixed(1) + " KB" : question,"cloud-preview");
  if (vision) {
    const img = element("img");
    img.src = images[0].url;
    img.alt = "本次发送的图片";
    preview.append(img);
  }
  const submit = button("确认发送至百炼", () => {
    $("panel").close();
    if (!existing) chooseModel(null);
    if (audio) transcribe(recordingFile,true);
    else askCloud(choice,question,existing);
  });
  submit.className = "cloud-submit";
  const what = audio ? "当前音频，转写后请先校对" : vision ? "下方问题和一张图片" : "下方问题";
  modal("发送至阿里云百炼？",element("strong",choice.name+" · "+cloudNames[choice.kind]),
    element("p","仅发送"+what+"。不附带历史对话、原回答或知识库。请确认内容可外发，调用可能计费。"),
    preview,submit,button("取消",()=>$("panel").close()));
  $("close").focus();
}
async function askCloud(choice,question,existing) {
  if (request || recording) return;
  const controller = request = new AbortController();
  refreshControls();
  try {
    if (!await authorize() || !account.actor || controller.signal.aborted || host.hidden) return;
    const turn = existing || {question,images:picks,results:[],cloudOnly:true};
    if (!existing) {
      if (!current) {current = {turns:[]};conversations.unshift(current);}
      current.turns.push(turn);
      picks = [];
      clearDraft();
    }
    (turn.cloudAttempts ||= []).push(choice.id);
    turn.pending = "正在等待百炼 · " + choice.name;
    turn.cloudError = "";
    render();
    const options = {method:"POST",signal:controller.signal};
    const vision = choice.kind === "vision";
    if (vision) {
      options.body = new FormData();
      options.body.append("image",turn.images[0].file);
      options.body.append("question",question);
      options.body.append("confirmed","true");
    } else {
      options.headers = {"Content-Type":"application/json"};
      options.body = JSON.stringify({question,model:choice.id,confirmed:true});
    }
    try {
      const result = await api(vision ? "assistant/reference-image" : "assistant/reference",options);
      if (!controller.signal.aborted) (turn.cloudReplies ||= []).push(result);
    } catch(e) {
      turn.cloudError = controller.signal.aborted ? "已停止等待云端答复。" : e.message;
    } finally {turn.pending = "";}
  } finally {
    request = null;
    render();
    if (!host.hidden) input.focus();
  }
}

function renderHistory() {
  const query = $("chat-filter").value.trim().toLowerCase();
  $("count").textContent = conversations.length || "";
  const items = conversations.filter(c => c.turns.some(t =>
    [t.question,...t.results.map(r=>r.answer),...(t.cloudReplies||[]).map(r=>r.answer)].some(s => s.toLowerCase().includes(query))));
  $("history").replaceChildren(...items.map(thread => {
    const item = button("", () => select(thread), "message");
    item.className = "history-item" + (thread === current ? " selected" : "");
    item.disabled = !!request || !!recording;
    item.append(element("span",thread.turns[0].question));
    return item;
  }));
  if (!items.length) $("history").append(element("div",query ? "没有匹配的对话" : "每一次探讨，都从这里开始。\n你的近期对话将保存在此处。","history-empty"));
}
$("search").onclick = () => {
  const filter = $("chat-filter");
  filter.hidden = !filter.hidden;
  filter.value = "";
  renderHistory();
  if (!filter.hidden) filter.focus();
};
$("chat-filter").oninput = renderHistory;
function select(thread) {
  stopAudio();
  chooseModel(null);
  clearDraft();
  current = thread;
  toggleSide(false);
  render();
  if (!host.hidden) input.focus({preventScroll:true});
}
$("new").onclick = () => select(null);
$("clear").onclick = () => {
  if (!current || !confirm("清空当前页面中的这段对话和图片？工作台留档将保留。")) return;
  dispose(current);
  conversations.splice(conversations.indexOf(current),1);
  select(null);
};
function thumbnail(file, i) {
  const img = element("img");
  img.src = file.url;
  img.alt = "图片 " + (i+1);
  const b = button("", () => modal(img.alt, img.cloneNode()), "");
  b.className = "attachment-preview";
  b.append(img);
  return b;
}
function renderPicks() {
  $("picks").hidden = !picks.length;
  $("picks").replaceChildren(...picks.map((p,i) => {
    const box = element("div",null,"attachment");
    const remove = button("",() => {release(picks.splice(i,1));renderPicks();},"close");
    remove.className = "remove-image";
    remove.setAttribute("aria-label","移除图片 " + (i+1));
    box.append(thumbnail(p,i),element("span","图片 " + (i+1)),remove);
    return box;
  }));
  if (picks.length === 2) {
    const label = element("label",null,"pair-reference");
    const paired = element("input");
    paired.type = "checkbox";
    paired.id = "pair-reference";
    label.append(paired,document.createTextNode("第 2 张为已核实的正常参照"));
    $("picks").append(label);
  }
  refreshControls();
}
function attach(files) {
  if (request || recording || !files.length) return;
  if (files.length + picks.length > 3) return notify("每次最多选择 3 张图片。");
  for (const f of files) {
    if (!["image/png","image/jpeg","image/webp"].includes(f.type) || f.size > 8*1024*1024)
      return notify("请选择 8 MB 以内的单帧 JPEG、PNG 或 WebP 图片。");
  }
  notify();
  for (const f of files) picks.push({file:f,url:URL.createObjectURL(f)});
  renderPicks();
}
$("picture").onclick = () => $("images").click();
$("images").onchange = e => {attach([...e.target.files]);e.target.value = "";};
input.onpaste = e => {
  if (e.clipboardData.files.length) { e.preventDefault(); attach([...e.clipboardData.files]); }
};
host.ondragover = e => { e.preventDefault(); if (e.dataTransfer.types.includes("Files")) $("drag").hidden = false; };
host.ondragleave = e => { if (!host.contains(e.relatedTarget)) $("drag").hidden = true; };
host.ondrop = e => { e.preventDefault(); $("drag").hidden = true; attach([...e.dataTransfer.files]); };
root.querySelectorAll(".example-card").forEach(b => b.onclick = () => {
  if (input.value && !confirm("使用示例替换当前输入？")) return;
  voice = null;
  speechStatus();
  input.value = examples[b.dataset.index][3];
  refreshControls();
  input.focus();
  if (b.dataset.index === "1") $("images").click();
});
input.oninput = () => {
  if (!input.value && voice) {voice = null; speechStatus();}
  refreshControls();
};
input.onkeydown = e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    if (!$("chat-send").disabled) $("chat-send").click();
  }
};

async function speak(text, box, b) {
  if (!account?.actor) {login();return;}
  b.disabled = true;
  const user = account.actor.username;
  try {
    const blob = await api("platform/tts", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({text})});
    if (!box.isConnected || host.hidden || account.actor?.username !== user) return;
    stopAudio();
    player = element("audio");
    player.controls = true;
    player.src = URL.createObjectURL(blob);
    box.append(player);
    await player.play().catch(()=>{});
  } catch (e) {notify(e.message);}
  finally {b.disabled = false;}
}
function answerView(result, label) {
  const el = element("div",null,"result");
  const source = result.answer_source === "calculation" ? "按项目公式计算" :
    result.model_stages?.map(stage=>stage.model).filter(Boolean).join(" → ") || result.model || "工艺助手";
  el.append(element("div",label + source,"answer-label"),
    element("div",result.answer,"markdown"));
  if (result.finish_reason === "length") el.append(element("p","已达到生成上限，回答可能不完整。","muted"));
  if (result.references?.length) {
    const refs = element("details",null,"muted");
    refs.append(element("summary","参考依据 · " + result.references.length));
    for (const r of result.references) {
      const line = element("p","[" + r.mark + "] " + r.title);
      if (r.url) {
        const url = URL.canParse(r.url, location.origin) && new URL(r.url, location.origin);
        if (url && ["http:","https:"].includes(url.protocol)) {
          const a = element("a"," 查看原文 ↗");
          a.href = url.href; a.target = "_blank"; a.rel = "noopener noreferrer";
          line.append(a);
        }
      }
      refs.append(line);
    }
    el.append(refs);
  }
  const actions = element("div",null,"answer-actions");
  const copy = button("复制",async () => {
    try {await navigator.clipboard.writeText(result.answer);copy.textContent = "已复制";}
    catch {notify("浏览器不允许复制，请手动选择回答。");}
  },"copy");
  actions.append(copy);
  if (result.answer.length <= 1600) {
    const play = button(account?.actor ? "语音播报" : "登录后播报",() => speak(result.answer,el,play),"sound");
    actions.append(play);
  }
  el.append(actions);
  return el;
}
function render() {
  renderHistory();
  const turns = current?.turns || [];
  $("welcome").hidden = !!turns.length;
  $("messages").hidden = !turns.length;
  $("scroll").classList.toggle("empty-scroll",!turns.length);
  $("turns").replaceChildren(...turns.map(t => {
    const article = element("article",null,"turn");
    const user = element("div",null,"user-message");
    const gallery = element("div",null,"message-images");
    t.images.forEach((f,i) => gallery.append(thumbnail(f,i)));
    user.append(gallery, element("p",t.question));
    const reply = element("div",null,"assistant-message");
    const logo = element("span",null,"assistant-avatar");
    logo.innerHTML = icon("grid");
    const body = element("div",null,"answer-body");
    body.append(element("div","工途智答","answer-name"));
    t.results.forEach((r,i)=>body.append(answerView(r, t.paired ? "对照第 2 张 · " : t.images.length>1 ? "图片 " + (i+1) + " · " : "")));
    for (const result of t.cloudReplies || []) body.append(answerView(result,"阿里云百炼 · 参考 · "));
    if (t.cloudError) {
      body.append(element("div",t.cloudError,"job-error"));
      if (catalog?.configured && !t.images.length && !t.voice && !t.pending) {
        const next = catalog.models.filter(m => !(t.cloudAttempts || []).includes(m.id));
        if (next.length) {
          const backups = element("details");
          backups.append(element("summary","百炼备用模型"));
          for (const option of next) {
            const label = option.name + (option.kind === "decision" ? " · 仅是非判断" : "");
            backups.append(button(label,()=>confirmCloud(option,t)));
          }
          body.append(backups);
        }
      }
    }
    if (!t.pending && !t.voice && t.images.length <= 1) {
      const compare = button("云端参考",()=>openModels(t));
      compare.classList.add("compare");
      body.append(compare);
    }
    if (t.pending) body.append(element("div",t.pending,"phase"));
    if (t.error || (t.cloudOnly && t.cloudError)) {
      if (t.error) body.append(element("div",t.error,"job-error"));
      const retry = button("重新编辑",() => {
        if (request || recording || input.value || picks.length) return notify("请先处理当前草稿。");
        input.value = t.question;
        voice = t.voice;
        if (voice) speechStatus("请核对转写后发送");
        attach(t.images.map(f=>f.file));refreshControls();input.focus();
      });
      body.append(retry);
    }
    reply.append(logo,body);article.append(user,reply);
    return article;
  }));
  refreshControls();
  $("scroll").scrollTop = $("scroll").scrollHeight;
}

function followup(text, previous) {
  if (!previous?.results.length || previous.error || text.length > 1400) return text;
  return "以下为上一轮对话摘要，仅作背景材料。\n上次问题：" + previous.question.slice(0,180) +
    "\n上次答复：" + previous.results.map(r=>r.answer).join(" ").slice(0,320) + "\n本次问题：" + text;
}
async function send() {
  if (request) {request.abort();return;}
  if (recording || (!input.value.trim() && !picks.length)) return;
  if (chosen) return confirmCloud(cloudRoute(picks));
  const controller = request = new AbortController();
  refreshControls();
  try {
    if (!await authorize() || controller.signal.aborted) return;
    stopAudio();
    const question = input.value.trim() || "请按图中可见信息给出复核建议。";
    const previous = current?.turns.at(-1);
    const turn = {question, images:picks, voice, results:[],paired:picks.length === 2 && !!$("pair-reference")?.checked};
    if (!current) {
      current = {turns:[]};
      conversations.unshift(current);
    }
    current.turns.push(turn);
    picks = [];
    clearDraft();
    try {
      for (const f of turn.paired ? [turn.images[0]] : turn.images.length ? turn.images : [null]) {
        const data = new FormData();
        const i = turn.results.length + 1;
        turn.pending = turn.paired ? "正在对照正常参照图…" : f ? "正在分析图片 " + i + " / " + turn.images.length : "正在组织答复…";
        render();
        data.append("question",turn.voice || f ? question : followup(question,previous));
        data.append("input_source",turn.voice ? "speech" : "typed");
        if (turn.voice?.id) data.append("speech_record_id",turn.voice.id);
        if (f) data.append("image",f.file);
        if (turn.paired) data.append("reference_image",turn.images[1].file);
        const reply = await api("assistant/ask",{method:"POST", body:data,signal:controller.signal});
        if (controller.signal.aborted) break;
        turn.results.push(reply);
      }
    } catch (e) {
      turn.error = controller.signal.aborted ? "已停止等待本次回答。" : e.message;
    } finally {turn.pending = "";render();}
  } finally {request = null;refreshControls();if (!host.hidden) input.focus();}
}
$("chat-send").onclick = send;


// Only the explicitly confirmed clip is converted and sent. Never send the source container.
async function pcmClip(file) {
  const context = new AudioContext({sampleRate:16000});
  try {
    const buffer = await context.decodeAudioData(await file.arrayBuffer());
    if (buffer.duration > 60 || buffer.length === 0) throw new Error("百炼录音须在 60 秒以内。");
    const samples = new Float32Array(buffer.length);
    for (let i=0;i<buffer.numberOfChannels;i++) {
      const channel = buffer.getChannelData(i);
      for (let j=0;j<channel.length;j++) samples[j] += channel[j]/buffer.numberOfChannels;
    }
    const data = new DataView(new ArrayBuffer(samples.length * 2));
    samples.forEach((sample,i)=>data.setInt16(i*2,Math.round(Math.max(-1,Math.min(1,sample))*32767),true));
    return new Blob([data.buffer],{type:"audio/pcm"});
  } finally {await context.close();}
}
async function transcribe(file, cloud = false) {
  if (!file || recording || request) return;
  if (file.size > 12*1024*1024) return notify("音频不能超过 12 MB。");

  if (!cloud && input.value && !confirm("转写成功后替换当前文字？")) return;
  if (!cloud && chosen) return confirmCloud(cloudRoute([],true),null,file);
  const controller = request = new AbortController();
  refreshControls();
  try {
    if (!await authorize() || controller.signal.aborted) return;
    notify();
    speechStatus("正在转写语音…");
    const body = new FormData();
    if (cloud) {
      body.append("audio",await pcmClip(file),"recording.pcm");
      body.append("confirmed","true");
    } else body.append("audio",file);
    const data = await api(cloud ? "assistant/reference-audio" : "assistant/transcribe",{method:"POST",body,signal:controller.signal});
    if (controller.signal.aborted) return;
    if (!data.transcript?.trim()) throw new Error("没有识别出有效语音，请重试。");
    if (data.transcript.length > input.maxLength) throw new Error("转写超过输入上限，请分段录制。");
    input.value = data.transcript;
    voice = {id:data.speech_record_id};
    const checks = [...(data.term_corrections || []).map(x=>x.source+" → "+x.replacement),
      ...(data.identifier_suggestions || []).map(x=>x.source+"（可能为"+x.candidate+"）")];
    if (data.auxiliary_error) checks.push("辅助识别不可用，请回听核对位号");
    if (data.retry_error) checks.push("重识别未完成，请核对原音");
    speechStatus([cloud ? "百炼 Paraformer · 请核对后发送给项目模型" : "请核对转写后再发送", ...checks].join(" · "));
  } catch (e) {
    speechStatus(voice ? "请核对转写后再发送" : "");
    if (!controller.signal.aborted) notify(e.message);
  } finally {
    request = null;
    refreshControls();
    if (!host.hidden) input.focus();
  }
}
$("audio").onclick = () => $("sound").click();
$("sound").onchange = e => {transcribe(e.target.files[0]);e.target.value = "";};
function stopRecording(discard = false) {
  if (!recording) return;
  recording.discard ||= discard;
  if (recording.stopping) return;
  recording.stopping = true;
  clearTimeout(recording.timer);
  if (recording.rec?.state === "recording") recording.rec.stop();
  recording.stream?.getTracks().forEach(t=>t.stop());
  refreshControls();
}
$("mic").onclick = async () => {
  if (recording) {stopRecording();return;}

  if (request) return;
  const job = recording = {};
  refreshControls();
  let output;
  try {
    if (!await authorize() || job.stopping) return;
    const types = ["audio/webm;codecs=opus","audio/mp4","audio/ogg;codecs=opus"];
    const mimeType = types.find(t=>window.MediaRecorder?.isTypeSupported(t));
    if (!mimeType || !navigator.mediaDevices) throw new Error("当前浏览器无法录音，请上传语音。");
    job.stream = await navigator.mediaDevices.getUserMedia({audio:true});
    if (job.stopping || host.hidden) return;
    const rec = job.rec = new MediaRecorder(job.stream,{mimeType});
    const chunks = [];
    rec.ondataavailable = e => {if (e.data.size) chunks.push(e.data);};
    const stopped = new Promise((resolve,reject)=>{
      rec.onstop = resolve;
      rec.onerror = () => reject(new Error("录音中断，请重试。"));
    });
    rec.start();
    $("mic").textContent = "停止录音";
    speechStatus("正在录音，最长 60 秒");
    job.timer = setTimeout(()=>stopRecording(),59000);
    await stopped;
    if (!job.discard && chunks.length) {
      const ext = mimeType.includes("mp4") ? "m4a" : mimeType.includes("ogg") ? "ogg" : "webm";
      output = new File(chunks,"recording."+ext,{type:mimeType});
    }
  } catch (e) {
    notify(e.name === "NotAllowedError" ? "麦克风未获授权，请上传语音。" : e.message);
  } finally {
    clearTimeout(job.timer);
    job.stream?.getTracks().forEach(t=>t.stop());
    recording = null;
    $("mic").innerHTML = icon("mic") + "录音";
    speechStatus(voice ? "请核对转写后再发送" : "");
    refreshControls();
  }
  if (output) await transcribe(output);
};

// Existing hashes, including deep links into cases, are owned by the business router.
async function route(event) {
  const showChat = !location.hash || location.hash === "#chat";
  workbench.hidden = showChat;
  host.hidden = true;
  document.title = showChat ? "工途智答 · 多模态工艺助手" : "工途智答 · 电子制造工作台";
  if (!showChat) {
    ++sessionCheck;
    chooseModel(null);
    stopRecording(true);
    stopAudio();
    $("panel").close();
    toggleSide(false);
    return;
  }
  if (event?.oldURL) {
    const last = new URL(event.oldURL).hash;
    if (last && last !== "#chat") lastWorkspace = last;
  }
  $("switch").setAttribute("href",lastWorkspace);
  document.getElementById("answer-audio").pause();
  serviceCheck = models();
  await checkSession();
  if (!location.hash || location.hash === "#chat") host.hidden = false;
}
window.addEventListener("hashchange",route);
window.addEventListener("gongtu-auth-change",()=>{
  if (account && host.hidden) {
    resetAccount();
    account = null;
    lastWorkspace = "#dashboard";
  }
});
window.addEventListener("pagehide",()=>{stopAudio();stopRecording(true);});
window.addEventListener("focus",()=>{if (!host.hidden && !request && !recording) checkSession();});
root.addEventListener("keydown",e=>{if (e.key==="Escape") toggleSide(false);});
render();
route();
