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
let key = '', selected = '', viewing = null, stagedImports = [], officeView = null;
let modeSyncedProject = '', modeDirty = false, refreshTail = Promise.resolve();
const versions = new WeakMap();

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null && text !== '') node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

async function request(path, body) {
  const headers = {};
  if (key) headers.Authorization = 'Bearer ' + key;
  const options = { headers, cache: 'no-store', mode: 'same-origin', redirect: 'error' };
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
  const known = (actors || []).some(actor => (actor.office_state || actor.state) !== 'unknown');
  byId('hud-role').textContent = active ? `${active.name} (${active.office_label || active.detail})` : (known ? 'No active role reported' : 'Unknown');
  byId('hud-project').textContent = active?.project || '—';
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
  const occupancy = Number.isFinite(gpu?.used_bytes) && Number.isFinite(gpu.total_bytes) && gpu.total_bytes > 0
    ? 100 * gpu.used_bytes / gpu.total_bytes : null;
  const vram = occupancy !== null
    ? `${gib(gpu.used_bytes)} / ${gib(gpu.total_bytes)} (${pct(occupancy)})`
    : (Number.isFinite(r.resident_vram_bytes) ? gib(r.resident_vram_bytes) + ' resident' : 'Unknown');
  const headroom = Number.isFinite(r.disk_free_bytes) ? r.disk_free_bytes - 15 * 1073741824 : null;
  const diskReserve = headroom === null ? 'Unknown · 15 GiB reserve' :
    `${gib(r.disk_free_bytes)} · ${headroom === 0 ? 'At 15 GiB reserve' :
      Math.round(Math.abs(headroom) / 1048576) + ' MiB ' + (headroom > 0 ? 'above' : 'below') + ' 15 GiB reserve'}`;
  byId('telemetry').textContent = Array.isArray(resident)
    ? (resident.length ? 'Model resident' : 'Inference idle')
    : 'Telemetry unknown';
  byId('resources').replaceChildren(...[
    ['CPU', pct(r.cpu_percent)],
    ['RAM', ramUsed],
    ['GPU utilization', gpu ? `${pct(gpu.percent)}${gpu.name ? ' · ' + gpu.name : ''}` : 'Unknown'],
    ['VRAM occupancy', vram],
    ['Free disk', diskReserve],
    ['Resident model', Array.isArray(resident) ? (resident.join(', ') || 'None') : 'Unknown'],
  ].map(([name, value]) => {
    const row = el('div');
    row.append(el('dt', name), el('dd', value));
    if (name === 'Free disk' && headroom !== null && headroom < 0) row.classList.add('err-cell');
    return row;
  }));
}

function changed(node, data, update) {
  const signature = JSON.stringify(data);
  if (versions.get(node) === signature) return;
  update();
  versions.set(node, signature);
}

function options(select, choices, value = select.value) {
  // Replacing an open native picker can close it or discard keyboard input.
  if (document.activeElement !== select) {
    changed(select, choices, () => select.replaceChildren(...choices.map(([id, label]) => {
      const option = el('option', label);
      option.value = id;
      return option;
    })));
    if ([...select.options].some(option => option.value === value) && select.value !== value) select.value = value;
  }
  select.title = select.selectedOptions[0]?.textContent || '';
}

function isPolicyBlocked(job) {
  return job.accepted !== 1 && (job.status !== 'SUCCEEDED' || job.accepted === 0) &&
    (job.policy_blocked || (job.latest_validation?.decision === 'POLICY_BLOCKED' &&
      ['READY', 'BLOCKED', 'FAILED'].includes(job.status)));
}

function stageStatus(job, control) {
  const statuses = {
    RUNNING: ['Running', 'running'], READY: ['Queued', 'queued'], SUCCEEDED: ['Completed', 'completed'],
    FAILED: ['Failed', 'failed'], BLOCKED: ['Blocked', ''], INTERRUPTED: ['Interrupted', 'paused'],
    RECONCILIATION_REQUIRED: ['Reconciliation required', 'reconciliation'],
  };
  if (['RUNNING', 'FAILED', 'RECONCILIATION_REQUIRED'].includes(job.status)) return statuses[job.status];
  if (job.accepted === 0 || isPolicyBlocked(job)) return ['Waiting for approval', 'waiting'];
  if (control === 'PAUSED' && ['READY', 'BLOCKED'].includes(job.status)) return ['Paused', 'paused'];
  return statuses[job.status] || ['Unknown', ''];
}

function statusBadge(text, tone) {
  return el('span', text, `status ${tone}`);
}

function stageNotes(job) {
  const cell = el('td');
  const val = job.latest_validation;
  const settled = job.accepted === 1 || (job.status === 'SUCCEEDED' && job.accepted !== 0);
  const historicalValidation = settled && val?.decision === 'POLICY_BLOCKED';
  const currentValidation = historicalValidation ? null : val;
  const error = ['FAILED', 'RECONCILIATION_REQUIRED'].includes(job.status) ? job.last_error : null;
  const currentDiagnostics = currentValidation?.diagnostics || [];
  const past = [];
  if (job.last_error && !error) past.push(job.last_error);
  if (historicalValidation) past.push(...(val.diagnostics || []));
  const title = error ? 'Latest execution error' : currentValidation
    ? `${currentValidation.decision.replaceAll('_', ' ')} · ${(currentValidation.checks || []).filter(check => check.passed).length}/${(currentValidation.checks || []).length} checks`
    : job.controller_driven ? 'Deterministic controller handoff'
    : job.reviewer && job.reviewer !== 'POLICY_VALIDATED' ? `Approved by ${job.reviewer}`
    : job.verifications?.length ? `${job.verifications.length} test receipt(s)` : '—';
  cell.append(el('span', title, error || isPolicyBlocked(job) ? 'err-cell' : ''));
  const validations = job.validations || [];
  if (error || currentDiagnostics.length || past.length || validations.length || currentValidation?.cross_review) {
    const details = el('details', null, 'stage-notes');
    details.append(el('summary', 'Validation and attempt details'));
    if (error) details.append(el('pre', error, 'err-cell'));
    if (currentDiagnostics.length) details.append(el('pre', currentDiagnostics.join('\n')));
    if (currentValidation?.cross_review) details.append(el('pre', JSON.stringify(currentValidation.cross_review, null, 2)));
    if (past.length) details.append(el('p', 'Earlier attempts', 'historical'), el('pre', past.join('\n\n')));
    if (validations.length) {
      const history = el('details');
      history.append(el('summary', 'Recorded validations'), el('pre', JSON.stringify(validations, null, 2)));
      details.append(history);
    }
    cell.append(details);
  }
  return cell;
}

function displayOverview(data) {
  const projects = data.projects || [];
  options(byId('projects'), [['', 'Select a project'], ...projects.map(item =>
    [item.project, `${item.title} (${item.project})`])], selected);

  const models = (data.models || []).map(name => [name, name]);
  for (const id of ['models', 'role-model-select', 'continue-model-select']) options(byId(id), models);

  stagedImports = data.imports || [];
  options(byId('staged-imports'), [['', 'None (create fresh project)'], ...stagedImports.map(item =>
    [item.folder, `${item.folder} (${item.files.length} files)`])]);

  const current = projects.find(item => item.project === selected);
  const description = byId('selected-project');
  description.hidden = !current;
  description.textContent = current ? `${current.title} (${current.project})` : '';
  const jobs = data.jobs || [];
  const commands = byId('commands');
  if (!current) changed(commands, [], () => commands.replaceChildren());
  byId('task-form').hidden = !(current && current.control === 'ACTIVE' && !current.submitted);
  byId('workflow').hidden = byId('history').hidden = byId('mode-switch-box').hidden = !current;
  const devMode = data.developer_workflow || {};
  byId('dev-mode-note').textContent = current
    ? (devMode.disposable_native_edit_authorized
        ? 'Developer mode: disposable project-scoped native edit session authorized (tests remain nonroot).'
        : 'Developer mode: general read-only repository snapshot + structured file proposals.')
    : '';

  const banner = byId('intervention-banner');
  const interventions = current ? (data.human_interventions || []).filter(item => {
    const job = jobs.find(entry => entry.stage.split('/').pop() === item.stage);
    return !(job && (item.reason === 'policy_blocked' || item.reason === 'human_review_gate') &&
      (job.accepted === 1 || job.status === 'SUCCEEDED' && job.accepted !== 0));
  }) : [];
  banner.hidden = !interventions.length;
  changed(banner, interventions, () => {
    const entries = interventions.map(item => {
      const detail = el('details');
      detail.append(el('summary', `${roles[item.stage] || item.stage} · ${item.reason.replaceAll('_', ' ')}`),
        el('pre', (item.diagnostics || []).join('\n') || 'No additional diagnostic reported.'));
      return detail;
    });
    banner.replaceChildren(...(entries.length ? [el('strong', 'Human intervention required'), ...entries] : []));
  });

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
      byId('test-spec-status').textContent = `Independent test spec: ${originLabel} (${current.test_spec_sha256})${details}`;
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
        const reused = (current.continuation.reused_stages || []).map(entry => {
          const role = typeof entry === 'string' ? entry : entry.role;
          return roles[role] || role;
        }).filter(Boolean).join(', ');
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
    changed(commands, [current.project, actions], () => {
        const focusedAction = commands.dataset.project === current.project && commands.contains(document.activeElement)
          ? document.activeElement.dataset.action : null;
        commands.dataset.project = current.project;
        commands.replaceChildren(...actions.map(action => {
          const label = action === 'submit' ? 'Start now' : action[0].toUpperCase() + action.slice(1);
          const button = el('button', label, 'secondary');
          button.dataset.action = action;
          button.onclick = () => perform(async () => {
            if (action === 'cancel' && !window.confirm('Cancel queued work? A running turn will finish without promotion.')) return;
            await request('/api/control', { project: current.project, action });
          });
          return button;
        }));
        if (focusedAction) {
          const next = focusedAction === 'pause' ? 'resume' : focusedAction === 'resume' ? 'pause' : '';
          const target = [...commands.children].find(button => button.dataset.action === focusedAction) ||
            [...commands.children].find(button => button.dataset.action === next) || byId('projects');
          target.focus({ preventScroll: true });
        }
    });
    const reusedRoles = new Set((current.continuation?.reused_stages || []).map(entry =>
      typeof entry === 'string' ? entry : entry.role));
    for (const event of data.events || []) {
      if (event.action === 'CHECKPOINT_REUSED') reusedRoles.add(event.stage.split('/').pop());
    }
    const table = byId('jobs');
    changed(table, [current.project, current.control, jobs, [...reusedRoles]], () => {
        const openRows = new Map([...table.rows].map(row => [row.dataset.stage,
          Array.from(row.querySelectorAll('details'), detail => detail.open)]));
        const sameProject = table.dataset.project === current.project;
        const active = document.activeElement;
        const focusedRow = sameProject && table.contains(active) ? active.closest('tr') : null;
        const focusedControl = focusedRow ? [...focusedRow.querySelectorAll('summary,button')].indexOf(active) : -1;
        table.dataset.project = current.project;
        table.replaceChildren(...jobs.map(job => {
          const stage = job.stage.split('/').pop();
          const row = el('tr');
          row.dataset.stage = stage;
          const handoff = el('td');
          if (job.packet_sha256) {
            const button = el('button', job.accepted === 0 ? 'Review & Approve' : 'Inspect', 'secondary');
            button.onclick = () => perform(() => inspect(stage, job));
            handoff.append(button);
          }
          const status = el('td');
          status.append(statusBadge(...stageStatus(job, current.control)));
          const approval = el('td');
          const source = job.approval_source;
          const policy = isPolicyBlocked(job);
          if (reusedRoles.has(stage)) approval.append(statusBadge('Checkpoint reused', 'reused'));
          if (source === 'POLICY_VALIDATED' || (job.accepted === 1 && job.reviewer === 'POLICY_VALIDATED')) {
            approval.append(statusBadge('Policy validated', 'validated'));
          } else if (policy) approval.append(statusBadge('Policy blocked', 'waiting'));
          else if (source && source !== 'POLICY_BLOCKED') {
            approval.append(el('span', {CONTROLLER_DETERMINISTIC: 'Controller (deterministic)',
              PENDING_HUMAN_REVIEW: 'Pending human review'}[source] || source));
          }
          if (!approval.children.length) approval.textContent = '—';
          const route = job.model_routing?.switched ? ` · Routed to ${job.model_routing.to_model}`
            : job.execution_strategy === 'tool_free_local_llm' ? ' · Tool-free' : '';
          const repairs = job.repair_attempts > 0 ? ` · ${job.repair_attempts} repair(s)` : '';
          const counts = job.controller_driven ? 'Controller (0 LLM)' : job.agent_turns || job.model_requests
            ? `${job.agent_turns || 0} turn(s) · ${job.completed_model_requests || 0}/${job.model_requests || 0} requests${repairs}${route}${job.truncated ? ' · Truncated' : ''}`
            : job.attempts ? `${job.attempts}/${job.max_attempts || 3} attempt(s)${repairs}${route}` : '—';
          row.append(el('th', roles[stage] || stage), status, approval, el('td', counts), stageNotes(job), handoff);
          row.firstElementChild.scope = 'row';
          if (sameProject) row.querySelectorAll('details').forEach((detail, i) => {
            detail.open = openRows.get(stage)?.[i] === true;
          });
          return row;
        }));
        if (focusedControl >= 0) {
          const target = [...table.rows].find(row => row.dataset.stage === focusedRow.dataset.stage);
          target?.querySelectorAll('summary,button')[focusedControl]?.focus({ preventScroll: true });
        }
    });
    const events = byId('events');
    changed(events, data.events || [], () => {
      const scroll = events.dataset.project === current.project ? events.scrollTop : 0;
      events.dataset.project = current.project;
      events.replaceChildren(...(data.events || []).map(event => {
        const detail = event.detail ? ' · ' + event.detail : '';
        return el('li', `${event.at} UTC · ${roles[event.stage.split('/').pop()] || event.stage} · ${event.action.toLowerCase().replaceAll('_', ' ')}${detail}`);
      }));
      events.scrollTop = scroll;
    });
  }
  displayOffice(data.actors || [], data.active_summary);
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

function refresh() {
  const pending = refreshTail.catch(() => {}).then(async () => {
    const requestedProject = selected, requestedKey = key;
    if (requestedKey) {
      const data = await (await request('/api/overview?project=' + encodeURIComponent(requestedProject))).json();
      if (requestedProject === selected && requestedKey === key) displayOverview(data);
    } else {
      const actors = await (await request('/agents')).json();
      if (!key) displayOffice(actors, null);
    }
  });
  refreshTail = pending;
  return pending;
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
  perform(async () => {});
};

let officeZoom = 100;
for (const [id, step] of [['office-zoom-out', -25], ['office-zoom-in', 25]]) {
  byId(id).onclick = () => {
    officeZoom = Math.max(100, Math.min(200, officeZoom + step));
    byId('office-canvas').style.width = officeZoom + '%';
    byId('office-zoom').value = officeZoom + '%';
    byId('office-zoom-out').disabled = officeZoom === 100;
    byId('office-zoom-in').disabled = officeZoom === 200;
  };
}

const officeCard = byId('office-canvas').closest('.office-card');
const fullscreen = byId('office-fullscreen');
function syncFullscreen() {
  const open = document.fullscreenElement === officeCard || officeCard.classList.contains('expanded-office');
  fullscreen.setAttribute('aria-pressed', String(open));
  fullscreen.textContent = open ? 'Exit fullscreen' : 'Fullscreen';
}
fullscreen.onclick = async () => {
  if (document.fullscreenElement === officeCard) await document.exitFullscreen();
  else if (officeCard.classList.contains('expanded-office')) officeCard.classList.remove('expanded-office');
  else {
    try { await officeCard.requestFullscreen(); }
    catch { officeCard.classList.add('expanded-office'); }
  }
  syncFullscreen();
};
document.addEventListener('fullscreenchange', syncFullscreen);
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && officeCard.classList.contains('expanded-office')) {
    officeCard.classList.remove('expanded-office');
    syncFullscreen();
  }
});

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
    displayResources({});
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
