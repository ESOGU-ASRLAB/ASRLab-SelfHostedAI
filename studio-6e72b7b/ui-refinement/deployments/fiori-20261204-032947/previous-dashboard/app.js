'use strict';
const byId = id => document.getElementById(id);
const roles = {
  main: 'Orchestrator',
  requirements: 'Requirements Engineer',
  architect: 'Software Architect',
  developer: 'Developer',
  qa: 'QA Engineer',
  security: 'Security Reviewer',
  devops: 'DevOps Engineer',
  documentation: 'Documentation Agent',
  release: 'Release Approval',
};
let key = '', selected = '', viewing = null, refreshing = false, stagedImports = [], officeView = null;
let modeSyncedProject = '', modeDirty = false, lastProjectsSig = '';

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null && text !== '') node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

async function request(path, body) {
  const headers = {};
  if (key) headers.Authorization = 'Bearer ' + key;
  const options = { headers, cache: 'no-store' };
  if (body) {
    headers['Content-Type'] = 'application/json';
    options.method = 'POST';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (!response.ok) {
    let msg = 'Request failed';
    try { msg = (await response.json()).error || msg; } catch {}
    throw new Error(msg);
  }
  return response;
}

const gib = bytes => Number.isFinite(bytes) ? (bytes / 1073741824).toFixed(2) + ' GiB' : 'Unknown';
const pct = val => Number.isFinite(val) ? val.toFixed(1) + '%' : 'Unknown';
const fmtSec = sec => {
  if (!Number.isFinite(sec) || sec < 0) return '—';
  const m = Math.floor(sec / 60), s = Math.floor(sec % 60);
  return m > 0 ? `${m}m ${String(s).padStart(2, '0')}s` : `${s}s`;
};

function ensureOfficeCanvas() {
  if (!officeView && window.ASRLabVirtualOffice && byId('office-canvas')) {
    officeView = new window.ASRLabVirtualOffice(byId('office-canvas'));
  }
  return officeView;
}

function updateHud(activeSummary, actors) {
  const active = activeSummary || (actors || []).find(a =>
    ['planning','reading','coding','testing','reviewing','packaging','documenting'].includes(a.office_state));
  byId('hud-role').textContent = active ? `${active.name} (${active.office_label || active.detail})` : 'Idle';
  byId('hud-project').textContent = active && active.project ? active.project : (selected || '—');
  byId('hud-stage').textContent = active ? (roles[active.stage] || active.stage || '—') : '—';
  byId('hud-elapsed').textContent = active && Number.isFinite(active.elapsed_seconds) ? fmtSec(active.elapsed_seconds) : '—';
  byId('hud-model').textContent = active && active.model ? active.model : '—';
}

function displayOffice(actors, activeSummary) {
  const canvas = ensureOfficeCanvas();
  if (canvas) canvas.update(actors, activeSummary);
  updateHud(activeSummary, actors);
  byId('office').replaceChildren(...actors.map(actor => {
    const desk = el('article', '', 'desk');
    desk.dataset.state = actor.state;
    desk.dataset.officeState = actor.office_state || actor.state;
    if (actor.controller_driven) desk.dataset.controllerDriven = 'true';
    const label = actor.office_label || actor.detail;
    const sub = Number.isFinite(actor.elapsed_seconds) ? `${label} · ${fmtSec(actor.elapsed_seconds)}` : actor.detail;
    const title = actor.controller_driven ? `${actor.name} · Controller` : actor.name;
    desk.append(el('div', '', 'avatar'), el('strong', title), el('small', sub));
    return desk;
  }));
}

function displayResources(res) {
  const r = res || {};
  const resident = r.resident_models;
  const gpu = Array.isArray(r.gpus) && r.gpus.length ? r.gpus[0] : null;
  const ramUsed = (Number.isFinite(r.ram_total_bytes) && Number.isFinite(r.ram_available_bytes))
    ? gib(r.ram_total_bytes - r.ram_available_bytes) + ' / ' + gib(r.ram_total_bytes)
    : gib(r.ram_available_bytes) + ' free';
  const vram = gpu
    ? `${gib(gpu.used_bytes)} / ${gib(gpu.total_bytes)} (${gpu.percent}%)`
    : (Number.isFinite(r.resident_vram_bytes) ? gib(r.resident_vram_bytes) + ' resident' : 'Unknown');
  const diskReserve = Number.isFinite(r.disk_headroom_bytes)
    ? `${gib(r.disk_free_bytes)} (${(r.disk_headroom_bytes / 1048576).toFixed(0)} MiB > 15 GiB)`
    : gib(r.disk_free_bytes);
  byId('telemetry').textContent = Array.isArray(resident)
    ? (resident.length ? 'Model resident' : 'Inference idle')
    : 'Telemetry unknown';
  byId('resources').replaceChildren(...[
    ['CPU', pct(r.cpu_percent)],
    ['RAM', ramUsed],
    ['GPU', gpu ? `${gpu.percent}% · ${gpu.name}` : 'Unknown'],
    ['VRAM', vram],
    ['Free disk', diskReserve],
    ['Resident model', Array.isArray(resident) ? (resident.join(', ') || 'None') : 'Unknown'],
  ].map(([name, value]) => {
    const row = el('div');
    row.append(el('dt', name), el('dd', value));
    return row;
  }));
}

function displayOverview(data) {
  const picker = byId('projects');
  const projSig = JSON.stringify(data.projects.map(p => [p.project, p.title]));
  if (projSig !== lastProjectsSig) {
    lastProjectsSig = projSig;
    picker.replaceChildren(el('option', 'Select a project'), ...data.projects.map(item => {
      const option = el('option', `${item.title} (${item.project})`);
      option.value = item.project;
      return option;
    }));
    picker.options[0].value = '';
  }
  if (document.activeElement !== picker) picker.value = selected;

  if (!byId('models').options.length) {
    for (const name of data.models) {
      byId('models').append(el('option', name));
      if (byId('role-model-select')) byId('role-model-select').append(el('option', name));
      if (byId('continue-model-select')) byId('continue-model-select').append(el('option', name));
    }
  }

  stagedImports = data.imports || [];
  const impSel = byId('staged-imports');
  const prevImp = impSel.value;
  impSel.replaceChildren(el('option', 'None (create fresh project)'));
  impSel.options[0].value = '';
  for (const item of stagedImports) {
    const opt = el('option', `${item.folder} (${item.files.length} files)`);
    opt.value = item.folder;
    impSel.append(opt);
  }
  impSel.value = prevImp;

  const current = data.projects.find(item => item.project === selected);
  byId('commands').replaceChildren();
  byId('task-form').hidden = !(current && current.control === 'ACTIVE' && !current.submitted);
  byId('workflow').hidden = byId('history').hidden = byId('mode-switch-box').hidden = !current;
  const devMode = data.developer_workflow || {};
  byId('dev-mode-note').textContent = current
    ? (devMode.disposable_native_edit_authorized
        ? 'Developer mode: disposable project-scoped native edit session authorized (tests remain nonroot).'
        : 'Developer mode: general read-only repository snapshot + structured file proposals.')
    : '';

  const banner = byId('intervention-banner');
  const interventions = current ? (data.human_interventions || []) : [];
  if (interventions.length) {
    banner.hidden = false;
    banner.textContent = 'Human intervention required: ' + interventions.map(item =>
      `${roles[item.stage] || item.stage} (${item.reason.replaceAll('_', ' ')}): ${(item.diagnostics || []).join(' ')}`
    ).join(' | ');
  } else {
    banner.hidden = true;
    banner.textContent = '';
  }

  if (current) {
    const modeSelect = byId('switch-execution-mode');
    if (modeSyncedProject !== current.project) {
      modeSelect.value = current.execution_mode || 'supervised';
      modeSyncedProject = current.project;
      modeDirty = false;
    } else if (!modeDirty && document.activeElement !== modeSelect && !byId('mode-switch-box').open) {
      modeSelect.value = current.execution_mode || 'supervised';
    }
    const freeze = current.test_spec_freeze || {};
    if (current.test_spec_sha256) {
      const originLabel = current.test_spec_origin === 'qa_engineer_pre_dev'
        ? 'Frozen by QA Engineer before Developer'
        : `Bound by operator ${current.test_spec_by}`;
      const details = Array.isArray(freeze.test_methods) && freeze.test_methods.length
        ? ` · ${freeze.test_methods.length} test(s), target: ${(freeze.target_modules || []).join(', ')}`
        : '';
      byId('test-spec-status').textContent = `Independent test spec: ${originLabel} (${current.test_spec_sha256.slice(0, 12)}…)${details}`;
    } else if (current.execution_mode === 'autonomous') {
      byId('test-spec-status').textContent = 'QA Engineer will automatically generate, validate, hash and freeze independent acceptance tests before Developer runs (manual override optional).';
    } else {
      byId('test-spec-status').textContent = 'No independent test spec bound yet (in Autonomous mode, QA Engineer generates and freezes one automatically before Developer).';
    }
    const rm = data.role_models || {};
    const rmKeys = Object.keys(rm);
    if (byId('role-models-status')) {
      byId('role-models-status').textContent = rmKeys.length
        ? 'Role model overrides: ' + rmKeys.map(r => `${roles[r] || r} -> ${rm[r].model}`).join(', ')
        : 'Role models: project default (policy routes retry to qwen2.5-coder:14b if Nemotron fails).';
    }
    const acceptedCount = (data.jobs || []).filter(j => j.accepted === 1 && !j.stage.endsWith('/release')).length;
    const hasFailed = (data.jobs || []).some(j => j.status === 'FAILED');
    if (byId('continue-form')) {
      byId('continue-form').hidden = !(acceptedCount > 0 && acceptedCount < 8 && (hasFailed || current.control === 'CANCELLED'));
    }
    if (byId('continue-status')) {
      if (current.continuation) {
        const reused = (current.continuation.reused_stages || []).map(s => s.role).join(', ');
        byId('continue-status').textContent = `Continuation of ${current.continuation.parent_project} (authorized by ${current.continuation.reviewer}) · reused: ${reused} · resumed at: ${current.continuation.resume_stage}.`;
      } else if (hasFailed && acceptedCount > 0) {
        byId('continue-status').textContent = `This project has ${acceptedCount} verified accepted stage(s) and a failed stage. You can authorize a new continuation revision without modifying this historical run.`;
      } else {
        byId('continue-status').textContent = '';
      }
    }
    const actions = current.control === 'ACTIVE'
      ? (current.submitted ? ['pause', 'cancel'] : ['submit', 'pause', 'cancel'])
      : (current.control === 'PAUSED' ? ['resume', 'cancel'] : []);
    const modeLabel = current.orchestration_mode === 'llm_assisted'
      ? 'Orchestration: LLM-assisted'
      : 'Orchestration: Deterministic';
    const execLabel = current.execution_mode === 'autonomous'
      ? 'Execution: Autonomous (policy-validated)'
      : 'Execution: Supervised';
    byId('project-state').textContent = `${current.control} · ${execLabel} · ${modeLabel} · ${current.model}`;
    for (const action of actions) {
      const label = action === 'submit' ? 'Start now' : action[0].toUpperCase() + action.slice(1);
      const button = el('button', label, 'secondary');
      button.onclick = () => perform(async () => {
        if (action === 'cancel' && !window.confirm('Cancel queued work? A running turn will finish without promotion.')) return;
        await request('/api/control', { project: selected, action });
      });
      byId('commands').append(button);
    }
    byId('jobs').replaceChildren(...data.jobs.map(job => {
      const stage = job.stage.split('/')[1], row = el('tr'), handoff = el('td');
      if (job.packet_sha256) {
        const button = el('button', job.accepted === 0 ? 'Review & Approve' : 'Inspect', 'secondary');
        button.onclick = () => perform(() => inspect(stage, job));
        handoff.append(button);
      }
      const state = job.policy_blocked
        ? 'Policy-blocked (human review)'
        : (job.accepted === 0 ? 'Waiting for approval' : job.status.replaceAll('_', ' ').toLowerCase());
      const sourceLabels = {
        CONTROLLER_DETERMINISTIC: 'Controller (deterministic)',
        POLICY_VALIDATED: 'POLICY_VALIDATED',
        POLICY_BLOCKED: 'Policy-blocked',
        PENDING_HUMAN_REVIEW: 'Pending human review',
      };
      const approvalText = job.approval_source
        ? (sourceLabels[job.approval_source] || job.approval_source)
        : '—';
      const routeTag = (job.model_routing && job.model_routing.switched)
        ? ` · routed: ${job.model_routing.to_model}`
        : (job.execution_strategy === 'tool_free_local_llm' ? ' · tool-free' : '');
      const truncTag = job.truncated ? ' · TRUNCATED' : '';
      const repairTag = job.repair_attempts > 0 ? ` · ${job.repair_attempts} repair(s)` : '';
      const counts = job.controller_driven
        ? 'Controller (0 LLM)'
        : ((job.agent_turns || job.model_requests)
            ? `${job.agent_turns || 0} turn / ${job.completed_model_requests || 0}/${job.model_requests || 0} req${repairTag}${routeTag}${truncTag}`
            : (job.attempts ? `${job.attempts}/${job.max_attempts || 3} attempt(s)` : '—'));
      const val = job.latest_validation;
      let note = '—';
      if (job.last_error) {
        note = job.last_error;
      } else if (val) {
        const passCnt = (val.checks || []).filter(c => c.passed).length;
        const totCnt = (val.checks || []).length;
        const xrev = val.cross_review ? ` · Cross-review: ${val.cross_review.verdict} (${val.cross_review.reviewer_role})` : '';
        const diag = (val.diagnostics || []).length ? ` · ${val.diagnostics[0]}` : '';
        note = `${val.decision} (${passCnt}/${totCnt} checks)${xrev}${diag}`;
      } else if (job.controller_driven) {
        note = 'Deterministic controller handoff (not an LLM acceptance run)';
      } else if (job.reviewer) {
        note = `Approved by ${job.reviewer}`;
      } else if (job.verifications && job.verifications.length) {
        note = `${job.verifications.length} test receipt(s)`;
      }
      const noteCell = el('td', note, (job.last_error || job.policy_blocked) ? 'err-cell' : '');
      const sourceCell = el('td', approvalText, job.approval_source === 'POLICY_VALIDATED' ? 'ok-cell' : (job.policy_blocked ? 'err-cell' : ''));
      row.append(el('td', roles[stage] || stage), el('td', state), sourceCell, el('td', counts), noteCell, handoff);
      return row;
    }));
    byId('events').replaceChildren(...data.events.map(event => {
      const detail = event.detail ? ' · ' + event.detail : '';
      return el('li', `${event.at} UTC · ${roles[event.stage.split('/')[1]] || event.stage} · ${event.action.toLowerCase().replaceAll('_', ' ')}${detail}`);
    }));
  }
  displayOffice(data.actors, data.active_summary);
  displayResources(data.resources);
}

async function inspect(role, job) {
  viewing = { project: selected, role, sha256: job.packet_sha256 };
  const query = new URLSearchParams(viewing);
  const data = await (await request('/api/artifact?' + query)).json();
  byId('handoff-title').textContent = `${roles[role] || role} handoff`;
  if (job.validations && job.validations.length) {
    byId('validation-section').hidden = false;
    byId('validation-view').textContent = JSON.stringify(job.validations, null, 2);
  } else {
    byId('validation-section').hidden = true;
    byId('validation-view').textContent = '';
  }
  byId('packet').textContent = 'SHA-256 ' + viewing.sha256 + '\n\n' + JSON.stringify(data, null, 2);

  // Code diff view (for stages producing text files, e.g. developer / documentation)
  byId('diff-section').hidden = true;
  byId('diff-view').textContent = '';
  const files = Object.keys(data.files || {}).filter(name => !name.endsWith('.zip'));
  if (files.length && role === 'developer') {
    try {
      const diffData = await (await request('/api/diff?' + query)).json();
      if (diffData.changes && diffData.changes.length) {
        byId('diff-view').textContent = diffData.changes.map(c => `[${c.status}] ${c.file}\n${c.diff}`).join('\n');
        byId('diff-section').hidden = false;
      }
    } catch {}
  }

  const placeholder = el('option', 'Choose a file');
  placeholder.value = '';
  byId('preview-files').replaceChildren(placeholder, ...files.map(name => el('option', name)));
  byId('preview-label').hidden = !files.length;
  byId('preview').hidden = true;

  // Independent test verification receipts
  const verSection = byId('verifications-section');
  const verList = byId('verifications-list');
  verList.replaceChildren();
  verSection.hidden = true;
  if (role === 'developer') {
    try {
      const vRes = await (await request('/api/verifications?' + new URLSearchParams({ project: selected, sha256: viewing.sha256 }))).json();
      const receipts = vRes.verifications || [];
      if (receipts.length) {
        verSection.hidden = false;
        for (const r of receipts) {
          const box = el('div', '', 'ver-item');
          const status = r.passed ? 'PASS (exit 0)' : `FAIL (exit ${r.exit_code})`;
          box.append(el('p', `${status} · Reviewer: ${r.source_reviewed_by} · SHA-256: ${r.evidence_sha256}`));
          if (r.log_preview) box.append(el('pre', r.log_preview));
          if (r.passed && job.accepted === 0) {
            const useBtn = el('button', 'Use this passing receipt SHA-256', 'secondary');
            useBtn.type = 'button';
            useBtn.onclick = () => { byId('evidence-input').value = r.evidence_sha256; };
            box.append(useBtn);
          }
          verList.append(box);
        }
      }
    } catch {}
  }

  byId('review').hidden = job.accepted !== 0;
  byId('review').reset();
  byId('evidence-label').hidden = role !== 'developer';
  byId('review').elements.evidence_sha256.required = role === 'developer';
  byId('package').hidden = !(['devops', 'developer', 'documentation', 'release'].includes(role) &&
    (role === 'release' || Object.keys(data.files || {}).length > 0));
  if (!byId('handoff').open) byId('handoff').showModal();
}

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    if (key) {
      const data = await (await request('/api/overview?project=' + encodeURIComponent(selected))).json();
      displayOverview(data);
    } else {
      const actors = await (await request('/agents')).json();
      displayOffice(actors, null);
    }
  } finally {
    refreshing = false;
  }
}

async function perform(callback) {
  byId('message').textContent = '';
  try { await callback(); await refresh(); }
  catch (error) { byId('message').textContent = error.message; }
}

byId('login').onsubmit = event => {
  event.preventDefault();
  perform(async () => {
    key = byId('key').value.trim();
    try { displayOverview(await (await request('/api/overview')).json()); }
    catch (error) { key = ''; throw error; }
    byId('key').value = '';
    byId('login').hidden = true;
    byId('project-controls').hidden = false;
  });
};

byId('projects').onchange = event => {
  selected = event.target.value;
  modeSyncedProject = '';
  modeDirty = false;
  perform(refresh);
};

byId('switch-execution-mode').onchange = () => { modeDirty = true; };

byId('staged-imports').onchange = event => {
  const folder = event.target.value;
  byId('import-source').value = folder;
  const match = stagedImports.find(item => item.folder === folder);
  byId('import-files').value = match ? match.files.join('\n') : '';
};

byId('intake').onsubmit = event => {
  event.preventDefault();
  perform(async () => {
    const data = Object.fromEntries(new FormData(event.target));
    data.files = data.files.split('\n').map(line => line.trim()).filter(Boolean);
    await request('/api/intake', data);
    selected = data.project;
    event.target.reset();
  });
};

byId('task-form').onsubmit = event => {
  event.preventDefault();
  perform(async () => {
    const task = byId('task-text').value.trim();
    await request('/api/control', { project: selected, action: 'submit', task: task || null });
    byId('task-text').value = '';
  });
};

byId('mode-switch-form').onsubmit = event => {
  event.preventDefault();
  const form = event.target;
  const submitBtn = form.querySelector('button[type="submit"]');
  perform(async () => {
    const execution_mode = byId('switch-execution-mode').value;
    const reviewer = form.elements.reviewer.value.trim();
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = 'Applying & revalidating…';
    }
    try {
      const res = await (await request('/api/execution-mode', {
        project: selected,
        execution_mode,
        reviewer,
        revalidate: true,
      })).json();
      modeDirty = false;
      modeSyncedProject = selected;
      byId('switch-execution-mode').value = res.execution_mode;
      const msg = res.revalidation && res.revalidation.status && res.revalidation.status !== 'NO_PENDING_ARTIFACT'
        ? `Mode switched to ${res.execution_mode}; pending ${res.revalidation.stage} revalidation: ${res.revalidation.status} (${res.revalidation.approval_source}).`
        : `Mode switched to ${res.execution_mode}.`;
      byId('message').textContent = msg;
    } finally {
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = 'Apply execution mode';
      }
    }
  });
};

byId('test-spec-form').onsubmit = event => {
  event.preventDefault();
  perform(async () => {
    const data = Object.fromEntries(new FormData(event.target));
    const res = await (await request('/api/test-spec', { project: selected, ...data })).json();
    event.target.reset();
    byId('message').textContent = `Independent test specification bound (SHA-256 ${res.sha256.slice(0, 12)}…).`;
  });
};

if (byId('role-model-form')) {
  byId('role-model-form').onsubmit = event => {
    event.preventDefault();
    perform(async () => {
      const data = Object.fromEntries(new FormData(event.target));
      const res = await (await request('/api/role-model', { project: selected, ...data })).json();
      byId('message').textContent = `Role ${roles[res.role] || res.role} routed to ${res.model}.`;
    });
  };
}

if (byId('continue-form')) {
  byId('continue-form').onsubmit = event => {
    event.preventDefault();
    perform(async () => {
      const data = Object.fromEntries(new FormData(event.target));
      const res = await (await request('/api/continue', {
        project: selected,
        new_project: data.new_project.trim(),
        model: data.model || null,
        reviewer: data.reviewer.trim(),
        submit: true,
      })).json();
      selected = res.project;
      modeSyncedProject = '';
      modeDirty = false;
      event.target.reset();
      byId('message').textContent = `Created continuation ${res.project} from ${res.parent_project}; resuming at ${roles[res.resume_stage] || res.resume_stage}.`;
    });
  };
}

byId('review').onsubmit = event => {
  event.preventDefault();
  perform(async () => {
    await request('/api/approve', { ...viewing, ...Object.fromEntries(new FormData(event.target)) });
    byId('handoff').close();
  });
};

byId('package').onclick = () => perform(async () => {
  const result = await request('/api/package?' + new URLSearchParams(viewing));
  const url = URL.createObjectURL(await result.blob());
  const link = el('a');
  link.href = url;
  link.download = `${viewing.project}-${viewing.role}.zip`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
});

byId('preview-files').onchange = event => perform(async () => {
  const name = event.target.value;
  byId('preview').hidden = !name;
  if (name) {
    const result = await request('/api/file?' + new URLSearchParams({ ...viewing, name }));
    byId('preview').textContent = await result.text();
  }
});

async function watch() {
  try { await refresh(); }
  catch {
    byId('telemetry').textContent = 'Telemetry unavailable';
    const unknownActors = Object.keys(roles).filter(r => r !== 'release').map(r => ({
      agentId: r, name: roles[r], state: 'unknown', office_state: 'unknown',
      office_label: 'Offline or unknown', detail: 'Offline or unknown'
    }));
    displayOffice(unknownActors, null);
  }
  setTimeout(watch, 2200);
}
watch();
