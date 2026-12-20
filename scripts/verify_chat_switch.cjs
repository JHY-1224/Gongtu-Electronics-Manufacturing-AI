// Run with Node + Playwright and an installed Chrome. Uses only a temporary workspace.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { randomUUID } = require('node:crypto');
const { once } = require('node:events');
const { createInterface } = require('node:readline');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const key = randomUUID();
const fixture = String.raw`
import io, os, socket, sys, tempfile, wave
from pathlib import Path
from unittest.mock import patch
from contextlib import closing, nullcontext
import uvicorn
with tempfile.TemporaryDirectory(prefix="gongtu-chat-") as d, closing(socket.socket()) as sock:
    os.environ.update(GONGTU_RUNTIME_DIR=d,GONGTU_REQUIRE_LOGIN="1",GONGTU_WORKER="0",
                      GONGTU_BAILIAN_WORKSPACE="llm-fixture", GONGTU_BAILIAN_ENV_FILE="",DASHSCOPE_API_KEY="mock")
    from gongtu.app import create_app
    from gongtu.bailian import Bailian
    from gongtu.enterprise.security import Access
    from gongtu.enterprise.sources import Sources
    from gongtu.store import Store
    class Preview:
        def status(self):
            return dict(models={},busy=False,adapter=None,execution="test")
        def ask(self,system,prompt,frame):
            answer = "图像观察" if frame else "演练答复"
            if "上一轮对话摘要" in prompt and "焊盘" in prompt:
                answer = "已收到上一轮问题"
            return dict(answer=answer+' <b>原样显示</b>', mode="text",model="fixture",elapsed_ms=1,finish_reason="stop")
        def transcribe(self,content,suffix):
            return dict(transcript="测试转写",model="fixture")
    store=Store(Path(d)/"temporary.sqlite3")
    app=create_app(Preview(),store,sources=Sources(store,{}))
    Access(store).create_user("ui-check","演练账号","operator",sys.stdin.readline().strip())
    sock.bind(("127.0.0.1",0))
    print(sock.getsockname()[1],flush=True)
    wav = io.BytesIO()
    with wave.open(wav, "wb") as audio:
        audio.setparams((1,2,16000,0,"NONE","NONE"))
        audio.writeframes(bytes(1600))
    use_system_voice = os.environ.get("GONGTU_TEST_MAC_TTS") == "1"
    def reference(self,body,image=None):
        return dict(answer="图片参考" if image else "仅供对照",model=body.model,finish_reason="stop",answer_source="bailian")
    with (nullcontext() if use_system_voice else patch("gongtu.enterprise.speech.speak",return_value=wav.getvalue()),
          patch.object(Bailian,"reference",reference),
          patch.object(Bailian,"transcribe",return_value=dict(transcript="云端模拟转写",model="paraformer-realtime-v2"))):
        uvicorn.Server(uvicorn.Config(app,log_level="warning")).run(sockets=[sock])
`;

async function test() {
  const child = spawn(process.env.PYTHON || 'python3', ['-B','-c',fixture],
    {cwd:root, stdio:['pipe','pipe','inherit']});
  child.stdin.end(key+'\n');
  let browser;
  try {
    const lines = createInterface({input:child.stdout});
    const { value } = await lines[Symbol.asyncIterator]().next();
    assert.match(value || '',/^\d+$/);
    const base = 'http://127.0.0.1:'+value;
    browser = await chromium.launch({channel:'chrome',headless:true,args:['--use-fake-device-for-media-stream']});
    const p = await browser.newPage({viewport:{width:1360,height:855}});
    await p.context().grantPermissions(['microphone'], {origin:base});
    p.setDefaultTimeout(8000);
    const errors = [];
    p.on('pageerror',e=>errors.push(e.message));
    const $ = s=>p.locator(s);
    await p.goto(base);
    await $('#switch').waitFor();
    assert.equal(await $('.example-card').count(),3);
    await $('#user').click();
    await $('#enterprise-form [name=username]').fill('ui-check');
    await $('#enterprise-form [name=password]').fill(key);
    await $('#enterprise-submit').click();
    await $('#staff-session').getByText('演练账号').waitFor();
    await $('#return-chat').click();
    await $('#account').getByText('演练账号').waitFor();
    await $('#model-picker').click();
    await $('[data-provider=project]').waitFor();
    assert.equal(await $('.model-option').count(),2);
    assert.equal(await $('[data-provider=project]').getAttribute('aria-pressed'),'true');
    assert.equal(await $('[data-provider=bailian]').getAttribute('aria-pressed'),'false');
    await $('[data-provider=project]').click();
    let uploads = 0;
    p.on('request', r=>{ if (r.url().endsWith('/api/assistant/transcribe')) uploads++; });
    await $('#mic').click();
    await $('#mic').getByText('停止录音').waitFor();
    await $('#switch').click();
    await $('[data-page=assistant]').click();
    await $('[data-mode=speech]').click();
    await $('#record').click();
    await $('#voice-status').getByText('正在录音').waitFor();
    await $('#return-chat').click();
    await p.waitForFunction(()=>document.getElementById('voice-status').textContent.includes('录音已关闭'));
    assert.equal(await $('#mic').textContent(),'录音');
    assert.equal(uploads,0);
    await $('.workspace-link').click();
    await $('[data-page=dashboard]').click();
    await $('#return-chat').click();
    await $('#text').fill('焊盘有划痕怎么办？');
    await $('#text').press('Enter');
    await $('.markdown').waitFor();
    assert.ok((await $('.markdown').textContent()).includes('<b>'));
    assert.equal(await $('.markdown b').count(),0);
    const outgoing = [];
    p.on('request',r=>{if (r.url().includes('/api/assistant/reference')) outgoing.push(r);});
    await $('.compare').click();
    await $('#panel').getByText('千问 4 35B A3B · 文字问答').waitFor();
    await $('#panel').getByText('取消').click();
    assert.equal(outgoing.length,0);
    await $('.compare').click();
    await $('#panel').getByText('千问 4 35B A3B · 文字问答').waitFor();
    await $('.cloud-submit').click();
    await $('.markdown').getByText('仅供对照').waitFor();
    assert.deepEqual(outgoing[0].postDataJSON(),{model:'qwen4-35b-a3b',question:'焊盘有划痕怎么办？',confirmed:true});
    assert.equal(await $('#model').textContent(),'工途微调服务');
    await $('#text').fill('下一步呢？');
    const local = p.waitForRequest(r=>r.url().endsWith('/api/assistant/ask'));
    await $('#chat-send').click();
    assert.ok(!(await local).postDataBuffer().toString().includes('仅供对照'));
    await $('.markdown').getByText('已收到上一轮问题').waitFor();
    await $('#new').click();
    await $('#search').click();
    await $('#chat-filter').fill('焊盘');
    await $('.history-item').click();
    assert.equal(await $('.turn').count(),2);
    await $('#text').fill('待补的文字');
    const img = await (await p.request.get(base+'/api/examples/board')).body();
    const file = { name:'board.png',mimeType:'image/png',buffer:img };
    await $('#images').setInputFiles([file,file,file,file]);
    await $('#error').waitFor();
    await $('#images').setInputFiles([file,file,file]);
    await $('#switch').click();
    await $('#platform-title').getByText('制造运营驾驶舱').waitFor();
    await $('[data-page=tasks]').click();
    await $('#platform-title').getByText('Agent 任务中心').waitFor();
    await $('.task-empty img').waitFor();
    await $('#toggle-nav').click();
    assert.equal(await $('#toggle-nav').getAttribute('aria-expanded'),'false');
    await $('#toggle-nav').click();
    await $('.task-filters select').first().selectOption('diagnostic');
    await $('.task-empty').getByRole('button',{name:'清除筛选条件'}).click();
    await $('.task-empty').getByRole('button',{name:'新建诊断'}).click();
    await $('#enterprise-dialog-title').getByText('新建证据诊断').waitFor();
    await $('#enterprise-dialog .close-dialog').click();
    if (process.env.SCREENSHOTS) await p.screenshot({path:path.join(process.env.SCREENSHOTS,'tasks.png')});
    await $('#return-chat').click();
    await $('#switch').waitFor();
    assert.equal(await $('#text').inputValue(),'待补的文字');
    assert.equal(await $('#picks .attachment').count(),3);
    assert.equal(await $('#switch').getAttribute('href'),'#tasks');
    await $('#chat-send').click();
    await $('.turn').last().locator('.result').nth(2).waitFor();
    await $('#new').click();
    await $('#sound').setInputFiles({name:'demo.wav',mimeType:'audio/wav',buffer:Buffer.from('fixture')});
    await p.waitForFunction(()=>document.getElementById('chat-home').shadowRoot.getElementById('text').value==='测试转写');
    await $('#text').fill('核准后的提问');
    const receipt = p.waitForResponse(r=>r.url().endsWith('/api/assistant/ask'));
    await $('#chat-send').click();
    const sent = (await receipt).request().postDataBuffer().toString();
    assert.ok(sent.includes('核准后的提问') && sent.includes('speech_record_id') && !sent.includes('上一轮对话摘要'));
    await $('.markdown').waitFor();
    const play = p.waitForResponse(r=>r.url().endsWith('/api/platform/tts'),{timeout:50000});
    await p.getByRole('button',{name:'语音播报'}).click();
    assert.equal((await play).status(),200);
    await p.waitForFunction(()=>document.querySelector('#chat-home').shadowRoot.querySelector('audio')?.duration>0);
    if (process.env.GONGTU_TEST_MAC_TTS === '1') {
      const duration = await $('#chat-home').locator('audio').evaluate(el=>el.duration);
      assert.ok(duration>0.1);
      console.log('System TTS decoded in Chrome (s)',duration);
    }
    const wav = await (await play).body();
    await $('#new').click();
    await $('#model-picker').click();
    await $('[data-provider=bailian]').click();
    await $('#images').setInputFiles(file);
    await $('#text').fill('演练图片');
    await $('#chat-send').click();
    await $('.cloud-submit').click();
    await $('.markdown').getByText('图片参考').waitFor();
    assert.equal(await $('#cloud-hint').isVisible(),false);
    assert.equal(await $('#model').textContent(),'工途微调服务');
    await $('#new').click();
    await $('#model-picker').click();
    await $('[data-provider=bailian]').click();
    await $('#sound').setInputFiles({name:'speech.wav',mimeType:'audio/wav',buffer:wav});
    await $('.cloud-submit').click();
    await p.waitForFunction(()=>document.querySelector('#chat-home').shadowRoot.getElementById('text').value==='云端模拟转写');
    assert.equal(await $('#model').textContent(),'工途微调服务');
    assert.equal(outgoing.length,3);
    assert.ok(outgoing[1].url().endsWith('reference-image') && outgoing[2].url().endsWith('reference-audio'));
    assert.equal(await $('.turn').count(),0);
    await $('#switch').click();
    await $('#platform-title').getByText('Agent 任务中心').waitFor();
    await $('#staff-session').click();
    await $('#enterprise-submit').click();
    await $('#staff-session').getByText('登录').waitFor();
    await $('#return-chat').click();
    await $('#welcome').waitFor();
    assert.equal(await $('.turn').count(),0);
    assert.equal(await $('.history-item').count(),0);
    for (const width of [320,390,768,1280]) {
      await p.setViewportSize({width,height:810});
      assert.ok(await p.evaluate(()=>{
        const dom = document.getElementById('chat-home').shadowRoot;
        return ['.composer-tools','.topbar','.welcome'].every(s=>{
          const el=dom.querySelector(s);
          return el.scrollWidth<=el.clientWidth+1;
        });
      }), 'overflow at '+width);
    }
    await p.setViewportSize({width:390,height:844});
    await $('#menu').click();
    await $('.nav-item[href="#knowledge"]').click();
    await $('#platform-title').getByText('企业知识中心').waitFor();
    await p.goBack();
    await $('#switch').waitFor();
    await p.goto(base+'/#inspection');
    await $('#inspection-page').waitFor();
    await $('#return-chat').click();
    await $('#welcome').waitFor();
    assert.deepEqual(errors,[]);
    console.log('PASS: home, auth, history, follow-up, escaped text, images, drafts, recording cancellation in both views, voice confirmation, TTS playback, cloud confirmation, comparison, image, audio, task filters, workspace routes, sign-out, 4 widths');
  } finally {
    if (browser) await browser.close();
    if (child.exitCode === null) {const done=once(child,'exit');child.kill('SIGTERM');await done;}
  }
}
test().catch(e=>{console.error(e);process.exitCode=1;});
