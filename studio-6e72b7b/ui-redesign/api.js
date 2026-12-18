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
