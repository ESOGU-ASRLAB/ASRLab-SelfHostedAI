import assert from 'node:assert/strict';
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync, spawn } from 'node:child_process';
import { setTimeout as wait } from 'node:timers/promises';

const root = dirname(fileURLToPath(import.meta.url));
const fioriReview = process.argv.includes('--fiori-review');
const outputFolder = fioriReview ? join(root,'fiori-preview') : root;
const reviewStyles = fioriReview ? await readFile(join(outputFolder,'appearance.css')) : null;
const {project,overview} = JSON.parse(execFileSync('python3',['-B',join(root,'read-snapshot.py')],{encoding:'utf8'}));
const selectedRecord=overview.projects.find(item=>item.project===project);
assert.ok(selectedRecord);
const sizes=[[1920,1080],[1600,900],[1366,768],[1280,720]];
const results=[];
const origin='http://asrlab-layout.invalid';

async function ready(check, description) {
  for (let i=0;i<125;i++) {
    if (await check()) return;
    await wait(60);
  }
  throw Error('Timed out waiting for '+description);
}

async function run(zoom) {
  const profile=await mkdtemp(join(tmpdir(),'asrlab-review-chrome-'));
  await mkdir(join(profile,'Default'));
  await writeFile(join(profile,'Default','Preferences'),JSON.stringify({
    partition:{default_zoom_level:{x:Math.log(zoom)/Math.log(1.2)}}
  }));
  const browser=spawn('/usr/bin/google-chrome', [
    '--headless','--disable-background-networking','--disable-component-update','--disable-sync','--disable-gpu',
    '--force-device-scale-factor=1','--no-first-run','--no-proxy-server','--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'
  ],{stdio:'ignore'});
  let socket;
  try {
    let port;
    await ready(async()=>{
      try {port=(await readFile(join(profile,'DevToolsActivePort'),'utf8')).split('\n')[0];}
      catch (error) {if (error.code!=='ENOENT') throw error;}
      return port;
    },'Chrome');
    const target=(await (await fetch('http://127.0.0.1:'+port+'/json/list')).json()).find(item=>item.type==='page');
    socket=new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve,reject)=> {
      socket.addEventListener('open',resolve,{once:true});
      socket.addEventListener('error',reject,{once:true});
    });
    let seq=0;
    const commands=new Map(), errors=[], blocked=[];
    let servedOverview=0;
    const cdp=(method,params={})=>new Promise((resolve,reject)=>{
      commands.set(++seq,{resolve,reject});
      socket.send(JSON.stringify({id:seq,method,params}));
    });
    const evaluate=async expression=>{
      const result=await cdp('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true,userGesture:true});
      if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description||result.exceptionDetails.text);
      return result.result.value;
    };
    const assetTypes={
      '/':['index.html','text/html'], '/app.js':['app.js','text/javascript'], '/office.js':['office.js','text/javascript'],
      '/style.css':['style.css','text/css'],'/vendor/star-office/layout.js':['vendor/star-office/layout.js','text/javascript']
    };
    let pathToAssets=join(root,'dashboard');
    async function request({requestId,request}) {
      const url=new URL(request.url);
      if (url.origin!==origin || request.method!=='GET') {
        blocked.push([url.origin,request.method]);
        await cdp('Fetch.failRequest',{requestId,errorReason:'BlockedByClient'});
        return;
      }
      let responseCode=200;
      let body=Buffer.alloc(0), mime='text/plain';
      if (assetTypes[url.pathname]) {
        const [name,kind]=assetTypes[url.pathname];
        body=await readFile(join(pathToAssets,name));
        if (reviewStyles && url.pathname==='/style.css' && pathToAssets===join(root,'dashboard')) {
          body=Buffer.concat([body,Buffer.from('\n'),reviewStyles]);
        }
        mime=kind;
      } else if (url.pathname==='/agents' || url.pathname==='/api/overview') {
        if (url.pathname==='/api/overview') servedOverview++;
        const state=url.pathname==='/agents'?overview.actors:overview;
        body=Buffer.from(JSON.stringify(state));mime='application/json';
      } else responseCode=404;
      await cdp('Fetch.fulfillRequest',{requestId,responseCode,responseHeaders:[
        {name:'Content-Type',value:mime+'; charset=utf-8'},
        {name:'Cache-Control',value:'no-store'},
        {name:'Content-Security-Policy',value:"default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"}
      ],body:body.toString('base64')});
    }
    socket.addEventListener('message',event=>{
      const message=JSON.parse(event.data);
      if (message.method==='Runtime.exceptionThrown') errors.push(message.params.exceptionDetails);
      if (message.method==='Fetch.requestPaused') request(message.params).catch(error=>errors.push(error.message));
      if (!commands.has(message.id)) return;
      const {resolve,reject}=commands.get(message.id);
      commands.delete(message.id);
      if (message.error) reject(Error(message.error.message));
      else resolve(message.result);
    });
    async function load(version) {
      pathToAssets=version==='before'?join(root,'..','dashboard'):join(root,'dashboard');
      await cdp('Page.navigate',{url:origin+'/?version='+version});
      await ready(()=>evaluate('document.readyState==="complete" && Boolean(window.displayOverview)'), 'original dashboard JS');
      await evaluate(`selected=${JSON.stringify(project)}; byId('project-controls').hidden=false; byId('login').hidden=true;
        displayOverview(${JSON.stringify(overview)}); true`);
    }
    async function capture(name) {
      const {data}=await cdp('Page.captureScreenshot',{format:'png'});
      await writeFile(join(outputFolder,'screenshots',name+'.png'),Buffer.from(data,'base64'));
    }
    await cdp('Runtime.enable');
    await cdp('Page.enable');
    await cdp('Fetch.enable',{patterns:[{urlPattern:'*'}]});
    for (const [w,h] of sizes) {
      await cdp('Emulation.setDeviceMetricsOverride',{width:w,height:h,deviceScaleFactor:1,mobile:false});
      const pair=(w===1280 && zoom===1.25)||(w===1600 && zoom===1);
      let baselineScroll = null;
      if (pair && !fioriReview) {
        await load('before');
        baselineScroll=await evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth');
        await capture(`before-${w}x${h}-${Math.round(100*zoom)}`);
      }
      await load('after');
      if (fioriReview) assert.equal(await evaluate('getComputedStyle(document.body).backgroundColor'),'rgb(19, 30, 41)');
      const metrics=await evaluate(`(() => {
        const doc=document.documentElement;
        const panel=document.querySelector('.project-panel').getBoundingClientRect();
        const fields=[...document.querySelectorAll('.project-panel select,.project-panel input,.project-panel textarea')]
          .filter(field=>field.getClientRects().length);
        const table=document.querySelector('.table-wrap');
        return {viewport:innerWidth,page_client_width:doc.clientWidth,height:innerHeight,zoom:devicePixelRatio,scroll:doc.scrollWidth,
          bodyScroll:document.body.scrollWidth, fields:fields.length,
          fieldsInPanel:fields.every(field=>{const box=field.getBoundingClientRect();
            return box.left>=panel.left-.5 && box.right<=panel.right+.5;}),
          tableInViewport:table.getBoundingClientRect().right<=doc.clientWidth+.5,actors:document.querySelectorAll('.desk').length,
          tableInsideScroll:table.scrollWidth>table.clientWidth};
      })()`);
      assert.ok(Math.abs(metrics.zoom-zoom)<.01,`Actual browser page zoom: ${metrics.zoom} expected ${zoom}`);
      assert.ok(Math.abs(metrics.viewport*metrics.zoom-w)<2,`Viewport width ${metrics.viewport} for resolution ${w}`);
      // At fractional Chrome zoom the body's independently rounded width can
      // differ by one CSS pixel. The document scrollport must match exactly.
      assert.ok(metrics.scroll<=metrics.page_client_width && metrics.bodyScroll<=metrics.page_client_width+1,JSON.stringify(metrics));
      assert.ok(metrics.fields>=5 && metrics.fieldsInPanel && metrics.tableInViewport,JSON.stringify(metrics));
      assert.equal(metrics.actors,8);
      assert.match(await evaluate('byId("selected-project").textContent'),new RegExp(selectedRecord.project));
      results.push({resolution:`${w}x${h}`,page_zoom_percent:Math.round(100*zoom),baseline_page_extra_width:baselineScroll,...metrics});
      if (pair) await capture(`${fioriReview?'fiori':'after'}-${w}x${h}-${Math.round(100*zoom)}`);
      if (w===1280 && zoom===1.25) {
        await evaluate('byId("workflow").scrollIntoView()');
        await capture(fioriReview?'fiori-workflow-1280x720-125':'after-workflow-1280x720-125');
        await evaluate('document.querySelector(".stage-notes .err-cell")?.closest("details").setAttribute("open", "")');
        assert.ok(await evaluate('document.documentElement.scrollWidth<=document.documentElement.clientWidth'));
      }
    }
    if (zoom === 1) {
      await evaluate(`(() => {
        const project=byId('projects');
        const mode=byId('switch-execution-mode');
        const staged=byId('staged-imports');
        const advanced=byId('mode-switch-box');
        if(advanced.open) throw Error('Advanced section started expanded');
        advanced.open=true;
        const title=byId('intake').elements.title;
        title.value=project.selectedOptions[0].textContent;
        const reviewer=byId('mode-switch-form').elements.reviewer;
        reviewer.value=project.value;
        mode.value=mode.value==='autonomous'?'supervised':'autonomous';
        mode.dispatchEvent(new Event('change'));
        byId('role-model-select').selectedIndex=byId('role-model-select').options.length-1;
        window.originalDraft=[title.value,reviewer.value,mode.value,staged.value,byId('role-model-select').value,project.value];
        window.originalOptions=project.options[0];
        project.focus();
        // Browser-local routing only. The intercepted page cannot reach live HTTP.
        key='layout-check';
      })()`);
      const previous=servedOverview;
      await ready(()=>servedOverview>previous,'a polling refresh');
      await evaluate('Promise.resolve(refreshTail)');
      assert.equal(await evaluate(`JSON.stringify(window.originalDraft)===JSON.stringify([
        byId('intake').elements.title.value, byId('mode-switch-form').elements.reviewer.value,
        byId('switch-execution-mode').value, byId('staged-imports').value,
        byId('role-model-select').value, byId('projects').value]) &&
        window.originalOptions===byId('projects').options[0]`),true);
      assert.equal(await evaluate('Array.from(document.querySelectorAll(".project-panel input,.project-panel select,.project-panel textarea")).filter(el=>el.getClientRects().length).every(el=>el.getBoundingClientRect().right<=document.querySelector(".project-panel").getBoundingClientRect().right+.5)'),true);

      const gpu=overview.resources.gpus?.[0];
      if (gpu && gpu.total_bytes>0) {
        const computed=(gpu.used_bytes/gpu.total_bytes*100).toFixed(1)+'%';
        assert.ok((await evaluate('byId("resources").innerText')).includes('('+computed+')'));
      }
      assert.match(await evaluate('byId("resources").innerText'),/15 GiB reserve/);
      const stages=await evaluate('[...byId("jobs").rows].map(row=>({status:row.cells[1].innerText,policy:row.cells[2].innerText,visible:row.cells[4].innerText}))');
      for (const [i,job] of overview.jobs.entries()) {
        if (job.accepted===1 && job.status==='SUCCEEDED') {
          assert.equal(stages[i].status,'Completed');
          assert.doesNotMatch(stages[i].policy,/Policy blocked/i);
          assert.doesNotMatch(stages[i].visible,/Latest execution error/);
        }
        if (job.status==='FAILED') assert.equal(stages[i].status,'Failed');
      }

      await evaluate('byId("office-zoom-in").click()');
      assert.equal(await evaluate('byId("office-zoom").value'),'125%');
      assert.ok(await evaluate('document.querySelector(".canvas-wrap").scrollWidth>document.querySelector(".canvas-wrap").clientWidth'));
      await evaluate('byId("office-fullscreen").click()');
      await ready(()=>evaluate('byId("office-fullscreen").getAttribute("aria-pressed")==="true"'),'fullscreen');
      await evaluate('byId("office-fullscreen").click()');
      await ready(()=>evaluate('byId("office-fullscreen").getAttribute("aria-pressed")==="false"'),'exit fullscreen');
    }
    assert.deepEqual(errors,[]);
    assert.deepEqual(blocked,[]);
  } finally {
    socket?.close();
    browser.kill('SIGTERM');
    await new Promise(resolve=>{
      if (browser.exitCode!==null||browser.signalCode!==null) resolve();
      else {browser.once('exit',resolve);setTimeout(resolve,3000).unref();}
    });
    await rm(profile,{recursive:true,force:true,maxRetries:4});
  }
}

for (const zoom of [.8,1,1.25]) await run(zoom);
const record={screen_matrix:results,existing_project_title_characters:selectedRecord.title.length,real_records:overview.projects.length,
  real_stages:overview.jobs.length,real_events:overview.events.length,live_requests:0,storage_writes_to_controller:0,
  verified:['Automatic polling preserves input text, native project options and selected values.',
    'Closed advanced controls, eight role cards, canvas zoom and fullscreen.',
    'VRAM occupancy calculated independently of GPU utilization and 15 GiB disk reserve displayed.',
    'Accepted stages stay completed with earlier validation failures retained in details; failed stages are labeled failed.']};
await writeFile(join(outputFolder,'browser-verification.json'),JSON.stringify(record,null,2)+'\n');
console.log('Passed all '+results.length+' actual Chrome page-zoom and resolution combinations.');
