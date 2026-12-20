import {examples, icon, shell} from "./chat-view.js?v=1";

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
      "上传或录制语音后先核对文字，再发送。登录后原音和确认稿按工作台规则留档，并可播报回答。",
      "本页的对话和附件仅保存在当前页面，刷新、关闭或切换账号后清除。工作台中的业务记录另行保留。",
      "停止等待不会中断已在服务端运行的推理。配方变更和质量放行仍需现场授权。"].map(s=>element("p",s)));

function refreshControls() {
  const busy = !!request || !!recording;
  input.disabled = busy;
  for (const id of ["new","clear","picture","audio","images","sound"]) $(id).disabled = busy;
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
async function models(show = false) {
  try {
    const info = await api("status");
    const rows = [];
    for (const [key,label] of [["text","文本问答"],["vision","图片分析"],["speech","语音转写"]]) {
      const m = info.models[key];
      const p = element("p", label + " · " + (m?.available ? "文件已就绪" : "待配置"));
      p.append(element("small", m?.id || "未提供模型标识"));
      rows.push(p);
    }
    const local = info.execution === "local" && !info.adapter;
    $("model").textContent = local ? "本机基座" : (info.adapter || "模型状态");
    root.querySelectorAll(".status-dot").forEach(dot => dot.classList.toggle("online", !!info.models.text?.available));
    if (show) modal("模型与连接", ...rows,
      element("p",local ? "本机使用基座模型，未加载封板 LoRA。语音播报使用工作台配置的系统语音。" : "请以实际服务返回的模型信息为准。","muted"),
      button("刷新状态", () => models(true)));
  } catch {
    $("model").textContent = "连接失败";
    if (show) notify("模型状态暂时不可用。");
  }
}
root.querySelectorAll(".models").forEach(b => b.onclick = () => models(true));

function renderHistory() {
  const query = $("chat-filter").value.trim().toLowerCase();
  $("count").textContent = conversations.length || "";
  const items = conversations.filter(c => c.turns.some(t =>
    [t.question,...t.results.map(r=>r.answer)].some(s => s.toLowerCase().includes(query))));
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
    t.results.forEach((r,i)=>body.append(answerView(r, t.images.length>1 ? "图片 " + (i+1) + " · " : "")));
    if (t.pending) body.append(element("div",t.pending,"phase"));
    if (t.error) {
      body.append(element("div",t.error,"job-error"));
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
  const controller = request = new AbortController();
  refreshControls();
  try {
    if (!await authorize() || controller.signal.aborted) return;
    stopAudio();
    const question = input.value.trim() || "请按图中可见信息给出复核建议。";
    const previous = current?.turns.at(-1);
    const turn = {question, images:picks, voice, results:[]};
    if (!current) {
      current = {turns:[]};
      conversations.unshift(current);
    }
    current.turns.push(turn);
    picks = [];
    clearDraft();
    try {
      for (const f of turn.images.length ? turn.images : [null]) {
        const data = new FormData();
        const i = turn.results.length + 1;
        turn.pending = f ? "正在分析图片 " + i + " / " + turn.images.length : "正在组织答复…";
        render();
        data.append("question",turn.voice || f ? question : followup(question,previous));
        data.append("input_source",turn.voice ? "speech" : "typed");
        if (turn.voice?.id) data.append("speech_record_id",turn.voice.id);
        if (f) data.append("image",f.file);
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


async function transcribe(file) {
  if (!file || recording || request) return;
  if (file.size > 12*1024*1024) return notify("音频不能超过 12 MB。");
  if (input.value && !confirm("转写成功后替换当前文字？")) return;
  const controller = request = new AbortController();
  refreshControls();
  try {
    if (!await authorize() || controller.signal.aborted) return;
    notify();
    speechStatus("正在转写语音…");
    const body = new FormData();
    body.append("audio",file);
    const data = await api("assistant/transcribe",{method:"POST",body,signal:controller.signal});
    if (!data.transcript?.trim()) throw new Error("没有识别出有效语音，请重试。");
    if (data.transcript.length > input.maxLength) throw new Error("转写超过输入上限，请分段录制。");
    input.value = data.transcript;
    voice = {id:data.speech_record_id};
    const checks = [...(data.term_corrections || []).map(x=>x.source+" → "+x.replacement),
      ...(data.identifier_suggestions || []).map(x=>x.source+"（可能为"+x.candidate+"）")];
    speechStatus(["请核对转写后再发送", ...checks].join(" · "));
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
  models();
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
