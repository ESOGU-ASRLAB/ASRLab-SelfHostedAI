'use strict';
(() => {
  const roles = {
    main: ['Orchestrator', 'ORC', '#65e7c1', 'Coordinates stage order, checkpoint handoffs and approval boundaries.'],
    requirements: ['Requirements Engineer', 'REQ', '#8ec9ff', 'Turns the brief into testable requirements and acceptance criteria.'],
    architect: ['Software Architect', 'ARC', '#baadff', 'Designs the system against the approved requirements.'],
    developer: ['Developer', 'DEV', '#71e6b6', 'Produces candidate source for independent verification.'],
    qa: ['QA Engineer', 'QA', '#f6cf7c', 'Freezes independent acceptance criteria and evaluates test evidence.'],
    security: ['Security Reviewer', 'SEC', '#ff9f9f', 'Reviews local artifacts and records defensive findings.'],
    devops: ['DevOps Engineer', 'OPS', '#68d8eb', 'Verifies packaging and prepares a local delivery candidate.'],
    documentation: ['Technical Writer', 'DOC', '#e9a9e1', 'Documents setup, behavior and verified limitations.']
  };
  const stages = {
    main:'Orchestrator', requirements:'Requirements', architect:'Architecture',
    qa_spec:'QA acceptance specification', developer:'Development', qa:'Quality assurance',
    security:'Security review', devops:'Offline packaging', documentation:'Documentation', release:'Local release candidate'
  };
  const models = ['nemotron-3.5-lightning:30b-a3b-q4_K_M', 'qwen2.5-coder:7b', 'qwen2.5-coder:14b'];
  const phaseKey = stage => stage?.split('/').pop() || '';
  const modelLabel = value => ({
    [models[0]]: 'Nemotron 3.5 · 30B', [models[1]]: 'Qwen 2.5 Coder · 7B', [models[2]]: 'Qwen 2.5 Coder · 14B'
  })[value] || value || 'Unknown';
  const activeStates = new Set(['planning','reading','coding','testing','reviewing','packaging','documenting','executing']);
  const stateLabel = value => ({SUCCEEDED:'Completed', RUNNING:'Running', READY:'Queued', BLOCKED:'Blocked',
    FAILED:'Failed', INTERRUPTED:'Interrupted', RECONCILIATION_REQUIRED:'Needs reconciliation',
    waiting_for_approval:'Awaiting approval', unknown:'Unknown'})[value] ||
    (value ? value[0].toUpperCase() + value.slice(1).replaceAll('_',' ').toLowerCase() : 'Unknown');
  const sampleProjects = [
    {project:'atlas-docs', title:'Atlas Documentation Index', execution_mode:'autonomous', orchestration_mode:'deterministic',
      control:'ACTIVE', submitted:1, model:models[0], demoState:'Running', description:'Local document index and command-line search.'},
    {project:'beacon-export', title:'Beacon Metrics Export', execution_mode:'autonomous', orchestration_mode:'deterministic',
      control:'ACTIVE', submitted:1, model:models[1], demoState:'Completed', description:'Offline CSV export and checksum manifest.'},
    {project:'quartz-archive', title:'Quartz Archive Utility', execution_mode:'supervised', orchestration_mode:'deterministic',
      control:'PAUSED', submitted:1, model:models[0], demoState:'Needs attention', description:'Path normalization requires an independent review.'},
    {project:'linefeed-check', title:'Linefeed Validator', execution_mode:'autonomous', orchestration_mode:'deterministic',
      control:'ACTIVE', submitted:1, model:models[1], demoState:'Failed', description:'Acceptance rejected the last parsing candidate.'},
    {project:'prism-notes', title:'Prism Notes Converter', execution_mode:'autonomous', orchestration_mode:'deterministic',
      control:'ACTIVE', submitted:1, model:models[0], demoState:'Queued', description:'Convert local notes into a consistent Markdown archive.'}
  ];
  const seal = n => n.toString(16).repeat(64).slice(0,64);
  const source = 'def normalize_label(value):\n    return " ".join(value.split()).casefold()\n';
  const sampleTime = '2026-12-04T09:14:00Z';
  const sandboxLog = 'test_empty_input ... ok\ntest_normalized_labels ... ok\ntest_duplicate_documents ... ok\n\nRan 3 tests\n\nOK';
  const testReceipt = {passed:true, exit_code:0, source_reviewed_by:'Sample QA operator', evidence_sha256:seal(14), log_preview:sandboxLog};
  const policy = {decision:'POLICY_VALIDATED', diagnostics:['Fixture digest verified.', 'Offline sandbox completed with exit code 0.'],
    checks:{source_integrity:'PASS', sandbox:'PASS'}, at:sampleTime};
  const imports = [{folder:'sample-repository', files:['README.md','src/indexer.py']}];
  const gib = 2 ** 30;
  const samples = [
    [14, 27, 22, 33, 20, 23, 44, 37, 32, 50, 43, 42],
    [11, 11.1, 11.3, 11.6, 11.5, 11.8, 11.9, 12, 12.2, 12.4, 12.3, 12.4],
    [28, 42, 32, 59, 43, 65, 41, 62, 78, 58, 73, 68],
    [5.7, 6.1, 6.1, 6.1, 6.3, 6.3, 6.4, 6.4, 6.4, 6.4, 6.4, 6.4],
    [17.6,17.6,17.6,17.5,17.5,17.4,17.4,17.4,17.4,17.4,17.4,17.4]
  ];

  function mockJobs(project) {
    if (!project) return [];
    return Object.keys(stages).map((role, n) => {
      let status = 'BLOCKED';
      let accepted = null;
      if (project.demoState === 'Running') {
        status = n < 4 ? 'SUCCEEDED' : n === 4 ? 'RUNNING' : 'BLOCKED';
      } else if (project.demoState === 'Completed') {
        status = 'SUCCEEDED';
      } else if (project.demoState === 'Failed') {
        status = n < 4 ? 'SUCCEEDED' : n === 4 ? 'FAILED' : 'BLOCKED';
      } else if (project.demoState === 'Needs attention') {
        status = n < 5 ? 'SUCCEEDED' : 'BLOCKED';
        if (n === 4) accepted = 0;
      } else if (project.submitted && n === 0) status = 'READY';
      if (status === 'SUCCEEDED' && accepted === null) accepted = 1;
      const hasPacket = accepted !== null;
      return {stage:'native_sdlc/' + role,status,accepted, packet_sha256:hasPacket ? seal(n+1):null,
        attempts:hasPacket || status === 'RUNNING' ? 1 : status === 'FAILED' ? 2 : 0,
        repair_attempts:status === 'FAILED' ? 1:0, model_requests:status === 'RUNNING' ? 4 : null,
        agent_turns:status === 'RUNNING' ? 1 : null, controller_driven:role === 'main' && project.orchestration_mode === 'deterministic',
        approval_source:accepted === 1 ? 'POLICY_VALIDATED' : null,
        latest_validation:accepted === 1 ? policy : null, validations:accepted === 1 ? [policy] : [],
        verifications:role === 'developer' && hasPacket ? [testReceipt] : [],
        last_error:status === 'FAILED' ? 'Candidate failed the sample regression on a blank input.' : null};
    });
  }

  class PreviewAdapter {
    constructor() {
      this.projects = structuredClone(sampleProjects);
      this.roleModels = {};
      this.approved = new Set();
    }
    async overview(id) {
      const project = this.projects.find(item => item.project === id);
      const jobs = mockJobs(project);
      for (const job of jobs) {
        if (this.approved.has(project?.project + job.stage)) job.accepted = 1;
      }
      const active = this.projects.find(item => item.demoState === 'Running' && item.control === 'ACTIVE');
      const actors = Object.entries(roles).map(([id, [name]]) => {
        const working = id === 'developer' && active && (!project || active.project === project.project);
        return {agentId:id,name,office_state:working ? 'coding' : id === 'qa' && project?.demoState === 'Needs attention' ? 'waiting_for_approval' : 'idle',
          controller_driven:id === 'main' && (project?.orchestration_mode ?? 'deterministic') === 'deterministic',
          detail:working ? 'Editing the index normalization module' : id === 'main' ? 'Controller-driven orchestration' : 'Available',
          model:id === 'main' ? null : this.roleModels[project?.project]?.[id] || project?.model || models[0],
          project_title:working ? active.title : project?.title, project:working ? active.project : project?.project,
          stage:id, elapsed_seconds:working ? 126:null, agent_turns:working ? 1:null,
          model_requests:working ? 4:null, tool_activity:working ? 'read':null, request_active:Boolean(working)};
      });
      return {
        projects:this.projects, jobs, actors, models, imports, role_models:this.roleModels[project?.project] || {},
        active_summary:actors.find(actor => activeStates.has(actor.office_state)),
        execution_modes:['autonomous','supervised'], orchestration_modes:['deterministic','llm_assisted'],
        human_interventions:jobs.filter(job => job.accepted === 0).map(job => ({stage:phaseKey(job.stage),
          reason:'human_review_gate', diagnostics:['Review the candidate and independent receipt.']})),
        events:project?.submitted ? [
          {seq:3,at:sampleTime,action:project.demoState === 'Failed' ? 'FAILED' : 'POLICY_VALIDATED',stage:'native_sdlc/qa_spec',detail:'Acceptance fixture checked and recorded.'},
          {seq:2,at:'2026-12-04T09:12:36Z',action:'CHECKPOINT_SAVED',stage:'native_sdlc/architect',detail:'Architecture handoff bound to the intake digest.'},
          {seq:1,at:'2026-12-04T09:11:10Z',action:'SUBMIT',stage:'native_sdlc/main',detail:'Sample project queued.'}
        ] : [],
        resources:{sampled_at:0,cpu_percent:42,ram_total_bytes:32*gib,ram_available_bytes:19.6*gib,
          gpus:[{name:'Sample GPU',percent:68,used_bytes:6.4*gib,total_bytes:8*gib}],
          disk_free_bytes:17.4*gib,disk_total_bytes:100*gib,disk_reserve_bytes:15*gib,
          resident_models:active ? [active.model] : [], active_jobs:active ? 1:0, model_requests:active ? 4:0,
          output_tokens_per_second:active ? 48.2:null, telemetry_source:'mock', services:{dashboard:'healthy',worker:'healthy',ollama:'healthy',sandbox:'healthy'}},
        sampleSeries:samples
      };
    }
    async mutate(path, data) {
      const item = this.projects.find(row => row.project === data.project);
      if (path === '/api/intake') {
        if (item) throw Error('That project ID is already in use.');
        this.projects.unshift({...data, control:'ACTIVE',submitted:0,demoState:'Draft',description:data.brief});
      } else if (!item) throw Error('Select a project first.');
      else if (path === '/api/control') {
        if (data.action === 'submit') {
          item.submitted = 1; item.demoState = 'Queued';
          item.sampleTask = data.task;
        }
        if (data.action === 'pause') item.control = 'PAUSED';
        if (data.action === 'resume') item.control = 'ACTIVE';
        if (data.action === 'cancel') item.control = 'CANCELLED';
      } else if (path === '/api/execution-mode') item.execution_mode = data.execution_mode;
      else if (path === '/api/role-model') (this.roleModels[data.project] ||= {})[data.role] = data.model;
      else if (path === '/api/test-spec') item.test_spec_sha256 = seal(12);
      else if (path === '/api/approve') this.approved.add(data.project + 'native_sdlc/' + data.role);
      else if (path === '/api/continue') {
        if (this.projects.some(row => row.project === data.new_project)) throw Error('That revision ID is already in use.');
        this.projects.unshift({...item,project:data.new_project,title:item.title + ' · continuation',
          model:data.model || item.model,control:'ACTIVE',submitted:0,demoState:'Draft',
          continuation:{parent_project:item.project,reused_stages:['requirements','architect'],resume_stage:'developer'}});
      } else throw Error('Unsupported preview action.');
      return {ok:true};
    }
    async artifact(query) {
      const files = query.role === 'developer' ? {'src/indexer.py':{bytes:source.length,sha256:seal(7)}} :
        ['devops','release'].includes(query.role) ? {'candidate.zip':{bytes:0,sha256:seal(8)}} :
        query.role === 'documentation' ? {'README.md':{bytes:54,sha256:seal(6)}} : {};
      return {...query,summary:query.role === 'security' ? 'Sample defensive review: no open findings in this fixture.' :
        'Synthetic handoff for design review. SHA-256 values and execution results are examples.',files};
    }
    async diff() {
      return {changes:[{file:'src/indexer.py',status:'added',diff:'+ ' + source.trim().replaceAll('\n','\n+ ')}]};
    }
    async verifications() { return {verifications:[testReceipt]}; }
    async file(query) { return query.name.endsWith('.py') ? source : '# Demo document\n\nSynthetic Studio preview artifact.\n'; }
    async download(query) {
      return {blob:new Blob(['Synthetic preview only\nRole: ' + query.role], {type:'text/plain'}),name:'mock-deliverable.txt'};
    }
  }

  class LocalAdapter {
    #key;
    constructor(key) { this.#key = key; }
    async request(path, body) {
      const options = {cache:'no-store', redirect:'error', mode:'same-origin', credentials:'omit',
        headers:{Authorization:'Bearer ' + this.#key}};
      if (body) {
        options.method = 'POST';
        options.headers['Content-Type'] = 'application/json';
        options.body = JSON.stringify(body);
      }
      const response = await fetch(path, options);
      if (!response.ok) {
        const info = await response.json().catch(() => ({}));
        throw Error(info.error || 'Local API returned HTTP ' + response.status);
      }
      return response;
    }
    async overview(project) { return (await this.request('/api/overview?' + new URLSearchParams({project}))).json(); }
    async mutate(path, data) { return (await this.request(path, data)).json(); }
    async artifact(query) { return (await this.request('/api/artifact?' + new URLSearchParams(query))).json(); }
    async diff(query) { return (await this.request('/api/diff?' + new URLSearchParams(query))).json(); }
    async verifications(query) { return (await this.request('/api/verifications?' + new URLSearchParams(query))).json(); }
    async file(query) { return (await this.request('/api/file?' + new URLSearchParams(query))).text(); }
    async download(query) {
      const response = await this.request('/api/package?' + new URLSearchParams(query));
      const name = response.headers.get('Content-Disposition')?.match(/filename=([a-zA-Z0-9_.-]+\.zip)/)?.[1] || 'deliverable.zip';
      return {blob:await response.blob(),name};
    }
  }

  window.StudioApi = {roles,stages,phaseKey,activeStates,modelLabel,stateLabel,PreviewAdapter,LocalAdapter};
})();

'use strict';
(() => {
  const {roles, activeStates, stateLabel} = StudioApi;
  const {width:W, height:H} = LAYOUT.game;
  const palette = {
    teal:['#18363f','#264e53','#5ab6a7'], blue:['#1c3047','#304a63','#6e9bc8'],
    violet:['#282b48','#414362','#a287c6'], green:['#203c37','#31544a','#89bd83'],
    gold:['#3b3534','#554844','#c4a772'], rose:['#362c42','#503b56','#d49daf']
  };
  const rooms = [
    {id:'main',label:'CONTROL DESK',x:47,y:61,w:250,h:220,hue:'teal',kind:'control'},
    {id:'requirements',label:'PLANNING ROOM',x:309,y:61,w:243,h:220,hue:'blue',kind:'board'},
    {id:'architect',label:'ARCHITECTURE',x:564,y:61,w:276,h:220,hue:'violet',kind:'architecture'},
    {id:'devops',label:'SERVER ROOM',x:852,y:61,w:382,h:220,hue:'teal',kind:'server'},
    {id:'developer',label:'DEVELOPMENT',x:47,y:363,w:268,h:233,hue:'green',kind:'develop'},
    {id:'qa',label:'QA TEST LAB',x:327,y:363,w:235,h:233,hue:'gold',kind:'qa'},
    {id:'security',label:'SECURITY REVIEW',x:574,y:363,w:224,h:233,hue:'violet',kind:'secure'},
    {id:'documentation',label:'DOCUMENTATION',x:810,y:363,w:205,h:233,hue:'rose',kind:'docs'},
    {id:'intervention',label:'HUMAN REVIEW',x:1027,y:363,w:207,h:233,hue:'gold',kind:'approval'},
    {id:'meeting',label:'MEETING',x:47,y:611,w:443,h:83,hue:'blue',kind:'meeting'},
    {id:'break',label:'LOUNGE',x:503,y:611,w:731,h:83,hue:'green',kind:'lounge'}
  ];
  const stations = new Map(rooms.map(room => [room.id,room]));
  const tones = {waiting_for_approval:'#ffd18a',failed:'#ff9199',paused:'#a4bdf7',unknown:'#8996a9'};
  const skins = ['#e0ac82','#c68965','#8b594b','#edbf91','#c28b66','#a37362','#f1ba9b','#b17b61'];
  const names = {main:'Orchestrator',requirements:'Requirements',architect:'Architect',developer:'Developer',
    qa:'QA Engineer',security:'Security',devops:'DevOps',documentation:'Technical Writer'};

  function rect(ctx, x, y, w, h, color) {
    ctx.fillStyle = color;
    ctx.fillRect(Math.round(x),Math.round(y),w,h);
  }

  function text(ctx, value, x, y, color, size = 14, align = 'left') {
    ctx.fillStyle = color;
    ctx.font = 'bold ' + size + 'px monospace';
    ctx.textAlign = align;
    ctx.fillText(value,Math.round(x),Math.round(y));
  }

  function cabinet(ctx,x,y,w,h,front,top) {
    rect(ctx,x+8,y+10,w+4,h+3,'#080e188c');
    rect(ctx,x,y,w,h,front);
    rect(ctx,x,y,w,8,top);
    rect(ctx,x+w-7,y+8,7,h-8,'#101b2a');
    rect(ctx,x+4,y+8,2,h-8,'#ffffff13');
  }

  function desk(ctx,x,y,w=105) {
    rect(ctx,x+7,y+10,w,22,'#080e1887');
    rect(ctx,x+5,y+10,7,23,'#172234');
    rect(ctx,x+w-13,y+10,7,23,'#172234');
    rect(ctx,x,y,w,11,'#a77b58');
    rect(ctx,x,y+9,w,7,'#6c543f');
    rect(ctx,x+2,y,w-4,2,'#c6a079');
  }

  function monitor(ctx,x,y,color,wide=37) {
    rect(ctx,x+14,y+19,9,7,'#1c2d3f');
    rect(ctx,x-2,y-1,wide+4,21,'#121c2b');
    rect(ctx,x,y+1,wide,16,'#244051');
    rect(ctx,x+3,y+4,wide-6,2,color);
    rect(ctx,x+3,y+8,wide*.44,2,'#8ba8ba');
    rect(ctx,x+3,y+12,wide*.63,2,'#447281');
  }

  function chair(ctx,x,y,color) {
    rect(ctx,x,y,23,18,'#111c2b');
    rect(ctx,x+3,y+2,17,13,color);
    rect(ctx,x+8,y+16,7,9,'#17273b');
    rect(ctx,x+4,y+22,15,3,'#17273b');
  }

  function plant(ctx,x,y) {
    rect(ctx,x+6,y+22,14,13,'#643c39');
    rect(ctx,x+4,y+21,18,4,'#96594b');
    rect(ctx,x+12,y+6,4,16,'#326f5e');
    rect(ctx,x+5,y+1,9,12,'#56a67f');
    rect(ctx,x+15,y+4,8,12,'#73b28b');
    rect(ctx,x,y+9,9,9,'#367a69');
  }

  function windowPane(ctx,x,y,w=132) {
    rect(ctx,x,y,w,32,'#112538'); rect(ctx,x+3,y+3,w-6,24,'#2b4b67');
    for (let i=0; i<5; i++) {
      const left = x + 7 + i * (w-13) / 5;
      rect(ctx,left,y+16-(i%3)*4,(w-13)/5-3,11+(i%3)*4,'#1a384e');
      rect(ctx,left+2,y+18-(i%3)*4,2,2,'#d2b881');
    }
    rect(ctx,x+w/2-1,y+2,3,25,'#172a3a'); rect(ctx,x,y+27,w,4,'#86abbb');
  }

  function rack(ctx,x,y) {
    cabinet(ctx,x,y,50,67,'#172438','#35526d');
    for (let unit=0;unit<4;unit++) {
      rect(ctx,x+5,y+12+unit*12,37,8,'#294455');
      rect(ctx,x+8,y+15+unit*12,4,2,unit%2?'#6bbaad':'#a9955d');
      rect(ctx,x+18,y+15+unit*12,17,2,'#456171');
    }
  }

  function board(ctx,x,y,color,w=93) {
    rect(ctx,x,y,w,38,'#9fbbbd'); rect(ctx,x+3,y+3,w-6,28,'#d1d7ca');
    rect(ctx,x+9,y+9,w*.38,3,color); rect(ctx,x+9,y+16,w*.64,2,'#84958e');
    rect(ctx,x+9,y+21,w*.53,2,'#84958e'); rect(ctx,x+5,y+34,w-10,3,'#718b92');
  }

  function shelves(ctx,x,y) {
    cabinet(ctx,x,y,49,55,'#4b3c39','#987155');
    const colors = ['#678b9c','#9e6a76','#bd9d62','#75a085','#8d7ca5'];
    for (let i=0;i<5;i++) {
      rect(ctx,x+5+i*7,y+11,5,16-i%3*2,colors[i]);
      rect(ctx,x+5+i*7,y+32,5,14+i%2,colors[4-i]);
    }
  }

  function furniture(ctx,room,accent) {
    const {x,y,w,kind} = room;
    const bench = (left,top,width,dual=false) => {
      desk(ctx,left,top,width);
      monitor(ctx,left+10,top-14,accent);
      if (dual) monitor(ctx,left+52,top-14,accent,34);
      chair(ctx,left+32,top+22,'#476077');
    };
    if (kind === 'meeting') {
      desk(ctx,x+85,y+33,225);
      for (const dx of [81,132,183,234,286]) chair(ctx,x+dx,y+51,'#416681');
      board(ctx,x+w-91,y+24,accent,76);
      return;
    }
    if (kind === 'lounge') {
      cabinet(ctx,x+63,y+36,110,26,'#355b5a','#59827c');
      rect(ctx,x+69,y+42,95,9,'#4f7c70');
      cabinet(ctx,x+213,y+44,55,13,'#685445','#987b60');
      desk(ctx,x+w-229,y+41,140);
      cabinet(ctx,x+w-182,y+20,24,23,'#2c3845','#8a9da3');
      rect(ctx,x+w-174,y+30,8,5,'#d8b17b');
      plant(ctx,x+w-40,y+27);
      return;
    }
    const wall = y+44;
    const station = y+110;
    if (kind === 'server') {
      for (let i=0;i<4;i++) rack(ctx,x+19+i*58,y+56);
      bench(x+258,station+14,100);
    } else {
      if (kind === 'board' || kind === 'architecture') board(ctx,x+22,wall,accent,kind==='board'?118:105);
      else if (kind === 'docs') shelves(ctx,x+131,wall+7);
      else if (kind === 'approval') board(ctx,x+104,wall,accent,82);
      else windowPane(ctx,x+18,wall,kind==='control'?156:119);
      if (kind === 'develop') bench(x+20,station+8,132,true);
      else bench(x+24,station+8,kind==='control'?142:105,kind==='control'||kind==='qa');
      if (['control','architecture','develop'].includes(kind)) {
        cabinet(ctx,x+w-76,station+18,42,39,'#2c4155','#506779');
        rect(ctx,x+w-70,station+28,24,2,accent);
        rect(ctx,x+w-70,station+40,24,2,'#7597a3');
      }
      if (kind === 'secure') {
        cabinet(ctx,x+w-72,station+13,35,48,'#363655','#545474');
        rect(ctx,x+w-64,station+27,16,15,'#222a43');
        rect(ctx,x+w-59,station+31,6,6,accent);
      }
      if (!['docs','approval','secure'].includes(kind)) plant(ctx,x+w-39,y+47);
    }
  }

  function roomBackdrop(ctx, room) {
    const {x,y,w,h,hue,label} = room;
    const [floor,wall,trim] = palette[hue];
    rect(ctx,x+4,y+9,w+2,h+5,'#050c17a0');
    rect(ctx,x,y,w,h,'#101b2b');
    rect(ctx,x+3,y+4,w-6,h-7,floor);
    ctx.save();
    ctx.beginPath();ctx.rect(x+3,y+31,w-6,h-35);ctx.clip();
    for (let k=0; k<h; k+=19) {
      for (let j=0;j<w;j+=33) rect(ctx,x+j+(k%2)*16,y+k+9,32,18,(j+k)%5===0?'#ffffff07':'#0915261c');
    }
    ctx.restore();
    rect(ctx,x+1,y+4,w-2,33,wall);
    rect(ctx,x+1,y+35,w-2,4,trim);
    rect(ctx,x+2,y+h-5,w-4,3,'#7194a323');
    text(ctx,label,x+12,y+24,'#d5e5e9',15);
    if (h > 120) {
      const door = Math.round(x+w*.64);
      const edge = y < 200 ? y+h-7 : y;
      rect(ctx,door,edge,42,7,'#172633');
      rect(ctx,door+4,edge+2,34,2,trim);
    }
    furniture(ctx,room,trim);
  }

  function targetFor(actor, index) {
    const room = stations.get(actor.agentId);
    if (actor.office_state === 'waiting_for_approval') {
      const gate=stations.get('intervention');
      return {x:gate.x+22+(index%4)*46,y:gate.y+168+Math.floor(index/4)*31,side:1};
    }
    if (actor.office_state === 'paused') {
      const lounge=stations.get('break');
      return {x:lounge.x+320+index*21,y:lounge.y+55,side:2};
    }
    if (actor.office_state === 'unknown') return {x:82+index*155,y:323,side:2};
    const working = activeStates.has(actor.office_state);
    if (!working && actor.office_state === 'idle') {
      return {x:room.x+room.w*.7,y:room.y+room.h-47,side:room.y<200?0:1};
    }
    return {x:room.x+(actor.agentId==='devops'?295:72),y:room.y+room.h-58,side:room.y<200?0:1};
  }

  class Floor {
    constructor(canvas, choose) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.background = document.createElement('canvas');
      this.background.width = W; this.background.height = H;
      canvas.width = W; canvas.height = H;
      this.actors = [];
      this.positions = new Map();
      this.selected = '';
      this.motion = matchMedia('(prefers-reduced-motion: reduce)');
      this.frame = 0;
      this.last = 0;
      this.onPick = event => {
        const box = canvas.getBoundingClientRect();
        const x = (event.clientX-box.left)*W/box.width, y = (event.clientY-box.top)*H/box.height;
        const hit = [...this.positions].reverse().find(([,pos]) => Math.abs(pos.x-x)<39 && Math.abs(pos.y-y)<34);
        if (hit) choose(hit[0]);
      };
      canvas.addEventListener('click',this.onPick);
      this.paintBackground();
      this.paint = this.paint.bind(this);
      this.request = requestAnimationFrame(this.paint);
    }
    destroy() {
      cancelAnimationFrame(this.request);
      this.canvas.removeEventListener('click',this.onPick);
    }
    paintBackground() {
      const ctx = this.background.getContext('2d');
      rect(ctx,0,0,W,H,'#080f1e');
      rect(ctx,27,38,W-54,H-50,'#111d2c');
      rect(ctx,33,44,W-66,H-61,'#1c2c3b');
      rect(ctx,30,286,W-60,69,'#203447');
      for (let x=41;x<W-40;x+=32) {
        rect(ctx,x,299,30,18,'#253c4c'); rect(ctx,x+12,320,30,18,'#24384a');
        if (x%3===0) rect(ctx,x,349,18,2,'#496979');
      }
      text(ctx,'ASRLAB  /  ENGINEERING LABORATORY',47,27,'#9db8cc',15);
      text(ctx,'LOCAL WORKSPACE',W-47,27,'#79c9ae',13,'right');
      const axis = LAYOUT.areas.door.x;
      rect(ctx,axis-42,292,84,3,'#4f7283');
      for (const room of rooms) roomBackdrop(ctx,room);
    }
    update(actors,selected) {
      this.selected = selected;
      this.actors = actors;
      for (const [index,actor] of actors.entries()) {
        if (!stations.has(actor.agentId)) continue;
        const target = targetFor(actor,index);
        const pos = this.positions.get(actor.agentId);
        if (!pos || this.motion.matches) this.positions.set(actor.agentId,{...target,target,path:[]});
        else if (pos.target.x !== target.x || pos.target.y !== target.y) {
          pos.path = Math.abs(pos.x-target.x) < 90 && pos.target.side === target.side ? [target] :
            [{x:pos.x,y:322},{x:target.x,y:322},target];
          pos.target = target;
        }
      }
    }
    paint(now) {
      this.request = requestAnimationFrame(this.paint);
      if (now-this.last < 32) return;
      const step = Math.min(13,(now-this.last)*.23);
      this.last = now;
      this.frame++;
      if (!this.motion.matches) {
        for (const pos of this.positions.values()) {
          const next = pos.path[0];
          if (!next) continue;
          const dx = next.x-pos.x, dy = next.y-pos.y, distance = Math.hypot(dx,dy);
          if (distance <= step) {pos.x=next.x;pos.y=next.y;pos.path.shift();}
          else {pos.x+=dx*step/distance;pos.y+=dy*step/distance;}
        }
      }
      const ctx = this.ctx;
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(this.background,0,0);
      for (const actor of [...this.actors].sort((a,b) => (this.positions.get(a.agentId)?.y||0)-(this.positions.get(b.agentId)?.y||0))) {
        const pos = this.positions.get(actor.agentId);
        if (pos) this.sprite(actor,pos);
      }
    }
    sprite(actor,pos) {
      const ctx = this.ctx;
      const id = actor.agentId;
      const idx = Object.keys(roles).indexOf(id);
      const unknown = actor.office_state === 'unknown';
      const color = unknown ? '#8190a4' : roles[id][2];
      const busy = activeStates.has(actor.office_state);
      const active = busy && !actor.controller_driven;
      const tone = tones[actor.office_state] || color;
      const motion = !this.motion.matches;
      const x = Math.round(pos.x), y = Math.round(pos.y);
      const step = motion && pos.path.length ? Math.floor(this.frame/3)%2*4 : 0;
      const typing = motion && active ? Math.floor(this.frame/5)%2*3 : 0;
      rect(ctx,x-15,y+16,30,7,'#06121c75');
      if (this.selected===id || busy) {
        ctx.strokeStyle = tone; ctx.lineWidth=2;
        ctx.strokeRect(x-17,y-21,34,43);
      }
      rect(ctx,x-9,y+10,6,9+step,'#152137'); rect(ctx,x+3,y+10,6,13-step,'#152137');
      rect(ctx,x-11,y-2,22,14,color); rect(ctx,x-11,y+9,22,3,'#0003');
      rect(ctx,x-14,y+1-typing,4,9,color); rect(ctx,x+10,y+1+typing,4,9,color);
      rect(ctx,x-8,y-16,16,15,unknown?'#929eaa':skins[idx]);
      rect(ctx,x-9,y-17,18,5,['#253449','#8d5b3d','#472537','#28364d','#46342e','#49334b','#1c4248','#704053'][idx]);
      if ([0,2,4,5].includes(idx)) {
        rect(ctx,x-8,y-10,16,4,'#24364a'); rect(ctx,x-6,y-9,4,2,'#b7dee5');rect(ctx,x+2,y-9,4,2,'#b7dee5');
      } else {
        rect(ctx,x-5,y-8,3,3,'#2b2836');rect(ctx,x+3,y-8,3,3,'#2b2836');
      }
      if (idx===6) rect(ctx,x+8,y-13,4,10,'#70c7cd');
      if (idx===7) rect(ctx,x-11,y-12,4,12,'#704053');
      const label = id==='main'&&actor.controller_driven?'Orchestrator · CTRL':names[id];
      ctx.font='bold 13px monospace';
      const labelWidth=ctx.measureText(label).width+12;
      rect(ctx,x-labelWidth/2,y+26,labelWidth,18,'#081420');
      text(ctx,label,x,y+39,'#e1ebf5',13,'center');
      if (busy || tones[actor.office_state]) {
        const status = stateLabel(actor.office_state).toUpperCase();
        ctx.font='bold 12px monospace';
        const statusWidth=ctx.measureText(status).width+12;
        rect(ctx,x-statusWidth/2,y-41,statusWidth,17,'#0b1723');
        text(ctx,status,x,y-29,tone,12,'center');
      }
    }
  }

  window.StudioFloor = Floor;
})();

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
