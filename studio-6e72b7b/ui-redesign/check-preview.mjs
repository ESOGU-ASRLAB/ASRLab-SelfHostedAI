import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawn } from 'node:child_process';
import { setTimeout as wait } from 'node:timers/promises';

const origin = 'http://127.0.0.1:19002';
const profile = await mkdtemp(join(tmpdir(),'asrlab-studio-chrome-'));
const screens = ['overview','projects','office','agents','queue','workflow','artifacts','quality','logs','monitor','settings'];
const chrome = spawn('/usr/bin/google-chrome', [
  '--headless','--disable-background-networking','--disable-component-update','--disable-sync',
  '--disable-gpu','--no-first-run','--no-default-browser-check','--no-proxy-server','--remote-debugging-port=0',
  '--user-data-dir='+profile,'about:blank'
], {stdio:'ignore'});
let socket;
try {
  const ready = async check => {
    for (let i=0;i<90;i++) {
      try { if (await check()) return; } catch {}
      await wait(70);
    }
    throw Error('Browser condition did not become ready');
  };
  let port;
  await ready(async()=>{
    port = (await readFile(join(profile,'DevToolsActivePort'),'utf8')).split('\n')[0];
    return port;
  });
  const targets = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
  socket = new WebSocket(targets.find(item=>item.type==='page').webSocketDebuggerUrl);
  await new Promise((resolve,reject)=>{
    socket.addEventListener('open',resolve,{once:true});
    socket.addEventListener('error',reject,{once:true});
  });
  let sequence=0;
  const pending=new Map(), errors=[], requests=[];
  socket.addEventListener('message',event=>{
    const message=JSON.parse(event.data);
    if (message.method==='Runtime.exceptionThrown') errors.push(message.params.exceptionDetails);
    if (message.method==='Network.requestWillBeSent') requests.push(message.params.request.url);
    if (!message.id || !pending.has(message.id)) return;
    const {resolve,reject}=pending.get(message.id);
    pending.delete(message.id);
    if (message.error) reject(Error(message.error.message));
    else resolve(message.result);
  });
  const cdp = (method,params={}) => new Promise((resolve,reject)=>{
    const id=++sequence;
    pending.set(id,{resolve,reject});
    socket.send(JSON.stringify({id,method,params}));
  });
  const evaluate = async expression => {
    const result=await cdp('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true,userGesture:true});
    if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description||result.exceptionDetails.text);
    return result.result.value;
  };
  async function route(id) {
    await evaluate('location.hash='+JSON.stringify(id));
    const selector = JSON.stringify('nav a[aria-current="page"][href="#'+id+'"]');
    await ready(()=>evaluate('location.hash === "#'+id+'" && !!document.querySelector('+selector+')'));
    await wait(170);
  }
  async function click(text,scope='main') {
    return evaluate(`(() => {
      const buttons=[...document.querySelectorAll(${JSON.stringify(scope)}+' button')];
      const hit=buttons.find(node=>node.textContent.trim()===${JSON.stringify(text)} && !node.disabled);
      if (!hit) throw Error('Button missing: '+${JSON.stringify(text)});
      hit.click();
    })()`);
  }
  async function fill(name,value) {
    return evaluate(`(() => {
      const node=document.querySelector('dialog [name="'+${JSON.stringify(name)}+'"]')||
                 document.querySelector('main [name="'+${JSON.stringify(name)}+'"]');
      if (!node) throw Error('Missing field');
      node.value=${JSON.stringify(value)};
      node.dispatchEvent(new Event('change',{bubbles:true}));
    })()`);
  }
  async function screenshot(name) {
    if (!process.argv.includes('--screenshots')) return;
    const opts={format:'png',captureBeyondViewport:false};
    if (name==='06-workflow' || name==='04-agents') {
      const {cssContentSize}=await cdp('Page.getLayoutMetrics');
      opts.captureBeyondViewport=true;
      opts.clip={x:0,y:0,width:cssContentSize.width,height:Math.min(cssContentSize.height,2400),scale:1};
    }
    const image=await cdp('Page.captureScreenshot',opts);
    await writeFile(new URL('./screenshots/'+name+'.png',import.meta.url),Buffer.from(image.data,'base64'));
  }

  await cdp('Page.enable');
  await cdp('Runtime.enable');
  await cdp('Network.enable');
  await cdp('Emulation.setDeviceMetricsOverride',{width:1536,height:1050,deviceScaleFactor:1,mobile:false});
  await cdp('Page.navigate',{url:origin+'/#overview'});
  await ready(()=>evaluate('document.querySelectorAll(".role-button").length===8 && document.querySelector(".metric strong").textContent==="1"'));
  for (const [i,id] of screens.entries()) {
    await route(id);
    assert.equal(await evaluate('document.querySelector("h1").textContent'), [ 'Overview','Projects','Virtual Office','Agents',
      'Task Queue','SDLC Workflow','Artifacts','Quality & Tests','Execution Logs','System Monitor','Settings' ][i]);
    assert.equal(await evaluate('document.getElementById("source-badge").textContent'),'MOCK DATA');
    await screenshot(String(i+1).padStart(2,'0')+'-'+id);
  }

  await route('office');
  await click('+');
  assert.equal(await evaluate('document.querySelector("[data-zoom-value]").value'),'125%');
  await evaluate('document.querySelector("[data-role=security]").click()');
  assert.match(await evaluate('document.getElementById("selected-agent").textContent'),/Security Reviewer/);
  await evaluate('document.querySelector("[data-fullscreen]").click()');
  await ready(()=>evaluate('Boolean(document.fullscreenElement || document.querySelector(".office-panel.expanded"))'));
  await evaluate('document.querySelector("[data-fullscreen]").click()');
  await ready(()=>evaluate('!(document.fullscreenElement || document.querySelector(".office-panel.expanded"))'));
  assert.equal(await evaluate('document.querySelectorAll(".role-button").length'),8);
  await route('monitor');
  const monitor=await evaluate('document.querySelector("main").innerText');
  assert.match(monitor,/GPU compute\s+68%/);
  assert.match(monitor,/VRAM allocated\s+6\.40 GiB\s+8\.00 GiB capacity · 80% occupied/);
  assert.match(monitor,/15 GiB minimum reserve/);

  await route('projects');
  const search = 'document.querySelector("[type=search]")';
  await evaluate(`${search}.value='beacon'; ${search}.dispatchEvent(new Event('input'))`);
  assert.equal(await evaluate('document.querySelectorAll(".project-card").length'),1);
  await click('+ New project');
  await fill('title','An isolated demo');
  await fill('project','isolated-demo');
  await fill('brief','Preview the controller workflow with synthetic data.');
  await click('Create project','dialog');
  await ready(()=>evaluate('location.hash==="#queue" && document.querySelector("main").textContent.includes("An isolated demo")'));
  await fill('task','Synthetic task addendum');
  await click('Start workflow');
  await ready(()=>evaluate('document.querySelector("main").innerText.includes("Queued")'));
  await click('Pause');
  await ready(()=>evaluate('document.querySelector("main").innerText.includes("Paused")'));
  await click('Resume');
  await ready(()=>evaluate('document.querySelector("main").innerText.includes("Queued")'));
  await click('Cancel');
  await click('Cancel project','dialog');
  await ready(()=>evaluate('document.querySelector("main").innerText.includes("Cancelled")'));

  await route('projects');
  await click('Import repository');
  await fill('title','Imported sample');
  await fill('project','imported-sample');
  await fill('brief','Import the staged synthetic source.');
  await fill('staged','sample-repository');
  assert.match(await evaluate('document.querySelector("[name=paths]").value'),/src\/indexer.py/);
  await click('Import project','dialog');
  await ready(()=>evaluate('location.hash==="#queue" && document.querySelector("main").textContent.includes("Imported sample")'));

  await evaluate('document.getElementById("project-picker").value="quartz-archive"; document.getElementById("project-picker").dispatchEvent(new Event("change"));');
  await route('quality');
  await click('Open tested candidate');
  await ready(()=>evaluate('document.querySelector("dialog").open && document.querySelector("dialog").textContent.includes("Sandbox log")'));
  await screenshot('12-artifact-review');
  await evaluate('document.querySelector("dialog select").value="src/indexer.py"; document.querySelector("dialog select").dispatchEvent(new Event("change"));');
  await ready(()=>evaluate('document.querySelector("dialog").textContent.includes("def normalize_label")'));
  await click('Use passing receipt','dialog');
  assert.equal(await evaluate('document.querySelector("[name=evidence_sha256]").value.length'),64);
  await fill('reviewer','Preview operator');
  await click('Approve exact SHA-256','dialog');
  await ready(()=>evaluate('!document.querySelector("dialog").open'));
  await route('artifacts');
  await click('Development handoff');
  await ready(()=>evaluate('document.querySelector("dialog").open'));
  assert.equal(await evaluate('Array.from(document.querySelectorAll("dialog button")).some(node=>node.textContent==="Download deliverable")'),true);
  await click('Download deliverable','dialog');
  await evaluate('document.querySelector("dialog").close()');

  await evaluate(`(async()=>{
    const original=window.fetch;
    try {
      window.fetch=(path,options)=>{
        if(path!=='/api/control'||options.redirect!=='error'||options.mode!=='same-origin'||options.credentials!=='omit'||
           JSON.parse(options.body).action!=='submit') throw Error('API adapter contract failed');
        return Promise.resolve(new Response('{"ok":true}'));
      };
      await new StudioApi.LocalAdapter('synthetic-key').mutate('/api/control',{project:'fixture',action:'submit'});
    } finally {window.fetch=original;}
  })()`);

  await cdp('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
  await route('overview');
  await cdp('Page.reload',{ignoreCache:true});
  await ready(()=>evaluate('document.querySelectorAll(".role-button").length===8 && document.getElementById("project-picker").value==="atlas-docs"'));
  assert.equal(await evaluate('document.documentElement.scrollWidth<=window.innerWidth'),true);
  await evaluate('document.getElementById("toggle-sidebar").click()');
  assert.equal(await evaluate('getComputedStyle(document.querySelector(".sidebar")).display'),'flex');
  await evaluate('document.getElementById("toggle-sidebar").click()');
  await screenshot('13-mobile-overview');
  assert.deepEqual(errors,[]);
  assert.ok(requests.every(url=>url.startsWith(origin+'/') || url==='about:blank'||url.startsWith('blob:'+origin)));
  console.log('Verified 11 screens, mobile layout, office controls, synthetic project lifecycle, import, test receipt, artifact approval and download. No live API requests.');
} finally {
  socket?.close();
  chrome.kill('SIGTERM');
  await new Promise(resolve=>{
    if (chrome.exitCode!==null||chrome.signalCode!==null) resolve();
    else {chrome.once('exit',resolve); setTimeout(resolve,3000).unref();}
  });
  await rm(profile,{recursive:true,force:true,maxRetries:4});
}
