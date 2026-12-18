'use strict';
(() => {
  const {roles,stages,phaseKey,activeStates,modelLabel,stateLabel,PreviewAdapter,LocalAdapter} = StudioApi;
  const $ = id => document.getElementById(id);
  const view = $('view');
  const nav = [
    ['overview','Overview','⊞'],['projects','Projects','▱'],['office','Virtual Office','◫'],['agents','Agents','♙'],
    ['queue','Task Queue','≡'],['workflow','SDLC Workflow','⌘'],['artifacts','Artifacts','◇'],
    ['quality','Quality & Tests','✓'],['logs','Execution Logs','≣'],['monitor','System Monitor','◴'],['settings','Settings','⚙']
  ];
  const deployment = location.origin === 'http://127.0.0.1:19001';
  const preview = !deployment;
  let api = preview ? new PreviewAdapter() : null;
  let data = {};
  let selected = preview ? 'atlas-docs' : '';
  let selectedRole = 'developer';
  let currentPage = '';
  let floor, zoom = 1, noticeTimer, fetching = false, retryRefresh = false;
  let resourceSamples = [];
  const statusCache = new Map();
  const filters = {search:'',status:'All projects'};
  const presentation = {
    overview:'Project health, local inference and engineering activity.',
    projects:'Create a project, import a repository or continue a verified revision.',
    office:'Follow controller activity and inspect each role on the engineering floor.',
    agents:'Review responsibilities, assigned models and the latest role evidence.',
    queue:'Start a task or control an existing project.',
    workflow:'Inspect stage outcomes, validation decisions and artifact handoffs.',
    artifacts:'Browse checksum-bound handoffs and local deliverables.',
    quality:'Inspect independent test receipts, acceptance criteria and defensive findings.',
    logs:'Read the bounded controller event history for the selected project.',
    monitor:'Inspect observed host resources and the local inference workload.',
    settings:'Configure the selected project and Studio preferences.'
  };

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function append(parent, ...children) {
    parent.append(...children.filter(Boolean));
    return parent;
  }
  function button(label, run, cls = 'button') {
    const node = el('button',label,cls);
    node.type='button';
    node.onclick = () => execute(run);
    return node;
  }
  function link(label, href, cls = 'button subtle') {
    const node=el('a',label,cls);
    node.href=href;
    return node;
  }
  function badge(label, tone = '') {
    return append(el('span',null,'badge '+tone),el('i'),el('span',label));
  }
  function tone(label) {
    if (/pass|complet|accepted|healthy|policy_validated/i.test(label)) return 'green';
    if (/fail|reject|cancel|error/i.test(label)) return 'red';
    if (/wait|pause|attention|blocked|reconcil/i.test(label)) return 'amber';
    if (/queue|running|coding|active|reading|testing|packaging|planning|documenting/i.test(label)) return 'cyan';
    return '';
  }
  function panel(title, body, action) {
    return append(el('section',null,'panel'),
      append(el('div',null,'panel-head'),el('h2',title),action),
      append(el('div',null,'panel-body'),body));
  }
  function empty(message) { return el('p',message,'empty'); }
  function factList(rows) {
    const list=el('dl',null,'fact-list');
    for (const [key,value] of rows) list.append(append(el('div',null,'fact'),el('dt',key),el('dd',value ?? 'Unknown')));
    return list;
  }
  function details(label, body) {
    return append(el('details'),el('summary',label),body);
  }
  function timeLabel(value) {
    if (!value) return 'Unknown';
    const parsed = typeof value === 'number' ? new Date(value*1000) :
      new Date(value.includes('T') ? value : value.replace(' ','T')+'Z');
    return Number.isNaN(parsed.getTime()) ? 'Unknown' : parsed.toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'});
  }
  const gib = n => Number.isFinite(n) ? (n/2**30).toFixed(2) + ' GiB' : 'Unknown';
  const num = n => Number.isFinite(n) ? String(n) : 'Unknown';
  const pct = n => Number.isFinite(n) ? n.toFixed(0) + '%' : 'Unknown';
  function elapsed(n) {
    if (!Number.isFinite(n)) return 'Unknown';
    const seconds=Math.max(0,Math.floor(n));
    return Math.floor(seconds/60)+'m '+String(seconds%60).padStart(2,'0')+'s';
  }
  function project() { return data.projects?.find(item => item.project===selected); }
  function roleJob(id) {
    const stage = id==='qa' && data.jobs?.find(job => phaseKey(job.stage)==='qa_spec' && job.status==='RUNNING') ? 'qa_spec' : id;
    return data.jobs?.find(job => phaseKey(job.stage)===stage);
  }
  function projectStatus(item) {
    if (item.control==='CANCELLED') return 'Cancelled';
    if (item.control==='PAUSED') return 'Paused';
    if (!item.submitted) return 'Draft';
    if (preview && item.demoState) return item.demoState;
    const jobs=statusCache.get(item.project);
    if (!jobs) {
      if (data.active_summary?.project===item.project) return 'Running';
      return 'Unknown';
    }
    if (jobs.some(job=>job.status==='RUNNING')) return 'Running';
    if (jobs.some(job=>job.status==='RECONCILIATION_REQUIRED')) return 'Needs attention';
    if (jobs.some(job=>job.status==='FAILED')) return 'Failed';
    if (jobs.some(job=>job.accepted===0)) return 'Needs attention';
    if (jobs.find(job=>phaseKey(job.stage)==='release')?.status==='SUCCEEDED') return 'Completed';
    if (jobs.some(job=>job.status==='READY')) return 'Queued';
    return 'Unknown';
  }
  function jobStatus(job) { return job.accepted===0 ? 'Awaiting approval' : stateLabel(job.status); }
  function notice(msg,error=false) {
    clearTimeout(noticeTimer);
    const popup=$('notice');
    popup.textContent=msg; popup.dataset.error=error;popup.hidden=false;
    noticeTimer=setTimeout(()=>{popup.hidden=true;},4600);
  }
  async function execute(action) {
    try { await action(); }
    catch (error) { notice(error.message,true); }
  }
  function page() {
    const hash=location.hash.slice(1);
    return nav.some(([id])=>id===hash) ? hash : 'overview';
  }
  function heading(id,action) {
    return append(el('div',null,'page-head'),
      append(el('div'),el('h1',nav.find(item=>item[0]===id)[1]),el('p',presentation[id])),action);
  }
  function select(values,value,placeholder) {
    const node=el('select');
    if (placeholder) {
      const option=el('option',placeholder);option.value='';node.append(option);
    }
    for (const v of values) {
      const [key,label]=Array.isArray(v)?v:[v,v];
      const option=el('option',label);
      option.value=key;node.append(option);
    }
    if (value!==undefined) node.value=value;
    return node;
  }
  function field(label,input,name,props={}) {
    input.name=name;Object.assign(input,props);
    return append(el('label'),el('span',label),input);
  }
  function input(label,name,properties={}) { return field(label,el('input'),name,properties); }
  function area(label,name,properties={}) { return field(label,el('textarea'),name,properties); }
  function modelSelect(label,name,value) {
    return field(label,select((data.models||[]).map(model=>[model,modelLabel(model)]),value),name);
  }
  function form(fields, label, onSubmit) {
    const node=append(el('form',null,'editor'),...fields);
    const submit=el('button',label,'button primary');
    submit.type='submit';
    node.append(append(el('div',null,'form-actions'),submit));
    node.addEventListener('submit',event=>{
      event.preventDefault();
      submit.disabled=true;
      execute(async()=>{
        try { await onSubmit(Object.fromEntries(new FormData(node)),node); }
        finally { submit.disabled=false; }
      });
    });
    return node;
  }
  function openDialog(title,...contents) {
    $('dialog-title').textContent=title; $('dialog-body').replaceChildren(...contents);
    if (!$('dialog').open) $('dialog').showModal();
  }
  async function mutate(path,data,success) {
    if (!api) throw Error('Unlock the local connection first.');
    await api.mutate(path,data);
    if (success) notice(preview?'Preview only · '+success:success);
  }
  function serviceItems() {
    const services=data.resources?.services || {};
    const entries=[['dashboard','Management interface'],['worker','SDLC worker'],
      ['ollama','Ollama inference'],['sandbox','Rootless sandbox']];
    return factList(entries.map(([key,label])=>[label, services[key] ? stateLabel(services[key]) :
      key==='dashboard' && api && !preview && data.projects ? 'API reachable' : 'Unknown']));
  }
  function timeline(events,full=false) {
    if (!events?.length) return empty('No events reported for this project.');
    const list=el('ul',null,'row-list timeline');
    for (const event of events.slice(0,full?60:4)) {
      const label=stateLabel(event.action);
      const content=append(el('div'),el('strong',label),el('small',stages[phaseKey(event.stage)]||phaseKey(event.stage)));
      if (full && event.detail) content.append(details('Event detail',el('pre',event.detail)));
      list.append(append(el('li'), el('span',null,'event-mark'),content,el('small',timeLabel(event.at),'end mono')));
    }
    return list;
  }
  function artifactList(jobs,compact=false) {
    const known=jobs?.filter(job=>job.packet_sha256)||[];
    if (!known.length) return empty('No checksum-bound handoffs for this project yet.');
    const list=el('ul',null,'row-list');
    for (const job of (compact ? [...known].reverse().slice(0,3) : known)) {
      const name=stages[phaseKey(job.stage)]||phaseKey(job.stage);
      const action=button(name+' handoff',()=>inspect(job),'text-button');
      list.append(append(el('li'),el('span','◇','muted'),
        append(el('div'),action,el('small',job.packet_sha256.slice(0,12),'mono')),
        append(el('div',null,'end'),badge(jobStatus(job),tone(jobStatus(job))))));
    }
    return list;
  }
  function attentionList() {
    const rows=data.human_interventions||[];
    const projects=(data.projects||[]).filter(item=>['Failed','Paused','Needs attention'].includes(projectStatus(item)));
    const list=el('ul',null,'row-list');
    for (const item of rows) list.append(append(el('li'),badge(stateLabel(item.reason),'amber'),
      append(el('div'),el('strong',stages[item.stage]||item.stage),el('small',item.diagnostics?.[0]))));
    for (const item of projects.filter(item=>item.project!==selected || !rows.length).slice(0,4)) {
      const open=button(item.title,()=>chooseProject(item.project,'workflow'),'text-button');
      list.append(append(el('li'),append(el('div'),open,el('small',item.project)),append(el('div',null,'end'),
        badge(projectStatus(item),tone(projectStatus(item))))));
    }
    return list.childElementCount ? list : empty('No attention items in the observed projects.');
  }
  function stat(label,value,detail,icon) {
    return append(el('section',null,'metric'),append(el('div'),el('span',label),el('span',icon,'metric-icon')),
      el('strong',num(value)),el('small',detail));
  }
  function normalizedActors() {
    let foundActive=false;
    return Object.entries(roles).map(([id,[name]])=>{
      const row=data.actors?.find(actor=>actor.agentId===id);
      let state=row?.office_state || ({error:'failed',executing:'executing',writing:'coding',researching:'reading'}[row?.state]) ||
        (row?.state==='idle'?'idle':'unknown');
      if (activeStates.has(state)&&!row?.controller_driven) {
        if (foundActive) state='unknown';
        else foundActive=true;
      }
      return {...row,agentId:id,name:row?.name||name,office_state:state};
    });
  }
  function activeActor() {
    return normalizedActors().find(actor=>activeStates.has(actor.office_state) && !actor.controller_driven) ||
      normalizedActors().find(actor=>activeStates.has(actor.office_state));
  }
  function roster(panelNode, actors) {
    const strip=panelNode.querySelector('[data-office-roster]');
    const previous=strip.querySelector(':focus');
    const previousId=previous?.dataset.role;
    strip.replaceChildren(...actors.map(actor=>{
      const [name, ,color]=roles[actor.agentId];
      const node=button(name,()=>selectRole(actor.agentId),'role-button');
      node.dataset.role=actor.agentId;
      node.title=name+' · '+stateLabel(actor.office_state);
      node.setAttribute('aria-pressed',String(actor.agentId===selectedRole));
      const dot=el('span',null,'role-dot');dot.style.setProperty('--role-color',color);
      node.prepend(dot);
      return node;
    }));
    if (previousId) strip.querySelector('[data-role="'+previousId+'"]')?.focus({preventScroll:true});
  }
  function officePanel() {
    const section=$('office-template').content.firstElementChild.cloneNode(true);
    for (const control of section.querySelectorAll('[data-zoom]')) {
      control.onclick=()=>{
        zoom=Math.max(1,Math.min(2,zoom+Number(control.dataset.zoom)*.25));
        applyZoom(section);
      };
    }
    const fullscreen=section.querySelector('[data-fullscreen]');
    fullscreen.onclick=()=>execute(async()=>{
      if (document.fullscreenElement===section) await document.exitFullscreen();
      else if (section.classList.contains('expanded')) section.classList.remove('expanded');
      else {
        try { await section.requestFullscreen(); }
        catch { section.classList.add('expanded'); }
      }
      fullscreen.setAttribute('aria-pressed',String(document.fullscreenElement===section||section.classList.contains('expanded')));
    });
    section.addEventListener('fullscreenchange',()=>fullscreen.setAttribute('aria-pressed',String(document.fullscreenElement===section)));
    return section;
  }
  function applyZoom(section) {
    section.querySelector('canvas').style.width=zoom*100+'%';
    section.querySelector('[data-zoom-value]').value=Math.round(100*zoom)+'%';
    section.querySelector('[data-zoom="-1"]').disabled=zoom===1;
    section.querySelector('[data-zoom="1"]').disabled=zoom===2;
  }
  function agentCard(actor) {
    const [,abbr,color,description]=roles[actor.agentId];
    const token=el('span',actor.controller_driven?'CTRL':abbr,'avatar-token');
    token.style.setProperty('--role-color',color);
    const job=roleJob(actor.agentId);
    const status=stateLabel(actor.office_state);
    const fragments=[
      append(el('div',null,'nameplate'),token,append(el('div'),el('h3',actor.name),el('small',description,'muted'))),
      badge(status,tone(status)),
      factList([['Project',actor.project_title||actor.project],['Stage',stages[phaseKey(actor.stage)]],
        ['Model',actor.controller_driven?'Controller-driven':actor.model?modelLabel(actor.model):null],
        ['Current activity',actor.detail],['Elapsed',elapsed(actor.elapsed_seconds)],['Agent turns',num(actor.agent_turns)],
        ['Model requests',num(actor.model_requests)],['Repair attempts',num(job?.repair_attempts)],
        ['Recent tool',actor.tool_activity],['Validation',job?.latest_validation?.decision ?
          stateLabel(job.latest_validation.decision):null]])];
    if (job?.packet_sha256) fragments.push(button('Inspect stage handoff',()=>inspect(job),'button subtle'));
    return append(el('div',null,'stack'),...fragments);
  }
  function synchronizeOffice() {
    const section=view.querySelector('.office-panel');
    if (!section) return;
    const actors=normalizedActors();
    if (!floor) {
      floor=new StudioFloor(section.querySelector('canvas'),selectRole);
      applyZoom(section);
    }
    floor.update(actors,selectedRole);
    const actor=activeActor();
    section.querySelector('[data-office-status]').textContent=actor ?
      actor.name+' · '+stateLabel(actor.office_state)+(actor.project_title?' · '+actor.project_title:'') :
      (data.actors ? 'No active role reported' : 'Activity unknown');
    const signature=JSON.stringify(actors.map(actor=>[actor.agentId,actor.name,actor.office_state]).concat([selectedRole]));
    if (section.dataset.roster!==signature) {
      roster(section,actors);section.dataset.roster=signature;
    }
    const detail=$('selected-agent');
    if (detail && !detail.contains(document.activeElement)) {
      detail.replaceChildren(agentCard(actors.find(row=>row.agentId===selectedRole)||actors[0]));
    }
  }
  function selectRole(role) {
    selectedRole=role;
    synchronizeOffice();
    if (currentPage==='overview') openDialog(roles[role][0],agentCard(normalizedActors().find(item=>item.agentId===role)));
    if (currentPage==='agents') render(true);
  }

  function overview() {
    const projects=data.projects||[];
    const statuses=projects.map(projectStatus);
    const count=name=>statuses.filter(status=>status===name).length;
    const unknown=statuses.includes('Unknown');
    const caption=preview?'Sample projects':unknown?'Observed projects only':'Observed projects';
    const actor=activeActor();
    const resident=data.resources?.resident_models;
    const left=append(el('div',null,'stack'),officePanel(),
      panel('Recent artifacts',artifactList(data.jobs,true),link('View artifacts','#artifacts')));
    const right=append(el('aside',null,'stack'),
      panel('Runtime', factList([['Active agent',actor?.name||(data.actors?'None observed':'Unknown')],
        ['Local model',Array.isArray(resident)?(resident.map(modelLabel).join(', ')||'None resident'):'Unknown'],
        ['Mode',project()?stateLabel(project().execution_mode):'Unknown'],['Free disk',gib(data.resources?.disk_free_bytes)]])),
      panel('Projects requiring attention',attentionList()),panel('Execution history',timeline(data.events),link('View logs','#logs')),
      panel('Service health',serviceItems()));
    return [heading('overview',button('+ New project',()=>wizard(),'button primary')),
      append(el('div',null,'stack'),append(el('div',null,'metrics'),
        stat('Active projects',data.projects?count('Running'):null,caption,'◉'),
        stat('Completed projects',data.projects?count('Completed'):null,caption,'✓'),
        stat('Failed projects',data.projects?count('Failed'):null,caption,'!'),
        stat('Queued tasks',data.projects?count('Queued'):null,caption,'≡')),
        append(el('div',null,'overview-grid'),left,right))];
  }
  function office() {
    const detail=el('div');detail.id='selected-agent';
    return [heading('office'),append(el('div',null,'office-grid'),officePanel(),panel('Agent details',detail))];
  }
  function agents() {
    const cards=normalizedActors().map(actor=>append(el('section',null,'panel project-card'),agentCard(actor)));
    return [heading('agents',link('Open virtual office','#office')),append(el('div',null,'card-grid'),...cards)];
  }
  function projectCard(item) {
    const status=projectStatus(item);
    return append(el('article',null,'panel project-card'),
      append(el('div',null,'project-top'),append(el('div'),el('h2',item.title),el('small',item.project,'muted mono')),badge(status,tone(status))),
      item.description ? el('p',item.description,'project-description') : null,
      factList([['Execution',stateLabel(item.execution_mode)],['Orchestration',stateLabel(item.orchestration_mode)],
        ['Default model',modelLabel(item.model)],['Parent revision',item.continuation?.parent_project||'—']]),
      append(el('div',null,'actions'),button('Open workflow',()=>chooseProject(item.project,'workflow')),
        button('Task controls',()=>chooseProject(item.project,'queue'),'button subtle')));
  }
  function projectScreen() {
    const search=el('input');search.type='search';search.placeholder='Search projects'; search.value=filters.search;
    search.setAttribute('aria-label','Search projects');
    const dropdown=select(['All projects','Running','Queued','Completed','Paused','Needs attention','Failed','Draft','Cancelled','Unknown'],filters.status);
    dropdown.setAttribute('aria-label','Filter by project status');
    const grid=el('div',null,'card-grid');
    function update() {
      filters.search=search.value;filters.status=dropdown.value;
      const query=filters.search.trim().toLowerCase();
      const rows=(data.projects||[]).filter(item=>(!query||[item.title,item.project].some(v=>v.toLowerCase().includes(query))) &&
        (filters.status==='All projects'||projectStatus(item)===filters.status));
      grid.replaceChildren(...(rows.length?rows.map(projectCard):[empty('No projects match these filters.')]));
    }
    search.oninput=dropdown.onchange=update;
    update();
    return [heading('projects',append(el('div',null,'actions'),button('Import repository',()=>wizard(true)),
      button('+ New project',()=>wizard(),'button primary'))),
      append(el('div',null,'stack'),append(el('div',null,'filterbar'),search,dropdown),grid)];
  }
  function wizard(importMode=false) {
    const basic=[input('Project title','title',{required:true,maxLength:160,placeholder:'e.g. Document index'}),
      input('Project ID','project',{required:true,pattern:'[a-z0-9][a-z0-9\\-]{0,45}',placeholder:'document-index'})];
    const source=input('Staged folder','source',{placeholder:'Folder under the local import directory'});
    const paths=area('Import file paths, one per line','paths',{placeholder:'README.md\nsrc/indexer.py'});
    const staged=select((data.imports||[]).map(row=>[row.folder,row.folder]),'','Choose a staged repository');
    staged.onchange=()=>{
      const repo=data.imports.find(row=>row.folder===staged.value);
      source.querySelector('input').value=repo?.folder||'';
      paths.querySelector('textarea').value=repo?.files.join('\n')||'';
    };
    const importFields=details('Repository import',append(el('div',null,'editor'),field('Available repositories',staged,'staged'),source,paths));
    importFields.open=importMode;
    const advanced=details('Advanced configuration',append(el('div',null,'editor'),
      modelSelect('Default specialist model','model',data.models?.[0]),
      field('Execution mode',select([['autonomous','Autonomous · policy validation'],['supervised','Supervised · human stage review']],'autonomous'),'execution_mode'),
      field('Orchestration',select([['deterministic','Deterministic · controller-driven'],['llm_assisted','LLM-assisted · local model']],'deterministic'),'orchestration_mode')));
    const editor=form([append(el('div',null,'form-grid'),...basic),
      area('Describe the task','brief',{required:true,maxLength:8192,placeholder:'What should the agents build, and how will you verify it?'}),
      importFields,advanced],importMode?'Import project':'Create project',async values=>{
        const {paths:raw,staged:ignored,...request}=values;
        request.files=raw.split('\n').map(row=>row.trim()).filter(Boolean);
        request.source=request.source.trim();
        if (importMode && !request.source) throw Error('Choose a staged repository to import.');
        if (Boolean(request.source)!==Boolean(request.files.length)) throw Error('Provide both the staged folder and file paths.');
        await mutate('/api/intake',request,'Project created');
        $('dialog').close();
        await chooseProject(request.project,'queue');
      });
    openDialog(importMode?'Import repository':'Create project',editor);
  }

  function queue() {
    const item=project();
    if (!item) return [heading('queue'),empty('Select a project to view its queue.')];
    const content=el('div',null,'stack');
    const commands=el('div',null,'actions');
    for (const action of item.control==='CANCELLED'?[]:item.control==='PAUSED'?['resume','cancel']:['pause','cancel']) {
      commands.append(button(stateLabel(action),async()=>{
        if (action==='cancel') {
          openDialog('Cancel project work',el('p','Queued stages will stop. A running turn may finish without promotion.'),
            button('Cancel project',async()=>{
              await mutate('/api/control',{project:item.project,action},'Project cancelled');
              $('dialog').close();await refresh(true);
            },'button danger'));
          return;
        }
        await mutate('/api/control',{project:item.project,action},'Project '+(action==='pause'?'paused':'resumed'));
        await refresh(true);
      },action==='cancel'?'button danger':'button'));
    }
    content.append(panel(item.title,append(el('div',null,'stack'),factList([['Project status',projectStatus(item)],
      ['Mode',stateLabel(item.execution_mode)],['Orchestration',stateLabel(item.orchestration_mode)],['Model',modelLabel(item.model)],
      ['Submission digest',item.task_sha256||'—']]),commands)));
    if (!item.submitted && item.control==='ACTIVE') content.append(panel('Submit work',form([
      area('Task instructions (optional addendum)','task',{maxLength:8192,placeholder:'Add details to the saved project brief.'})
    ],'Start workflow',async values=>{
      await mutate('/api/control',{project:item.project,action:'submit',task:values.task},'Workflow queued');
      await refresh(true);
    })));
    const pending=(data.jobs||[]).filter(job=>['READY','RUNNING','RECONCILIATION_REQUIRED'].includes(job.status));
    const list=el('ul',null,'row-list');
    for (const job of pending) list.append(append(el('li'),el('strong',stages[phaseKey(job.stage)]),
      append(el('div',null,'end'),badge(jobStatus(job),tone(jobStatus(job))))));
    content.append(panel('Current stages',list.childElementCount?list:empty('No ready or running stages.')));
    return [heading('queue'),content];
  }
  function stagePanel(jobs) {
    if (!jobs?.length) return empty('Select a project with recorded stages.');
    const lane=el('div',null,'pipe');
    for (const [index,job] of jobs.entries()) {
      const role=phaseKey(job.stage);
      const status=jobStatus(job);
      const label=stages[role]||stateLabel(role);
      const center=append(el('div',null,'stack'),append(el('div',null,'actions'),badge(status,tone(status)),
        job.approval_source?badge(stateLabel(job.approval_source),tone(job.approval_source)):null));
      const fields=[['Turns',num(job.agent_turns)],['Ollama requests',num(job.model_requests)],['Repairs',num(job.repair_attempts)],
        ['Model',job.controller_driven?'Controller-driven':job.effective_model?modelLabel(job.effective_model):null]];
      const raw={error:job.last_error,validations:job.validations,routing:job.model_routing,
        execution_strategy:job.execution_strategy,checkpoint:job.checkpoint_reused};
      const detailBody=append(el('div'),factList(fields));
      if (raw.error || raw.validations?.length || raw.routing || raw.checkpoint || raw.execution_strategy) {
        detailBody.append(el('pre',JSON.stringify(raw,null,2)));
      }
      center.append(details('Execution and validation details',detailBody));
      lane.append(append(el('article',null,'stage'),
        append(el('div',null,'stage-title'),el('span',String(index+1).padStart(2,'0'),'stage-index'),el('h3',label)),
        center,append(el('div',null,'actions'),job.packet_sha256?button('Inspect handoff',()=>inspect(job),'button subtle'):null)));
    }
    return lane;
  }
  function workflow() {
    const item=project();
    const intervention=(data.human_interventions||[]).map(row=>append(el('div',null,'warning'),
      el('strong',(stages[row.stage]||row.stage)+' · '+stateLabel(row.reason)),
      ...((row.diagnostics||[]).map(message=>el('p',message)))));
    const jobs=[...(data.jobs||[])];
    if (item && jobs.length && !jobs.some(job=>phaseKey(job.stage)==='qa_spec')) {
      const evidence=item.test_spec_freeze;
      const specification={stage:'native_sdlc/qa_spec',status:evidence?'Frozen':item.test_spec_sha256?'Bound':'Unreported',
        validations:evidence?[evidence]:[]};
      const position=jobs.findIndex(job=>phaseKey(job.stage)==='developer');
      jobs.splice(position<0?jobs.length:position,0,specification);
    }
    return [heading('workflow',link('Task controls','#queue')),
      append(el('div',null,'stack'),...intervention,item?.continuation ?
        panel('Checkpoint continuation',factList([['Source revision',item.continuation.parent_project],
          ['Reused stages',item.continuation.reused_stages?.join(', ')],['Resume stage',item.continuation.resume_stage]])):null,
        append(el('div',null,'panel'),stagePanel(jobs)))];
  }
  function artifacts() { return [heading('artifacts'),panel('Project handoffs',artifactList(data.jobs))]; }
  function verificationItems(receipts, pick) {
    if (!receipts?.length) return empty('No independent sandbox receipt is available.');
    return append(el('div',null,'stack'),...receipts.map(receipt=>append(el('article'),
      append(el('div',null,'actions'),badge(receipt.passed?'PASS':'FAIL',receipt.passed?'green':'red'),
        el('span','Sandbox exit '+num(receipt.exit_code),'muted small')),
      factList([['Reviewer',receipt.source_reviewed_by],['Evidence SHA-256',receipt.evidence_sha256]]),
      receipt.log_preview?details('Sandbox log',el('pre',receipt.log_preview)):null,
      receipt.passed && pick?button('Use passing receipt',()=>pick(receipt.evidence_sha256),'button subtle'):null)));
  }
  function quality() {
    const item=project();
    const developer=roleJob('developer');
    const spec=(data.jobs||[]).find(job=>phaseKey(job.stage)==='qa_spec');
    const findings=['qa','security'].map(role=>[role,roleJob(role)]);
    return [heading('quality'),append(el('div',null,'stack'),
      panel('Independent acceptance specification',item?factList([['Bound SHA-256',item.test_spec_sha256||'Pending'],
        ['Origin',item.test_spec_origin],['Freeze status',item.test_spec_freeze?'Frozen':'Unknown']]):empty('Select a project.'),
        spec?.packet_sha256?button('Review specification',()=>inspect(spec),'button subtle'):null),
      panel('Sandbox test results',verificationItems(developer?.verifications),
        developer?.packet_sha256?button('Open tested candidate',()=>inspect(developer),'button subtle'):null),
      ...findings.map(([id,job])=>panel(stages[id],job?append(el('div'),badge(jobStatus(job),tone(jobStatus(job))),
        job.latest_validation?details('Full validation record',el('pre',JSON.stringify(job.latest_validation,null,2))):null):
        empty('No recorded outcome.'),
        job?.packet_sha256?button('Review evidence',()=>inspect(job),'button subtle'):null)))];
  }

  async function inspect(job) {
    const query={project:selected,role:phaseKey(job.stage),sha256:job.packet_sha256};
    const title=(stages[query.role]||query.role)+' handoff';
    const packet=await api.artifact(query);
    const picker=el('div');
    const blocks=[badge(jobStatus(job),tone(jobStatus(job))),el('p',query.sha256,'mono muted'),
      el('p',packet.summary||'No summary reported.')];
    const names=Object.keys(packet.files||{}).filter(name=>!name.endsWith('.zip'));
    if (names.length) {
      const fieldset=select(names,'','Choose a generated file');
      fieldset.setAttribute('aria-label','Generated file');
      const code=el('pre');code.hidden=true;
      fieldset.onchange=()=>execute(async()=>{
        const name=fieldset.value;code.hidden=!name;
        if (name) {
          code.textContent='Loading…';
          const value=await api.file({...query,name});
          if (fieldset.value===name) code.textContent=value;
        }
      });
      blocks.push(append(el('div',null,'stack'),fieldset,code));
    }
    if (query.role==='developer') {
      const extras=await Promise.allSettled([api.diff(query),api.verifications({project:query.project,sha256:query.sha256})]);
      if (extras[0].status==='fulfilled') {
        const changes=extras[0].value.changes;
        blocks.push(details('Changes against intake',changes?.length ?
          append(el('div',null,'stack'),...changes.map(change=>el('pre',change.diff))) : empty('No reported changes.')));
      } else blocks.push(empty('Source diff unavailable.'));
      const tests=extras[1].status==='fulfilled'?extras[1].value.verifications:job.verifications;
      blocks.push(verificationItems(tests,job.accepted===0 ? value=>{
        const evidence=picker.querySelector('[name="evidence_sha256"]');
        if (evidence) evidence.value=value;
      }:null));
    }
    if (job.validations?.length) blocks.push(details('Full policy validation and cross-review',
      el('pre',JSON.stringify(job.validations,null,2))));
    blocks.push(details('Artifact manifest',el('pre',JSON.stringify(packet,null,2))));
    if (job.accepted===0) {
      const fields=[input('Declared reviewer','reviewer',{required:true,maxLength:100})];
      if (query.role==='developer') fields.push(input('Passing evidence SHA-256','evidence_sha256',{required:true,pattern:'[a-f0-9]{64}'}));
      picker.append(form(fields,'Approve exact SHA-256',async values=>{
        await mutate('/api/approve',{...query,...values},'Artifact approval recorded');
        $('dialog').close();await refresh(true);
      }));
      blocks.push(picker);
    }
    if (['developer','devops','documentation','release'].includes(query.role) &&
        (query.role==='release'||Object.keys(packet.files||{}).length)) {
      blocks.push(button('Download deliverable',async()=>{
        const {blob,name}=await api.download(query);
        const url=URL.createObjectURL(blob);
        const a=el('a');a.href=url;a.download=name;a.click();
        setTimeout(()=>URL.revokeObjectURL(url),1000);
      }));
    }
    openDialog(title,...blocks);
  }

  const graphColors=['#72dbb8','#7fcff2','#c4afff','#edbc84','#72dbb8','#7fcff2','#aabbd7','#aabbd7'];
  function chart(label,value,subtitle,series,color,ceiling) {
    const graph=el('canvas');graph.width=350;graph.height=76;
    graph.setAttribute('role','img');
    graph.setAttribute('aria-label',series.length>1?label+' chart of recent samples':label+' history unavailable');
    const ctx=graph.getContext('2d');
    const dark=document.documentElement.dataset.theme!=='light';
    ctx.strokeStyle=dark?'#273750':'#c6d4e3';ctx.lineWidth=1;
    for (const y of [17,40,63]) {ctx.beginPath();ctx.moveTo(0,y+.5);ctx.lineTo(graph.width,y+.5);ctx.stroke();}
    if (series.length>1) {
      const max=ceiling||Math.max(1,...series.filter(Number.isFinite))*1.13;
      ctx.beginPath();ctx.lineWidth=2;ctx.strokeStyle=dark?color:'#147b79';
      let connected=false;
      for (const [i,sample] of series.entries()) {
        if (!Number.isFinite(sample)) {connected=false;continue;}
        const x=3+i*(graph.width-6)/(series.length-1),y=65-Math.min(1,Math.max(0,sample/max))*54;
        if (connected) ctx.lineTo(x,y);
        else {ctx.moveTo(x,y);connected=true;}
      }
      ctx.stroke();
    }
    return append(el('section',null,'panel chart'),el('h2',label),el('p',value,'chart-value'),
      el('p',subtitle,'muted small'),graph);
  }
  function toStats(resources, scope=data) {
    const gpu=resources.gpus?.[0];
    const used=Number.isFinite(resources.ram_total_bytes)&&Number.isFinite(resources.ram_available_bytes) ?
      resources.ram_total_bytes-resources.ram_available_bytes : null;
    const active=scope.active_summary;
    const turns=resources.model_requests ?? active?.model_requests;
    const running=resources.active_jobs ?? (active&&active.office_state!=='unknown'?1:null);
    return [resources.cpu_percent,used==null?null:used/2**30,gpu?.percent,
      Number.isFinite(gpu?.used_bytes)?gpu.used_bytes/2**30:null,
      Number.isFinite(resources.disk_free_bytes)?resources.disk_free_bytes/2**30:null,
      turns,running,resources.output_tokens_per_second];
  }
  function monitor() {
    const res=data.resources||{}, gpu=res.gpus?.[0], stats=toStats(res);
    const diskWarning=Number.isFinite(stats[4])&&stats[4]<15;
    const values=[pct(stats[0]),stats[1]==null?'Unknown':stats[1].toFixed(2)+' GiB',pct(stats[2]),gib(gpu?.used_bytes),
      gib(res.disk_free_bytes),num(res.model_requests),num(res.active_jobs),Number.isFinite(stats[7])?stats[7]+' tok/s':'Unknown'];
    const subtitles=['Host compute activity',gib(res.ram_total_bytes)+' installed',
      gpu?.name||'Compute utilization',gpu?.total_bytes?gib(gpu.total_bytes)+' capacity · '+pct(gpu.used_bytes/gpu.total_bytes*100)+' occupied':'Memory occupancy',
      '15 GiB minimum reserve','Ollama chat requests','Concurrent controller work','Observed output rate'];
    const labels=['CPU','RAM used','GPU compute','VRAM allocated','Free disk','Model requests','Active jobs','Inference throughput'];
    const max=[100,res.ram_total_bytes/2**30,100,gpu?.total_bytes/2**30,null,null,null,null];
    const series=preview ? data.sampleSeries||[] : labels.map((_,i)=>resourceSamples.map(sample=>sample.values[i]));
    const seriesText=preview?'Charts show synthetic samples':'Charts build from samples received during this browser session.';
    return [heading('monitor'),append(el('div',null,'stack'),
      diskWarning?el('p','Internal storage is below the 15 GiB reserve.','warning'):null,
      panel('Runtime telemetry',factList([['Resident models',Array.isArray(res.resident_models)?
        res.resident_models.map(modelLabel).join(', ')||'None':'Unknown'],
        ['Sample source',preview?'Mock data':res.telemetry_source?stateLabel(res.telemetry_source):'Unknown'],
        ['Last sample',preview?'Illustrative':timeLabel(res.sampled_at)]])),
      el('p',seriesText,'muted small'),
      append(el('div',null,'chart-grid'),...labels.map((name,i)=>chart(name,values[i],subtitles[i],series[i]||[],graphColors[i],max[i]))) )];
  }

  function configForms(item) {
    if (!item) return empty('Select a project to configure model routing or continue a verified revision.');
    const who=()=>input('Declared operator','reviewer',{required:true,maxLength:100});
    const policy=form([field('Execution mode',select([['autonomous','Autonomous'],['supervised','Supervised']],item.execution_mode),'execution_mode'),who()],
      'Apply mode',async values=>{
        await mutate('/api/execution-mode',{project:item.project,...values},'Execution mode applied');await refresh(true);
      });
    const roleOptions=Object.entries(roles).filter(([id])=>id!=='main'||item.orchestration_mode==='llm_assisted')
      .map(([id,[name]])=>[id,name]);
    const models=form([field('Role',select(roleOptions),'role'),modelSelect('Installed model','model',item.model),who()],
      'Set role model',async values=>{
        await mutate('/api/role-model',{project:item.project,...values},'Role model recorded');await refresh(true);
      });
    const test=form([area('Independent Python unittest specification','test_spec',{required:true,maxLength:32768}),who()],
      'Bind test specification',async values=>{
        await mutate('/api/test-spec',{project:item.project,...values},'Test specification bound');await refresh(true);
      });
    const revision=form([input('New project ID','new_project',{required:true,pattern:'[a-z0-9][a-z0-9\\-]{0,45}'}),
      modelSelect('Default model','model',item.model),who()], 'Create continuation',async values=>{
        await mutate('/api/continue',{project:item.project,...values,submit:false},'Continuation created');
        await chooseProject(values.new_project,'workflow');
      });
    const assignments=Object.entries(data.role_models||{}).map(([role,value])=>[roles[role]?.[0]||role,modelLabel(typeof value==='string'?value:value?.model)]);
    return append(el('div',null,'stack'),factList([['Project',item.title],['Execution',stateLabel(item.execution_mode)],
      ['Orchestration',stateLabel(item.orchestration_mode)],['Source editing','Reviewed snapshot proposals'],
      ['Independent spec SHA-256',item.test_spec_sha256||'Pending']]),
      details('Execution policy',policy),details('Per-role model routing',append(el('div'),factList(assignments),models)),
      details('Independent acceptance override',test),details('Continue from a verified checkpoint',revision));
  }
  function settings() {
    const description=preview ? 'This isolated preview uses mock data. Changes reset on reload.' :
      api?'Connected to the same-origin loopback API. Access is held in memory for this tab.':'Enter the local access key to connect.';
    const actions=append(el('div',null,'actions'),button('Toggle theme',toggleTheme),
      !preview&&api?button('Lock Studio',()=>{api=null;data={};statusCache.clear();resourceSamples=[];selected='';render(true);}):null);
    return [heading('settings'),append(el('div',null,'stack'),panel('Studio preferences',
      append(el('div',null,'stack'),el('p',description,'muted'),actions)),panel('Project configuration',configForms(project())))];
  }
  function locked() {
    const editor=form([input('Local access key','key',{type:'password',required:true,autocomplete:'off'})],
      'Unlock Studio',async values=>{
        const adapter=new LocalAdapter(values.key);
        const result=await adapter.overview('');
        api=adapter;
        data=result;selected=result.projects?.[0]?.project||'';
        await refresh(true);
      });
    return [heading(page()),panel('Connect to the local platform',editor)];
  }

  const screens={overview,projects:projectScreen,office,agents,queue,workflow,artifacts,quality,
    logs:()=>[heading('logs'),panel('Recent controller events',timeline(data.events,true))],monitor,settings};
  function drawHeader(id) {
    $('crumb').textContent=nav.find(entry=>entry[0]===id)[1];
    for (const item of $('nav').querySelectorAll('a')) {
      if (item.hash==='#'+id) item.setAttribute('aria-current','page');
      else item.removeAttribute('aria-current');
    }
    const picker=$('project-picker');
    if (document.activeElement!==picker) {
      const opts=select((data.projects||[]).map(item=>[item.project,item.title]),selected,'Select project');
      picker.replaceChildren(...opts.childNodes);picker.value=selected;
    }
    const mark=$('source-badge');
    mark.className='badge '+(preview?'amber':api?'green':'cyan');
    mark.replaceChildren(el('i'),el('span',preview?'MOCK DATA':api?'LOCAL SESSION':'LOCAL LOCKED'));
    $('side-mode').textContent=preview?'Design preview':project()?stateLabel(project().execution_mode):'Loopback only';
  }
  function render(force=false) {
    const id=page();
    drawHeader(id);
    if (!force && currentPage===id && (id==='office' || view.contains(document.activeElement) ||
        view.querySelector('details[open]') || document.fullscreenElement)) {
      synchronizeOffice();return;
    }
    if (floor) floor.destroy();
    floor=null;
    view.replaceChildren(...(api?screens[id]():locked()));
    currentPage=id;
    synchronizeOffice();
  }
  async function chooseProject(id,next) {
    selected=id;
    if (next && page()!==next) location.hash=next;
    await refresh(true);
  }
  async function refresh(force=false) {
    if (!api) {render(force);return;}
    if (fetching) {retryRefresh=true;return;}
    fetching=true;
    const wanted=selected;
    const adapter=api;
    try {
      const snapshot=await adapter.overview(wanted);
      if (adapter!==api || wanted!==selected) return;
      data=snapshot;
      if (selected) statusCache.set(selected,snapshot.jobs||[]);
      const res=snapshot.resources;
      if (res?.sampled_at && resourceSamples.at(-1)?.at!==res.sampled_at) {
        resourceSamples.push({at:res.sampled_at,values:toStats(res,snapshot)});
        if (resourceSamples.length>40) resourceSamples.shift();
      }
      render(force);
    } catch (error) {
      if (!preview && api===adapter) {
        data={...data,actors:[],active_summary:null,resources:{}};
        render();
      }
      throw error;
    } finally {
      fetching=false;
      if (retryRefresh) {retryRefresh=false;execute(()=>refresh(true));}
    }
  }
  function toggleTheme() {
    const root=document.documentElement;
    root.dataset.theme=root.dataset.theme==='light'?'dark':'light';
    localStorage.setItem('asrlab-studio-theme',root.dataset.theme);
    if (currentPage==='monitor') render(true);
  }
  if (localStorage.getItem('asrlab-studio-theme')==='light') document.documentElement.dataset.theme='light';
  for (const [index,[id,label,icon]] of nav.entries()) {
    if ([4,9].includes(index)) $('nav').append(el('span',null,'nav-divider'));
    const target=el('a');target.href='#'+id;target.title=label;
    target.setAttribute('aria-label',label);
    $('nav').append(append(target,el('span',icon,'nav-icon'),el('span',label,'nav-label')));
  }
  $('theme').onclick=toggleTheme;
  $('toggle-sidebar').onclick=()=>{
    const shell=$('shell'),mobile=matchMedia('(max-width:620px)').matches;
    shell.classList.toggle(mobile?'mobile-open':'collapsed');
    $('toggle-sidebar').setAttribute('aria-expanded',String(mobile?shell.classList.contains('mobile-open'):
      !shell.classList.contains('collapsed')));
  };
  $('project-picker').onchange=event=>execute(()=>chooseProject(event.target.value));
  addEventListener('hashchange',()=>{
    $('shell').classList.remove('mobile-open');
    render(true);
    view.focus({preventScroll:true});
    scrollTo(0,0);
  });
  addEventListener('keydown',event=>{
    if (event.key!=='Escape' || $('dialog').open) return;
    const expanded=view.querySelector('.office-panel.expanded');
    if (expanded) {
      expanded.classList.remove('expanded');
      expanded.querySelector('[data-fullscreen]').setAttribute('aria-pressed','false');
    }
  });
  render();
  execute(()=>refresh(true));
  if (!preview) setInterval(()=>execute(()=>refresh()),2500);
})();
