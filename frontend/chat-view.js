// The template contains only fixed UI copy. All user, API and model data uses textContent.
const paths = {
  grid: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  add: 'M12 4v16M4 12h16',
  search: 'M20 20l-5-5M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0',
  book: 'M12 6C9 4 5 4 2 5v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-3-1-7-1-10 1v14',
  shield: 'M12 2l8 3v6c0 5-4 9-8 11-4-2-8-6-8-11V5zM8.5 11l2.5 2.5 5-5',
  settings: 'M12 3l3 2 4 .5.5 4 2 2.5-2 3-.5 3.5-4 .5-3 2-3-2-4-.5-.5-3.5-2-3 2-2.5.5-4L9 5zM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0',
  help: 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M9 9a3 3 0 1 1 5 2l-2 2v1M12 17v.1',
  flask: 'M9 3h6m-5 0v7L4 19q-1 2 2 2h12q3 0 2-2l-6-9V3M8 14h8',
  tool: 'M14 4a6 6 0 0 0-4 8l-7 7 2 2 7-7a6 6 0 0 0 8-7l-4 4-3-3 4-4z',
  picture: 'M3 4h18v16H3zM3 17l5-5 4 4 4-5 5 6M10 9a1.5 1.5 0 1 1-3 0 1.5 1.5 0 1 1 3 0',
  eye: 'M2 12q10-15 20 0-10 15-20 0M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0',
  message: 'M21 11a9 8 0 0 1-12 8l-6 2 1-6a9 8 0 1 1 17-4z',
  arrow: 'M12 20V4M5 11l7-7 7 7', menu: 'M3 5h18M3 12h18M3 19h18',
  mic: 'M9 6a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v4',
  sound: 'M3 9h4l5-4v14l-5-4H3zM16 8q4 4 0 8M19 5q7 7 0 14',
  copy: 'M8 8h12v13H8zM4 16V3h12', close: 'M5 5l14 14M5 19 19 5',
  work: 'M3 4h18v16H3zM3 10h18M10 10v10'
};

export function icon(name) {
  return '<span class="anticon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"><path d="' + paths[name] + '"/></svg></span>';
}

export const examples = [
  ['blue','tool','锡膏印刷','锡膏偏少，先查什么？','SPI 提示锡膏体积偏低，先核对哪些印刷参数和同板检测记录？'],
  ['purple','picture','图片识读','拍张照片，一起看细节','请看图中能确认的现象，说明哪些细节还需要人工复核。'],
  ['amber','flask','焊接与质量','如何复核异常焊点？','回流焊后 AOI 报警疑似桥连，如何复核焊点并区分误报？']
];

export const shell = `
<link rel="stylesheet" href="/assets/chat.css?v=2">
<div class="app-shell">
  <button id="scrim" aria-label="收起侧栏" class="sidebar-scrim"></button>
  <aside class="sidebar" id="side">
    <a class="brand" href="#chat" aria-label="工途智答首页"><span class="brand-mark">${icon('grid')}</span><span>工途智答<small>PROCESS INTELLIGENCE</small></span></a>
    <button class="new-chat" id="new">${icon('add')}开启新对话<kbd>＋</kbd></button>
    <button class="nav-item" id="search">${icon('search')}搜索对话</button>
    <input id="chat-filter" class="history-search" type="search" placeholder="搜索当前对话记录" aria-label="搜索历史对话" hidden>
    <a class="nav-item" href="#knowledge">${icon('book')}知识库管理</a>
    <div class="history-label">近期对话 <span id="count"></span></div>
    <nav class="history" id="history" aria-label="近期对话"></nav>
    <div class="sidebar-bottom">
      <div class="scope-note">${icon('shield')}<div>专注工艺，审慎判断<small>建议需结合现场证据与人工核验</small></div></div>
      <button class="nav-item models">${icon('settings')}模型与连接<span class="status-dot"></span></button>
      <button class="nav-item" id="guide">${icon('help')}使用指南</button>
      <button class="visitor" id="user"><span class="visitor-avatar">${icon('flask')}</span><span id="account">工作空间</span><span class="visitor-badge" id="account-action">登录</span></button>
    </div>
  </aside>
  <main class="main">
    <header class="topbar">
      <div class="topbar-start">
        <button class="mobile-toggle" id="menu" aria-label="打开侧栏" aria-controls="side" aria-expanded="false">${icon('menu')}</button>
        <span class="product-title">多模态工艺助手</span><span class="version">PCBA</span>
      </div>
      <a href="#dashboard" id="switch" class="workspace-link">${icon('work')}电子制造工作台 <span aria-hidden="true">→</span></a>
    </header>
    <div class="chat-scroll empty-scroll" id="scroll">
      <section class="welcome" id="welcome">
        <span class="welcome-symbol">${icon('grid')}</span>
        <div class="eyebrow">为每一道工艺，多想一步</div>
        <h1>让工艺问题，更有<span>解。</span></h1>
        <p class="welcome-description">从锡膏印刷、贴片、回流焊到成品检测，与你一起核对工艺和质量。</p>
        <div class="example-grid">${examples.map(([color,glyph,label,title],i)=>`
          <button class="example-card" data-index="${i}"><span class="example-icon ${color}">${icon(glyph)}</span><span class="example-label">${label}</span><strong>${title}</strong><span class="example-arrow">↗</span></button>`).join('')}
        </div>
        <div class="capability-line">${icon('eye')}读懂图片<span></span>${icon('message')}连续追问<span></span>${icon('tool')}辅助核查</div>
      </section>
      <section class="messages" id="messages" hidden>
        <div class="conversation-heading"><span>工艺探讨</span><button id="clear" class="text-button">清空当前对话</button></div>
        <div id="turns" aria-live="polite"></div>
      </section>
    </div>
    <div class="composer-area">
      <div id="error" class="error-banner" role="alert" hidden><span></span><button id="dismiss" aria-label="关闭提示">${icon('close')}</button></div>
      <div class="composer">
        <div id="picks" class="attachments" hidden></div>
        <div id="cloud-hint" hidden><span id="cloud-label"></span><button id="use-project" type="button" class="text-button">切回项目模型</button></div>
        <div id="speech" role="status" hidden></div>
        <textarea id="text" aria-label="输入工艺问题" placeholder="描述你的工艺问题，或上传图片一起分析…" maxlength="2000"></textarea>
        <div class="composer-tools">
          <div>
            <button class="image-button" id="picture" aria-label="上传图片">${icon('add')}添加图片</button>
            <button class="image-button" id="mic">${icon('mic')}录音</button>
            <button class="image-button" id="audio">上传语音</button>
            <span class="upload-hint">最多 3 张图 · 语音 60 秒</span>
          </div>
          <div class="send-group">
            <button class="model-pill models" id="model-picker" aria-haspopup="dialog"><span class="status-dot"></span><span id="model">检查连接</span>⌃</button>
            <span class="enter-hint">Enter 发送</span>
            <button id="chat-send" class="send-button" disabled aria-label="发送消息">${icon('arrow')}</button>
          </div>
        </div>
        <input type="file" id="images" accept="image/jpeg,image/png,image/webp" multiple hidden>
        <input type="file" id="sound" accept=".wav,.m4a,.mp3,.webm,.ogg,.opus,.flac" hidden>
      </div>
      <div class="composer-footer">${icon('shield')}<span id="hint">请勿上传未经授权的现场资料</span><span>AI 可能出错，关键结论请人工核验。</span></div>
    </div>
    <footer class="page-footer"><span>工途智答 <b>·</b> 从细节，走向可靠</span><span>电子制造 / 工艺问答 / 质量核查</span></footer>
  </main>
  <div id="drag" class="drop-overlay" hidden>${icon('picture')}<h2>松开图片，开始一起分析</h2><p>每条消息最多 3 张静态图片</p></div>
  <dialog id="panel" class="modal"><button id="close" class="modal-close icon-button" aria-label="关闭窗口">${icon('close')}</button><h2 id="title"></h2><div id="content"></div></dialog>
</div>`;
