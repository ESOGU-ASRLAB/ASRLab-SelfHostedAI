'use strict';
const byId = id => document.getElementById(id);
const { t } = window.studioI18n;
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
const roleLabel = role => t(roles[role] || role);
let key = '', selected = '', viewing = null, stagedImports = [], officeView = null;
let modeSyncedProject = '', modeDirty = false, refreshTail = Promise.resolve();
let activeTab = 'workspace', selectedRunId = '', enduranceRunId = '', lastEnduranceFetch = 0, enduranceIsHistorical = false;
let pollTimer = null;
let localSession = false;
const isAuthed = () => localSession || Boolean(key);
const versions = new WeakMap();
const studioTabs = [['nav-workspace', 'workspace'], ['nav-chat', 'chat'], ['nav-endurance', 'endurance']];
const localChat = window.createStudioChat({ request, unlock: unlockWithKey });

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null && text !== '') node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

async function request(path, body, signal) {
  const headers = {};
  if (key) headers.Authorization = 'Bearer ' + key;
  const options = { headers, signal, cache: 'no-store', credentials: 'same-origin', mode: 'same-origin', redirect: 'error' };
  if (body) {
    headers['Content-Type'] = 'application/json';
    options.method = 'POST';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (!response.ok) {
    let msg = t('Request failed');
    try { msg = (await response.json()).error || msg; } catch {}
    throw new Error(msg);
  }
  return response;
}

const gib = bytes => Number.isFinite(bytes) ? (bytes / 1073741824).toFixed(2) + ' GiB' : t('Unknown');
const pct = val => Number.isFinite(val) ? val.toFixed(1) + '%' : t('Unknown');
const fmtSec = sec => {
  if (!Number.isFinite(sec) || sec < 0) return '—';
  const m = Math.floor(sec / 60), s = Math.floor(sec % 60);
  return m > 0 ? `${m}m ${String(s).padStart(2, '0')}s` : `${s}s`;
};
const fmtHms = sec => {
  if (!Number.isFinite(sec) || sec < 0) return '—';
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  return `${h}h ${String(m).padStart(2, '0')}m ${String(s).padStart(2, '0')}s`;
};
const fmtNum = val => Number.isFinite(val) ? Math.round(val).toLocaleString(window.studioI18n.locale) : '—';
const fmtTemp = val => Number.isFinite(val) ? `${val.toFixed(1)}°C` : 'N/A';
const fmtGibVal = val => Number.isFinite(val) ? `${val.toFixed(2)} GiB` : 'N/A';

const istanbulFmt = Object.fromEntries(['en-GB', 'tr-TR'].map(locale => [
  locale,
  new Intl.DateTimeFormat(locale, {
      timeZone: 'Europe/Istanbul',
      year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }),
]));
const istanbulHmFmt = (() => {
  try {
    return new Intl.DateTimeFormat('en-GB', {
      timeZone: 'Europe/Istanbul', hour: '2-digit', minute: '2-digit', hour12: false,
    });
  } catch {
    return null;
  }
})();

function fmtIstanbulUtc(isoUtc) {
  if (!isoUtc || typeof isoUtc !== 'string') return '—';
  const d = new Date(isoUtc);
  if (Number.isNaN(d.getTime())) return isoUtc;
  const local = istanbulFmt[window.studioI18n.locale].format(d).replace(',', '') + ' TRT';
  return `${local} (${isoUtc})`;
}

function fmtChartTime(isoUtc) {
  if (!isoUtc || typeof isoUtc !== 'string') return '';
  const d = new Date(isoUtc);
  if (!Number.isNaN(d.getTime()) && istanbulHmFmt) {
    return istanbulHmFmt.format(d);
  }
  return isoUtc.length >= 16 ? isoUtc.slice(11, 16) + 'Z' : '';
}

function parseHashTab() {
  const h = (window.location.hash || '').toLowerCase();
  if (h === '#chat') return 'chat';
  if (h === '#endurance' || h.startsWith('#endurance/')) return 'endurance';
  return 'workspace';
}

function updateSessionUi() {
  const authed = isAuthed();
  const runtimePill = byId('runtime-status-pill');
  const pill = byId('session-pill');
  const lockBtn = byId('session-lock-btn');
  if (runtimePill) {
    runtimePill.textContent = t('Local Runtime · Loopback');
    runtimePill.className = 'status completed';
  }
  if (pill) {
    pill.textContent = localSession ? t('Local session') : (authed ? t('Authenticated') : t('Locked'));
    pill.className = 'status ' + (authed ? 'completed' : '');
  }
  if (lockBtn) lockBtn.hidden = !authed || localSession;
  if (byId('login')) byId('login').hidden = authed;
  if (byId('project-controls')) byId('project-controls').hidden = !authed;
  if (byId('endurance-login-card')) byId('endurance-login-card').hidden = authed;
  if (byId('endurance-monitor')) byId('endurance-monitor').hidden = !authed;
  localChat.sync(activeTab === 'chat', authed);
}

function setActiveTab(tab, updateHash = true) {
  activeTab = studioTabs.some(([, name]) => name === tab) ? tab : 'workspace';
  const wsView = byId('view-workspace');
  const endView = byId('view-endurance');
  if (wsView) wsView.hidden = activeTab !== 'workspace';
  if (endView) endView.hidden = activeTab !== 'endurance';
  byId('view-chat').hidden = activeTab !== 'chat';
  for (const [id, name] of studioTabs) {
    const link = byId(id);
    if (!link) continue;
    const on = activeTab === name;
    link.classList.toggle('active', on);
    if (on) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  if (updateHash) {
    const targetHash = '#' + activeTab;
    if (window.location.hash !== targetHash) {
      window.history.pushState(null, '', targetHash);
    }
  }
  updateSessionUi();
  if (activeTab === 'endurance' && isAuthed()) {
    refreshEndurance(true).catch(() => {});
  } else if (activeTab === 'workspace') {
    refresh().catch(() => {});
  }
}

function renderLegend(container, items) {
  if (!container) return;
  container.replaceChildren(...items.map(it => {
    const wrap = el('span', '', 'legend-item');
    const sw = el('span', '', 'legend-swatch');
    sw.style.background = it.color;
    wrap.append(sw, document.createTextNode(it.label));
    return wrap;
  }));
}

function svgNode(tag, attrs = {}, text = '') {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  if (text !== '') node.textContent = String(text);
  return node;
}

function renderLineChart(container, history, seriesDefs, opts = {}) {
  if (!container) return;
  const W = opts.width || 520, H = opts.height || 175;
  const padL = 46, padR = 12, padT = 14, padB = 26;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const rows = Array.isArray(history) ? history : [];
  const allVals = [];
  for (const s of seriesDefs) {
    for (const row of rows) {
      const v = row[s.key];
      if (Number.isFinite(v)) allVals.push(v);
    }
  }
  for (const ref of (opts.refs || [])) {
    if (Number.isFinite(ref.value)) allVals.push(ref.value);
  }
  const svg = svgNode('svg', { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'xMidYMid meet' });
  svg.append(svgNode('rect', { x: 0, y: 0, width: W, height: H, rx: 4, fill: '#f6f9fc' }));
  if (!rows.length || !allVals.length) {
    svg.append(svgNode('text', {
      x: W / 2, y: H / 2, fill: '#5b7187', 'font-size': 12, 'text-anchor': 'middle',
    }, t('Waiting for telemetry samples')));
    container.replaceChildren(svg);
    return;
  }

  let yMin = opts.yMin !== undefined ? opts.yMin : Math.min(...allVals);
  let yMax = opts.yMax !== undefined ? opts.yMax : Math.max(...allVals);
  if (opts.yMin === undefined || opts.yMax === undefined) {
    const span = Math.max(yMax - yMin, opts.minSpan || 2);
    if (opts.yMin === undefined) yMin = Math.max(opts.floor ?? -Infinity, yMin - span * 0.15);
    if (opts.yMax === undefined) yMax = yMax + span * 0.15;
  }
  if (yMax <= yMin) yMax = yMin + 1;

  const xOf = idx => rows.length <= 1 ? padL + plotW / 2 : padL + (idx / (rows.length - 1)) * plotW;
  const yOf = val => padT + plotH - ((val - yMin) / (yMax - yMin)) * plotH;

  for (let i = 0; i <= 2; i++) {
    const frac = i / 2;
    const val = yMin + (yMax - yMin) * (1 - frac);
    const y = padT + plotH * frac;
    svg.append(svgNode('line', { x1: padL, y1: y, x2: W - padR, y2: y, stroke: '#dce7f2', 'stroke-width': 1 }));
    svg.append(svgNode('text', {
      x: padL - 6, y: y + 3.5, fill: '#5b7187', 'font-size': 10, 'text-anchor': 'end',
    }, `${val.toFixed(opts.decimals ?? 0)}${opts.unit || ''}`));
  }

  for (const ref of (opts.refs || [])) {
    if (!Number.isFinite(ref.value)) continue;
    const ry = yOf(ref.value);
    if (ry >= padT && ry <= padT + plotH) {
      svg.append(svgNode('line', {
        x1: padL, y1: ry, x2: W - padR, y2: ry,
        stroke: ref.color || '#f0ab00', 'stroke-width': 1, 'stroke-dasharray': '4 3', opacity: 0.78,
      }));
      if (ref.label) {
        svg.append(svgNode('text', {
          x: W - padR - 2, y: Math.max(padT + 9, ry - 3), fill: ref.color || '#f0ab00',
          'font-size': 9, 'text-anchor': 'end',
        }, ref.label));
      }
    }
  }

  for (const s of seriesDefs) {
    let seg = [];
    const flush = () => {
      if (seg.length >= 2) {
        svg.append(svgNode('polyline', {
          fill: 'none', stroke: s.color, 'stroke-width': 1.85, 'stroke-linejoin': 'round', 'stroke-linecap': 'round',
          points: seg.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' '),
        }));
      }
      if (seg.length && rows.length <= 36) {
        for (const [x, y] of seg) {
          svg.append(svgNode('circle', { cx: x.toFixed(1), cy: y.toFixed(1), r: 2.2, fill: s.color }));
        }
      }
      seg = [];
    };
    rows.forEach((row, idx) => {
      const v = row[s.key];
      if (Number.isFinite(v)) seg.push([xOf(idx), yOf(v)]);
      else flush();
    });
    flush();
  }

  const xLabels = rows.length === 1 ? [[0, 'middle']] : [[0, 'start'], [rows.length - 1, 'end']];
  if (rows.length > 2) xLabels.splice(1, 0, [Math.floor((rows.length - 1) / 2), 'middle']);
  for (const [idx, anchor] of xLabels) {
    const lbl = fmtChartTime(rows[idx]?.t);
    if (lbl) {
      svg.append(svgNode('text', {
        x: xOf(idx), y: H - 7, fill: '#5b7187', 'font-size': 9.5, 'text-anchor': anchor,
      }, lbl + ' TRT'));
    }
  }

  if (opts.title) {
    svg.append(svgNode('text', { x: padL + 4, y: padT + 10, fill: '#405a72', 'font-size': 10, 'font-weight': 600 }, opts.title));
  }
  container.replaceChildren(svg);
}

function enduranceStatusTone(st) {
  const s = String(st || '').toUpperCase();
  if (s === 'RUNNING' || s === 'SUBMITTED') return 'running';
  if (s === 'COMPLETED' || s === 'ACTIVE' || s === 'PASS' || s === 'FRESH') return 'completed';
  if (s === 'POLICY_BLOCKED_PAUSED' || s === 'EARLY_TERMINATED' || s === 'PARTIAL' || s === 'AGING') return 'waiting';
  if (s === 'OPERATOR_PAUSED' || s === 'PAUSED' || s === 'SCHEDULED' || s === 'PENDING' || s === 'HISTORICAL') return 'paused';
  if (s === 'FAILED' || s === 'STOPPED' || s === 'FAIL' || s === 'STALE' || s === 'CANCELLED') return 'failed';
  return 'queued';
}

function openProjectInWorkspace(projectId) {
  if (!projectId) return;
  selected = projectId;
  modeSyncedProject = '';
  modeDirty = false;
  setActiveTab('workspace', true);
  perform(async () => {}).then(() => {
    const wf = byId('workflow');
    if (wf && !wf.hidden) wf.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
}

function displayEndurance(data) {
  const card = byId('endurance-monitor');
  if (!card) return;
  updateSessionUi();

  // Populate historical & active run selector
  const clsLabels = {
    RUNNING: 'Running',
    COMPLETED: 'Completed',
    EARLY_TERMINATED: 'Early Terminated',
    FAILED: 'Failed',
    UNKNOWN: 'Unknown',
  };
  const runs = Array.isArray(data.runs) ? data.runs : [];
  const runSel = byId('end-run-select');
  if (runSel && runs.length) {
    const runOpts = runs.map(r => {
      const cls = r.run_classification || r.status || '';
      const hrs = Number.isFinite(r.elapsed_hours) ? ' · ' + t('{0} h', r.elapsed_hours) : '';
      return [r.run_id, `${r.run_id} [${t(clsLabels[cls] || cls)}${hrs}]`];
    });
    const wanted = selectedRunId || data.run_id || runs[0].run_id;
    options(runSel, runOpts, wanted);
  }

  const notice = byId('endurance-notice');
  const body = byId('endurance-body');
  if (!data.available) {
    body.hidden = true;
    notice.hidden = false;
    notice.textContent = t(data.detail || 'No endurance run recorded.');
    byId('endurance-status-badge').textContent = t('Unavailable');
    byId('endurance-status-badge').className = 'status';
    return;
  }
  notice.hidden = true;
  body.hidden = false;
  enduranceRunId = data.run_id || '';
  if (!selectedRunId && enduranceRunId) selectedRunId = enduranceRunId;
  enduranceIsHistorical = Boolean(data.is_historical);

  const cls = data.run_classification || data.status || 'UNKNOWN';
  const badge = byId('endurance-status-badge');
  badge.textContent = t(cls === 'COMPLETED' ? 'Completed (24h)' : clsLabels[cls] || cls);
  badge.className = 'status ' + enduranceStatusTone(cls);

  const fresh = data.telemetry_freshness || {};
  const fBadge = byId('endurance-freshness-badge');
  if (fresh.status === 'historical') {
    fBadge.textContent = t('Historical Archive');
    fBadge.className = 'status paused';
  } else if (Number.isFinite(fresh.age_seconds)) {
    fBadge.textContent = t('{0} · {1}s ago', t(fresh.status === 'fresh' ? 'Fresh' : fresh.status === 'aging' ? 'Aging' : 'Stale'), fresh.age_seconds);
    fBadge.className = 'status ' + enduranceStatusTone(fresh.status);
  } else {
    fBadge.textContent = t('Freshness unknown');
    fBadge.className = 'status';
  }

  byId('endurance-run-id').textContent = data.run_id || '—';
  byId('endurance-samples').textContent = t('{0} sample(s) · {1}s cadence', fmtNum(data.samples_recorded), data.interval_seconds || 60);

  const termBanner = byId('end-termination-banner');
  const tc = data.termination_classification;
  if (tc && tc.reason) {
    termBanner.hidden = false;
    termBanner.textContent = t('Early-terminated baseline ({0}): {1}', tc.classification, tc.reason);
  } else if (enduranceIsHistorical && cls === 'EARLY_TERMINATED') {
    termBanner.hidden = false;
    termBanner.textContent = t('This experiment terminated early after {0} ({1}% of planned {2}h window). Historical archive only — live countdown disabled.', fmtHms(data.elapsed_seconds), (data.progress_percent || 0).toFixed(2), data.planned_hours);
  } else {
    termBanner.hidden = true;
  }

  const prog = Number.isFinite(data.progress_percent) ? data.progress_percent : 0;
  byId('end-progress-pct').textContent = `${prog.toFixed(2)}%`;
  byId('end-elapsed').textContent = fmtHms(data.elapsed_seconds);
  if (data.live_countdown_applicable && Number.isFinite(data.remaining_seconds)) {
    byId('end-remaining-label').textContent = t('Remaining:');
    byId('end-remaining').textContent = fmtHms(data.remaining_seconds);
  } else {
    byId('end-remaining-label').textContent = t('Countdown:');
    byId('end-remaining').textContent = t('Ended (historical run)');
  }
  byId('end-model').textContent = data.primary_model || '—';
  byId('end-auth').textContent = data.authorized_by || '—';
  byId('end-progress-bar').setAttribute('aria-valuenow', String(Math.round(prog)));
  const fill = byId('end-progress-fill');
  fill.style.width = `${Math.max(1, Math.min(100, prog))}%`;
  fill.classList.toggle('historical', enduranceIsHistorical);

  byId('end-start-ts').textContent = fmtIstanbulUtc(data.started_at_utc);
  if (enduranceIsHistorical && data.ended_at_utc) {
    byId('end-target-label').textContent = t('Ended (TRT / UTC):');
    byId('end-expected-ts').textContent = fmtIstanbulUtc(data.ended_at_utc);
  } else {
    byId('end-target-label').textContent = t('Expected end (TRT / UTC):');
    byId('end-expected-ts').textContent = fmtIstanbulUtc(data.expected_end_utc);
  }
  byId('end-updated-ts').textContent = fmtIstanbulUtc(data.updated_at_utc);
  byId('end-evidence-dir').textContent = data.evidence_dir || '—';

  // Active execution strip — strictly genuine active execution only!
  const act = data.active || {};
  const exec = act.execution;
  const lastDone = act.last_completed;
  byId('end-active-project').textContent = exec?.project || (enduranceIsHistorical ? t('Inactive (historical)') : t('Idle'));
  byId('end-active-agent').textContent = exec?.role ? roleLabel(exec.role) : t('None');
  byId('end-active-model').textContent = exec?.model || '—';
  byId('end-active-lifecycle').textContent = exec
    ? `${exec.request_terminal_state || 'in_flight'}${exec.request_active ? ' (in flight)' : ''}`
    : t('idle');
  byId('end-queue-depth').textContent = String(act.queue_depth ?? 0);
  byId('end-resident').textContent = Array.isArray(act.resident_models) ? (act.resident_models.join(', ') || t('None')) : t('Unknown');
  const lastWrap = byId('end-last-completed-wrap');
  if (!exec && lastDone && lastDone.project) {
    lastWrap.hidden = false;
    byId('end-last-completed').textContent = `${lastDone.project} · ${roleLabel(lastDone.role)} (${lastDone.request_terminal_state || 'completed'})`;
  } else {
    lastWrap.hidden = true;
  }

  // Safety gate banner
  const safetyBox = byId('end-safety-alert');
  const gate = data.last_safety_gate;
  const safetyReasons = [];
  if (data.thermal_paused) safetyReasons.push(t('Thermal cooldown pause active'));
  if (gate && gate.ok === false && Array.isArray(gate.reasons) && gate.reasons.length) {
    safetyReasons.push(t('Last dispatch safety gate hold: {0}', gate.reasons.join(', ')));
  }
  safetyBox.hidden = !safetyReasons.length;
  safetyBox.textContent = safetyReasons.join(' · ');

  // KPI cards
  const m = data.metrics || {};
  const rel = data.reliability || {};
  const sq = rel.sqlite_integrity || {};
  const sqOk = sq.all_ok === true;
  const sqSub = sq.final ? t('Final full PRAGMA integrity_check')
    : sq.latest_periodic ? t('Periodic quick_check @ {0}', fmtIstanbulUtc(sq.latest_periodic.checked_at_utc))
    : sq.preflight ? t('Preflight full PRAGMA integrity_check') : t('No integrity check recorded');
  const kpiItems = [
    {
      label: t('Total Tokens'),
      value: fmtNum(m.total_tokens),
      sub: t('{0} prompt + {1} output', fmtNum(m.prompt_tokens), fmtNum(m.output_tokens)),
      tone: '',
    },
    {
      label: t('Model Requests'),
      value: `${fmtNum(m.completed_model_requests)} / ${fmtNum(m.model_requests)}`,
      sub: t('Switches: {0} · Cloud fallbacks: {1}', fmtNum(m.model_switches), fmtNum(m.cloud_fallbacks)),
      tone: (m.cloud_fallbacks || 0) > 0 ? 'kpi-err' : 'kpi-ok',
    },
    {
      label: t('Retries & Auto-Repairs'),
      value: t('{0} ok / {1} retry', fmtNum(m.automatic_repairs_succeeded), fmtNum(m.retry_count)),
      sub: t('Auto-reconciliations: {0}', fmtNum(m.auto_reconciliations)),
      tone: '',
    },
    {
      label: t('SQLite Integrity'),
      value: sq.all_ok === null || sq.all_ok === undefined ? t('Unknown') : (sqOk ? t('OK (Both DBs)') : 'FAILED'),
      sub: sqSub,
      tone: sq.all_ok === false ? 'kpi-err' : (sqOk ? 'kpi-ok' : ''),
    },
    {
      label: t('OOM & Containers'),
      value: t('OOM: {0} · Orphans: {1}', rel.oom_event_count ?? 'N/A', rel.orphaned_containers_now ?? 'N/A'),
      sub: t('Max orphans: {0} · Running: {1} · Exited: {2}', rel.orphaned_containers_max ?? 0, rel.running_containers_now ?? 0, rel.exited_containers_now ?? 0),
      tone: ((rel.oom_event_count || 0) > 0 || (rel.orphaned_containers_now || 0) > 0) ? 'kpi-err' : 'kpi-ok',
    },
    {
      label: t('Restarts & Safety'),
      value: t('Restart Δ: {0} · Workers: {1}', rel.total_service_restart_delta ?? 0, rel.worker_count ?? 'N/A'),
      sub: t('Overlaps: {0} · Dup workers: {1} · Journal err: {2}', rel.overlapping_inference_samples ?? 0, rel.duplicate_worker_samples ?? 0, rel.service_error_count ?? 0),
      tone: ((rel.total_service_restart_delta || 0) > 0 || (rel.overlapping_inference_samples || 0) > 0 || (rel.duplicate_worker_samples || 0) > 0) ? 'kpi-warn' : 'kpi-ok',
    },
  ];
  byId('end-kpis').replaceChildren(...kpiItems.map(item => {
    const cardEl = el('div', '', item.tone);
    const dd = el('dd', item.value);
    dd.append(el('small', item.sub));
    cardEl.append(el('dt', item.label), dd);
    return cardEl;
  }));

  // 4 Real SVG Charts with color-coded swatch legends
  const hist = data.history || [];
  const rl = data.resources_latest || {};
  const th = data.safety_thresholds || {};
  renderLegend(byId('chart-compute-legend'), [
    { color: '#4a9ce8', label: `CPU ${pct(rl.cpu_percent)}` },
    { color: '#47b881', label: `GPU ${pct(rl.gpu_percent)}` },
  ]);
  renderLineChart(byId('chart-compute'), hist, [
    { key: 'cpu_pct', color: '#4a9ce8' },
    { key: 'gpu_pct', color: '#47b881' },
  ], { yMin: 0, yMax: 100, unit: '%' });

  renderLegend(byId('chart-memory-legend'), [
    { color: '#4a9ce8', label: `RAM ${fmtGibVal(rl.ram_used_gib)}` },
    { color: '#47b881', label: `VRAM ${fmtGibVal(rl.vram_used_gib)}` },
    { color: '#f0ab00', label: `Swap ${fmtGibVal(rl.swap_used_gib)}` },
  ]);
  renderLineChart(byId('chart-memory'), hist, [
    { key: 'ram_gib', color: '#4a9ce8' },
    { key: 'vram_gib', color: '#47b881' },
    { key: 'swap_gib', color: '#f0ab00' },
  ], { yMin: 0, unit: ' GiB', decimals: 1, minSpan: 4 });

  renderLegend(byId('chart-thermal-legend'), [
    { color: '#4a9ce8', label: `CPU ${fmtTemp(rl.cpu_temp_c)}` },
    { color: '#f0ab00', label: `GPU ${fmtTemp(rl.gpu_temp_c)}` },
    { color: '#939ee0', label: `NVMe ${fmtTemp(rl.nvme_temp_c)}` },
  ]);
  renderLineChart(byId('chart-thermal'), hist, [
    { key: 'cpu_temp', color: '#4a9ce8' },
    { key: 'gpu_temp', color: '#f0ab00' },
    { key: 'nvme_temp', color: '#939ee0' },
  ], {
    yMin: 20, yMax: 95, unit: '°C',
    refs: [
      { value: th.max_cpu_temp_c_for_dispatch || 88, color: '#e05252', label: t('CPU limit {0}°C', th.max_cpu_temp_c_for_dispatch || 88) },
      { value: th.max_gpu_temp_c_for_dispatch || 83, color: '#f0ab00', label: t('GPU limit {0}°C', th.max_gpu_temp_c_for_dispatch || 83) },
    ],
  });

  renderLegend(byId('chart-storage-legend'), [
    { color: '#47b881', label: `/ ${fmtGibVal(rl.root_free_gib)} (${t('15 GiB floor')})` },
    { color: '#4a9ce8', label: `/srv/asrlab-data ${fmtGibVal(rl.model_storage_free_gib)}` },
  ]);
  renderLineChart(byId('chart-storage-root'), hist, [
    { key: 'root_free_gib', color: '#47b881' },
  ], {
    width: 260, height: 165, unit: 'G', decimals: 1, floor: 14, minSpan: 3, title: t('Root / Free (GiB)'),
    refs: [{ value: rl.root_reserve_gib || 15, color: '#e05252', label: t('15 GiB floor') }],
  });
  renderLineChart(byId('chart-storage-model'), hist, [
    { key: 'model_free_gib', color: '#4a9ce8' },
  ], {
    width: 260, height: 165, unit: 'G', decimals: 0, floor: 0, minSpan: 10, title: t('/srv/asrlab-data Free (GiB)'),
  });

  // 7 Persistent Services Table
  const ep = data.endpoints || {};
  const oll = ep.ollama || {};
  const dash = ep.dashboard || {};
  byId('end-endpoints-summary').textContent =
    `Ollama ${oll.version || 'N/A'} (${oll.reachable ? 'OK' : t('DOWN')}, ${oll.latency_ms ?? '—'}ms, ${pct(ep.ollama_reachable_percent)}) · ` +
    `${t('Dashboard')} (${dash.ok ? 'OK' : t('DOWN')}, ${dash.latency_ms ?? '—'}ms, ${pct(ep.dashboard_ok_percent)})`;
  byId('end-services-body').replaceChildren(...(data.services || []).map(svc => {
    const tr = el('tr');
    const stCell = el('td');
    stCell.append(statusBadge(`${svc.active_state} (${svc.sub_state})`, svc.active_state === 'active' ? 'completed' : 'failed'));
    tr.append(
      el('th', svc.unit),
      stCell,
      el('td', svc.main_pid ? String(svc.main_pid) : '—'),
      el('td', Number.isFinite(svc.availability_percent) ? `${svc.availability_percent.toFixed(2)}% (${svc.active_samples}/${svc.total_samples})` : '—'),
      el('td', `${svc.restarts ?? 'N/A'} / Δ ${svc.restart_delta ?? 0}`),
    );
    tr.firstElementChild.scope = 'row';
    return tr;
  }));

  // Scheduled Autonomous Workloads Table (with P2 statuses + Open in Workspace action)
  const wc = data.workload_counts || {};
  byId('end-workloads-summary').textContent =
    t('Scheduled: {0} · Submitted: {1} · Completed: {2} · Running: {3} · Policy-blocked paused: {4} · Failed: {5} · Pending/Not started: {6}',
      wc.scheduled ?? 0, wc.submitted ?? 0, wc.completed ?? 0, wc.running ?? 0,
      wc.policy_blocked_paused ?? 0, wc.failed ?? 0, (wc.pending ?? 0) + (wc.not_started ?? 0));
  const stageOrder = ['main', 'requirements', 'architect', 'developer', 'qa', 'security', 'devops', 'documentation', 'release'];
  const stLabels = {
    SCHEDULED: t('Scheduled'),
    PENDING: t('Pending'),
    SUBMITTED: t('Submitted'),
    RUNNING: t('Running'),
    POLICY_BLOCKED_PAUSED: t('Policy-blocked paused'),
    OPERATOR_PAUSED: t('Operator-paused'),
    FAILED: t('Failed'),
    COMPLETED: t('Completed'),
    CANCELLED: t('Cancelled'),
    NOT_STARTED: t('Not started'),
  };
  byId('end-workloads-body').replaceChildren(...(data.workloads || []).map(w => {
    const tr = el('tr');
    const offMin = Number(w.offset_minutes);
    const winLabel = Number.isFinite(offMin) ? (offMin >= 60 ? `+${(offMin / 60).toFixed(offMin % 60 ? 1 : 0)}h` : `+${offMin}m`) : '—';
    const projCell = el('td');
    projCell.append(el('strong', w.project || '—'), el('br'), el('span', `${w.title || ''} (${w.kind || ''})`, 'caption'));
    const stCell = el('td');
    stCell.append(statusBadge(stLabels[w.project_status] || w.project_status || t('Unknown'), enduranceStatusTone(w.project_status)));

    const stageCell = el('td');
    const stMap = w.stage_statuses || {};
    const doneStages = stageOrder.filter(s => stMap[s] === 'SUCCEEDED').length;
    stageCell.append(el('span', `${doneStages}/9`));
    const pills = el('div', '', 'stage-pills');
    for (const s of stageOrder) {
      const val = stMap[s];
      const clsDot = val === 'SUCCEEDED' ? 'ok'
        : (val === 'RUNNING' ? 'run'
          : (val === 'FAILED' ? 'fail'
            : ((w.project_status === 'POLICY_BLOCKED_PAUSED' || w.project_status === 'OPERATOR_PAUSED') && val === 'READY' ? 'pause' : '')));
      const dot = el('span', '', `stage-dot ${clsDot}`);
      dot.title = `${roleLabel(s)}: ${val || 'PENDING'}`;
      pills.append(dot);
    }
    stageCell.append(pills);

    const it = w.independent_tests || {};
    let testTxt = t('Not frozen');
    if (it.passed === true) testTxt = t('PASS ({0})', it.executed_non_skipped ?? '?');
    else if (it.passed === false) testTxt = t('FAIL (exit {0})', it.exit_code ?? '?');
    else if (it.frozen) testTxt = t('Frozen (pending Dev)');

    const relInfo = w.release_candidate || {};
    const notes = relInfo.reached ? t('Release READY ({0}…)', String(relInfo.packet_sha256 || '').slice(0, 10))
      : (Array.isArray(w.failure_reasons) && w.failure_reasons.length ? w.failure_reasons.join('; ')
        : (w.pause_reason || (w.project_status === 'SCHEDULED' ? t('Scheduled') : (w.project_status === 'NOT_STARTED' ? t('Not started before run ended') : '—'))));

    const actCell = el('td');
    if (w.dispatch_status === 'submitted' && w.project) {
      const openBtn = el('button', t('Open in Workspace'), 'secondary');
      openBtn.type = 'button';
      openBtn.onclick = () => openProjectInWorkspace(w.project);
      actCell.append(openBtn);
    } else {
      actCell.textContent = '—';
    }

    tr.append(
      el('td', winLabel),
      projCell,
      stCell,
      stageCell,
      el('td', t('{0} req · {1} tok', fmtNum(w.model_requests), fmtNum(w.total_tokens))),
      el('td', t('{0} retry · {1} ok', w.retry_count ?? 0, w.automatic_repairs_succeeded ?? 0)),
      el('td', testTxt),
      el('td', notes),
      actCell,
    );
    return tr;
  }));

  // Live Event Log (TRT + UTC)
  const evList = byId('end-events');
  const evs = data.events || [];
  if (!evs.length) {
    evList.replaceChildren(el('li', t('No endurance events recorded yet.')));
  } else {
    evList.replaceChildren(...evs.map(ev => {
      const li = el('li');
      li.append(el('strong', `${fmtIstanbulUtc(ev.timestamp_utc)} · ${ev.event || ''}`), document.createTextNode(` — ${ev.detail || ''}`));
      return li;
    }));
  }

  // Final Report Controls (strictly disabled when report does not exist yet!)
  const fr = data.final_report || {};
  const repReady = Boolean(fr.markdown_available);
  const jsonReady = Boolean(fr.json_available);
  byId('end-view-report').disabled = !repReady;
  byId('end-dl-md').disabled = !repReady;
  byId('end-dl-json').disabled = !jsonReady;
  byId('end-report-status').textContent = repReady
    ? t('Final report available · Overall: {0} (Infra: {1} · Workloads: {2}).',
      fr.overall_assessment || 'N/A', fr.infrastructure_verdict || 'N/A', fr.workload_verdict || 'N/A')
    : t('Report unavailable until run completes ({0}) or is safely stopped.', fmtIstanbulUtc(data.expected_end_utc));
}

async function refreshEndurance(force = false) {
  if (!isAuthed()) return;
  const now = Date.now();
  if (!force && enduranceIsHistorical) return;
  if (!force && (now - lastEnduranceFetch) < 5500) return;
  lastEnduranceFetch = now;
  const q = selectedRunId ? ('?run_id=' + encodeURIComponent(selectedRunId)) : '';
  const data = await (await request('/api/endurance' + q)).json();
  displayEndurance(data);
}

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
  byId('hud-role').textContent = active ? `${t(active.name)} (${t(active.office_label || active.detail)})` : (known ? t('No active role reported') : t('Unknown'));
  byId('hud-project').textContent = active?.project || '—';
  byId('hud-stage').textContent = active ? (roleLabel(active.stage) || '—') : '—';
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
    const label = t(actor.office_label || actor.detail);
    const sub = Number.isFinite(actor.elapsed_seconds) ? `${label} · ${fmtSec(actor.elapsed_seconds)}` : t(actor.detail);
    const title = actor.controller_driven ? `${t(actor.name)} · ${t('Controller')}` : t(actor.name);
    const meta = el('div', '', 'desk-meta');
    meta.append(el('strong', title), el('small', sub));
    desk.append(el('div', '', 'avatar'), meta);
    return desk;
  }));
}

function displayResources(res) {
  const r = res || {};
  const resident = r.resident_models;
  const gpu = Array.isArray(r.gpus) && r.gpus.length ? r.gpus[0] : null;
  const ramUsed = (Number.isFinite(r.ram_total_bytes) && Number.isFinite(r.ram_available_bytes))
    ? gib(r.ram_total_bytes - r.ram_available_bytes) + ' / ' + gib(r.ram_total_bytes)
    : t('{0} free', gib(r.ram_available_bytes));
  const occupancy = Number.isFinite(gpu?.used_bytes) && Number.isFinite(gpu.total_bytes) && gpu.total_bytes > 0
    ? 100 * gpu.used_bytes / gpu.total_bytes : null;
  const vram = occupancy !== null
    ? `${gib(gpu.used_bytes)} / ${gib(gpu.total_bytes)} (${pct(occupancy)})`
    : (Number.isFinite(r.resident_vram_bytes) ? t('{0} resident', gib(r.resident_vram_bytes)) : t('Unknown'));
  const headroom = Number.isFinite(r.disk_free_bytes) ? r.disk_free_bytes - 15 * 1073741824 : null;
  const diskReserve = headroom === null ? t('Unknown · 15 GiB reserve') :
    `${gib(r.disk_free_bytes)} · ${headroom === 0 ? t('At 15 GiB reserve') :
      t(headroom > 0 ? '{0} MiB above 15 GiB reserve' : '{0} MiB below 15 GiB reserve', Math.round(Math.abs(headroom) / 1048576))}`;
  byId('telemetry').textContent = Array.isArray(resident)
    ? (resident.length ? t('Model resident') : t('Inference idle'))
    : t('Telemetry unknown');
  byId('resources').replaceChildren(...[
    ['CPU', pct(r.cpu_percent)],
    ['RAM', ramUsed],
    [t('GPU utilization'), gpu ? `${pct(gpu.percent)}${gpu.name ? ' · ' + gpu.name : ''}` : t('Unknown')],
    [t('VRAM occupancy'), vram],
    ['Free disk', diskReserve],
    [t('Resident model'), Array.isArray(resident) ? (resident.join(', ') || t('None')) : t('Unknown')],
  ].map(([name, value]) => {
    const row = el('div');
    row.append(el('dt', t(name)), el('dd', value));
    if (name === 'Free disk' && headroom !== null && headroom < 0) row.classList.add('err-cell');
    return row;
  }));
}

function changed(node, data, update) {
  const signature = JSON.stringify([window.studioI18n.locale, data]);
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
    RUNNING: [t('Running'), 'running'], READY: [t('Queued'), 'queued'], SUCCEEDED: [t('Completed'), 'completed'],
    FAILED: [t('Failed'), 'failed'], BLOCKED: [t('Blocked'), ''], INTERRUPTED: [t('Interrupted'), 'paused'],
    RECONCILIATION_REQUIRED: [t('Reconciliation required'), 'reconciliation'],
  };
  if (['RUNNING', 'FAILED', 'RECONCILIATION_REQUIRED'].includes(job.status)) return statuses[job.status];
  if (job.accepted === 0 || isPolicyBlocked(job)) return [t('Waiting for approval'), 'waiting'];
  if (control === 'PAUSED' && ['READY', 'BLOCKED'].includes(job.status)) return [t('Paused'), 'paused'];
  return statuses[job.status] || [t('Unknown'), ''];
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
  const checks = currentValidation?.checks || [];
  const title = error ? t('Latest execution error') : currentValidation
    ? t('{0} · {1}/{2} checks', currentValidation.decision.replaceAll('_', ' '),
      checks.filter(check => check.passed).length, checks.length)
    : job.controller_driven ? t('Deterministic controller handoff')
    : job.reviewer && job.reviewer !== 'POLICY_VALIDATED' ? t('Approved by {0}', job.reviewer)
    : job.verifications?.length ? t('{0} test receipt(s)', job.verifications.length) : '—';
  cell.append(el('span', title, error || isPolicyBlocked(job) ? 'err-cell' : ''));
  const validations = job.validations || [];
  if (error || currentDiagnostics.length || past.length || validations.length || currentValidation?.cross_review) {
    const details = el('details', null, 'stage-notes');
    details.append(el('summary', t('Validation and attempt details')));
    if (error) details.append(el('pre', error, 'err-cell'));
    if (currentDiagnostics.length) details.append(el('pre', currentDiagnostics.join('\n')));
    if (currentValidation?.cross_review) details.append(el('pre', JSON.stringify(currentValidation.cross_review, null, 2)));
    if (past.length) details.append(el('p', t('Earlier attempts'), 'historical'), el('pre', past.join('\n\n')));
    if (validations.length) {
      const history = el('details');
      history.append(el('summary', t('Recorded validations')), el('pre', JSON.stringify(validations, null, 2)));
      details.append(history);
    }
    cell.append(details);
  }
  return cell;
}

function displayOverview(data) {
  const projects = data.projects || [];
  options(byId('projects'), [['', t('Select a project')], ...projects.map(item =>
    [item.project, `${item.title} (${item.project})`])], selected);

  const models = (data.models || []).map(name => [name, name]);
  for (const id of ['models', 'role-model-select', 'continue-model-select']) options(byId(id), models);

  stagedImports = data.imports || [];
  options(byId('staged-imports'), [['', t('None (create fresh project)')], ...stagedImports.map(item =>
    [item.folder, `${item.folder} (${t('{0} files', item.files.length)})`])]);

  const current = projects.find(item => item.project === selected);
  const description = byId('selected-project');
  description.hidden = !current;
  description.textContent = current ? `${current.title} (${current.project})` : '';
  const jobs = data.jobs || [];
  const commands = byId('commands');
  const readOnly = Boolean(data.read_only_mode);
  if (!current || readOnly) changed(commands, [], () => commands.replaceChildren());
  commands.hidden = readOnly;
  byId('task-form').hidden = readOnly || !(current && current.control === 'ACTIVE' && !current.submitted);
  byId('workflow').hidden = byId('history').hidden = !current;
  byId('mode-switch-box').hidden = readOnly || !current;
  const devMode = data.developer_workflow || {};
  byId('dev-mode-note').textContent = current
    ? (devMode.disposable_native_edit_authorized
        ? t('Developer mode: disposable project-scoped native edit session authorized (tests remain nonroot).')
        : t('Developer mode: general read-only repository snapshot + structured file proposals.'))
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
      detail.append(el('summary', `${roleLabel(item.stage)} · ${item.reason.replaceAll('_', ' ')}`),
        el('pre', (item.diagnostics || []).join('\n') || t('No additional diagnostic reported.')));
      return detail;
    });
    banner.replaceChildren(...(entries.length ? [el('strong', t('Human intervention required')), ...entries] : []));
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
        ? t('Frozen by QA Engineer before Developer')
        : t('Bound by operator {0}', current.test_spec_by);
      const details = Array.isArray(freeze.test_methods) && freeze.test_methods.length
        ? ' · ' + t('{0} test(s), target: {1}', freeze.test_methods.length, (freeze.target_modules || []).join(', '))
        : '';
      byId('test-spec-status').textContent = t('Independent test spec: {0} ({1})', originLabel, current.test_spec_sha256) + details;
    } else if (current.execution_mode === 'autonomous') {
      byId('test-spec-status').textContent = t('QA Engineer will automatically generate, validate, hash and freeze independent acceptance tests before Developer runs (manual override optional).');
    } else {
      byId('test-spec-status').textContent = t('No independent test spec bound yet (in Autonomous mode, QA Engineer generates and freezes one automatically before Developer).');
    }
    const rm = data.role_models || {};
    const rmKeys = Object.keys(rm);
    if (byId('role-models-status')) {
      byId('role-models-status').textContent = rmKeys.length
        ? t('Role model overrides: ') + rmKeys.map(r => `${roleLabel(r)} -> ${rm[r].model}`).join(', ')
        : t('Role models: project default (policy routes retry to qwen2.5-coder:14b if Nemotron fails).');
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
          return roleLabel(role);
        }).filter(Boolean).join(', ');
        byId('continue-status').textContent = t('Continuation of {0} (authorized by {1}) · reused: {2} · resumed at: {3}.',
          current.continuation.parent_project, current.continuation.reviewer, reused, roleLabel(current.continuation.resume_stage));
      } else if (hasFailed && acceptedCount > 0) {
        byId('continue-status').textContent = t('This project has {0} verified accepted stage(s) and a failed stage. You can authorize a new continuation revision without modifying this historical run.', acceptedCount);
      } else {
        byId('continue-status').textContent = '';
      }
    }
    const actions = readOnly ? [] : (current.control === 'ACTIVE'
      ? (current.submitted ? ['pause', 'cancel'] : ['submit', 'pause', 'cancel'])
      : (current.control === 'PAUSED' ? ['resume', 'cancel'] : []));
    const modeLabel = current.orchestration_mode === 'llm_assisted'
      ? t('Orchestration: LLM-assisted')
      : t('Orchestration: Deterministic');
    const execLabel = current.execution_mode === 'autonomous'
      ? t('Execution: Autonomous (policy-validated)')
      : t('Execution: Supervised');
    byId('project-state').textContent = `${current.control} · ${execLabel} · ${modeLabel} · ${current.model}`;
    changed(commands, [current.project, actions], () => {
        const focusedAction = commands.dataset.project === current.project && commands.contains(document.activeElement)
          ? document.activeElement.dataset.action : null;
        commands.dataset.project = current.project;
        commands.replaceChildren(...actions.map(action => {
          const label = t(action === 'submit' ? 'Start now' : action[0].toUpperCase() + action.slice(1));
          const button = el('button', label, 'secondary');
          button.dataset.action = action;
          button.onclick = () => perform(async () => {
            if (action === 'cancel' && !window.confirm(t('Cancel queued work? A running turn will finish without promotion.'))) return;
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
            const button = el('button', (!readOnly && job.accepted === 0) ? t('Review & Approve') : t('Inspect'), 'secondary');
            button.onclick = () => perform(() => inspect(stage, job));
            handoff.append(button);
          }
          const status = el('td');
          status.append(statusBadge(...stageStatus(job, current.control)));
          const approval = el('td');
          const source = job.approval_source;
          const policy = isPolicyBlocked(job);
          if (reusedRoles.has(stage)) approval.append(statusBadge(t('Checkpoint reused'), 'reused'));
          if (source === 'POLICY_VALIDATED' || (job.accepted === 1 && job.reviewer === 'POLICY_VALIDATED')) {
            approval.append(statusBadge(t('Policy validated'), 'validated'));
          } else if (policy) approval.append(statusBadge(t('Policy blocked'), 'waiting'));
          else if (source && source !== 'POLICY_BLOCKED') {
            approval.append(el('span', {CONTROLLER_DETERMINISTIC: t('Controller (deterministic)'),
              PENDING_HUMAN_REVIEW: t('Pending human review')}[source] || source));
          }
          if (!approval.children.length) approval.textContent = '—';
          const route = job.model_routing?.switched ? ' · ' + t('Routed to {0}', job.model_routing.to_model)
            : job.execution_strategy === 'tool_free_local_llm' ? ' · ' + t('Tool-free') : '';
          const repairs = job.repair_attempts > 0 ? ' · ' + t('{0} repair(s)', job.repair_attempts) : '';
          const counts = job.controller_driven ? t('Controller (0 LLM)') : job.agent_turns || job.model_requests
            ? t('{0} turn(s) · {1}/{2} requests', job.agent_turns || 0, job.completed_model_requests || 0, job.model_requests || 0) +
              repairs + route + (job.truncated ? ' · ' + t('Truncated') : '')
            : job.attempts ? t('{0}/{1} attempt(s)', job.attempts, job.max_attempts || 3) + repairs + route : '—';
          row.append(el('th', roleLabel(stage)), status, approval, el('td', counts), stageNotes(job), handoff);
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
  byId('handoff-title').textContent = t('{0} handoff', roleLabel(role));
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

  const placeholder = el('option', t('Choose a file'));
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
          const status = r.passed ? t('PASS (exit 0)') : t('FAIL (exit {0})', r.exit_code);
          box.append(el('p', t('{0} · Reviewer: {1} · SHA-256: {2}', status, r.source_reviewed_by, r.evidence_sha256)));
          if (r.log_preview) box.append(el('pre', r.log_preview));
          if (r.passed && job.accepted === 0) {
            const useBtn = el('button', t('Use this passing receipt SHA-256'), 'secondary');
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
    if (activeTab === 'chat') return;
    const requestedProject = selected, requestedKey = key, authed = isAuthed();
    if (activeTab === 'endurance') {
      if (authed) await refreshEndurance(false);
      return;
    }
    if (authed) {
      const data = await (await request('/api/overview?project=' + encodeURIComponent(requestedProject))).json();
      if (requestedProject === selected && requestedKey === key && isAuthed()) displayOverview(data);
    } else {
      const actors = await (await request('/agents')).json();
      if (!isAuthed()) displayOffice(actors, null);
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

async function unlockWithKey(candidateKey) {
  key = (candidateKey || '').trim();
  try {
    if (activeTab === 'chat') {
      await request('/api/chat/models');
    } else {
      const data = await (await request('/api/overview?project=' + encodeURIComponent(selected))).json();
      displayOverview(data);
    }
  } catch (error) {
    key = '';
    throw error;
  }
  if (byId('key')) byId('key').value = '';
  if (byId('endurance-key')) byId('endurance-key').value = '';
  updateSessionUi();
  if (activeTab === 'endurance') {
    await refreshEndurance(true);
  }
}

byId('login').onsubmit = event => {
  event.preventDefault();
  perform(() => unlockWithKey(byId('key').value));
};

if (byId('endurance-login')) {
  byId('endurance-login').onsubmit = event => {
    event.preventDefault();
    perform(() => unlockWithKey(byId('endurance-key').value));
  };
}

if (byId('session-lock-btn')) {
  byId('session-lock-btn').onclick = () => {
    key = '';
    selected = '';
    selectedRunId = '';
    enduranceRunId = '';
    enduranceIsHistorical = false;
    updateSessionUi();
    byId('workflow').hidden = byId('history').hidden = true;
    byId('message').textContent = '';
    refresh().catch(() => {});
  };
}

for (const [id, tab] of studioTabs) {
  const link = byId(id);
  if (link) {
    link.onclick = event => {
      event.preventDefault();
      setActiveTab(tab, true);
    };
  }
}
window.addEventListener('hashchange', () => setActiveTab(parseHashTab(), false));

if (byId('end-run-select')) {
  byId('end-run-select').onchange = event => {
    selectedRunId = event.target.value;
    enduranceIsHistorical = false;
    perform(() => refreshEndurance(true));
  };
}

if (byId('endurance-refresh')) {
  byId('endurance-refresh').onclick = () => perform(() => refreshEndurance(true));
}
if (byId('end-view-report')) {
  byId('end-view-report').onclick = () => perform(async () => {
    const q = new URLSearchParams({ format: 'md' });
    if (selectedRunId || enduranceRunId) q.set('run_id', selectedRunId || enduranceRunId);
    const res = await request('/api/endurance/report?' + q);
    byId('endurance-report-title').textContent = t('Final Endurance Report ({0})', selectedRunId || enduranceRunId);
    byId('endurance-report-content').textContent = await res.text();
    if (!byId('endurance-report-dialog').open) byId('endurance-report-dialog').showModal();
  });
}
for (const [btnId, fmt] of [['end-dl-md', 'md'], ['end-dl-json', 'json']]) {
  const btn = byId(btnId);
  if (btn) {
    btn.onclick = () => perform(async () => {
      const q = new URLSearchParams({ format: fmt, download: '1' });
      if (selectedRunId || enduranceRunId) q.set('run_id', selectedRunId || enduranceRunId);
      const res = await request('/api/endurance/report?' + q);
      const url = URL.createObjectURL(await res.blob());
      const link = el('a');
      link.href = url;
      link.download = `asrlab-${selectedRunId || enduranceRunId || 'endurance'}-final-report.${fmt}`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 3000);
    });
  }
}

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
  fullscreen.textContent = open ? t('Exit fullscreen') : t('Fullscreen');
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
      submitBtn.textContent = t('Applying & revalidating…');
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
        ? t('Mode switched to {0}; pending {1} revalidation: {2} ({3}).',
          t(res.execution_mode), res.revalidation.stage, res.revalidation.status, res.revalidation.approval_source)
        : t('Mode switched to {0}.', t(res.execution_mode));
      byId('message').textContent = msg;
    } finally {
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = t('Apply execution mode');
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
    byId('message').textContent = t('Independent test specification bound (SHA-256 {0}…).', res.sha256.slice(0, 12));
  });
};

if (byId('role-model-form')) {
  byId('role-model-form').onsubmit = event => {
    event.preventDefault();
    perform(async () => {
      const data = Object.fromEntries(new FormData(event.target));
      const res = await (await request('/api/role-model', { project: selected, ...data })).json();
      byId('message').textContent = t('Role {0} routed to {1}.', roleLabel(res.role), res.model);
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
      byId('message').textContent = t('Created continuation {0} from {1}; resuming at {2}.', res.project, res.parent_project, roleLabel(res.resume_stage));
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
  if (pollTimer !== null) clearTimeout(pollTimer);
  try { await refresh(); }
  catch {
    if (activeTab === 'workspace') {
      displayResources({});
      byId('telemetry').textContent = t('Telemetry unavailable');
      const unknownActors = Object.keys(roles).filter(r => r !== 'release').map(r => ({
        agentId: r, name: roles[r], state: 'unknown', office_state: 'unknown',
        office_label: 'Offline or unknown', detail: 'Offline or unknown'
      }));
      displayOffice(unknownActors, null);
    }
  }
  const delay = activeTab === 'chat' ? 15000 : activeTab === 'endurance' ? (enduranceIsHistorical ? 15000 : 6000) : 2200;
  pollTimer = setTimeout(watch, delay);
}
const BRAND_LOGO_PAL = '///////+//7//v///v7//f3+/P3++/v99vz98/T53+z0z9HnqNnmR9LaH8nSsLbZoafRlJvLgI/EcXq6VGGtQU2jMECdITKWFiWQCRqKBBiKARaIARKGAAyDAAiBAAN9';
const BRAND_LOGO_PIX = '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';

async function renderBrandLogo() {
  const canvas = byId('brand-logo');
  if (!canvas || !canvas.getContext) return;
  try {
    const decodeB64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
    const pal = decodeB64(BRAND_LOGO_PAL);
    const comp = decodeB64(BRAND_LOGO_PIX);
    let idx;
    if (typeof DecompressionStream !== 'undefined') {
      const ds = new DecompressionStream('deflate');
      const writer = ds.writable.getWriter();
      writer.write(comp);
      writer.close();
      const buf = await new Response(ds.readable).arrayBuffer();
      idx = new Uint8Array(buf);
    } else {
      return;
    }
    const ctx = canvas.getContext('2d');
    const img = ctx.createImageData(96, 96);
    const out = img.data;
    for (let i = 0; i < idx.length && i < 9216; i++) {
      const p = idx[i] * 3;
      const o = i * 4;
      out[o] = pal[p];
      out[o + 1] = pal[p + 1];
      out[o + 2] = pal[p + 2];
      out[o + 3] = 255;
    }
    ctx.putImageData(img, 0, 0);
  } catch {}
}

async function startStudio() {
  try {
    const health = await (await request('/health')).json();
    localSession = health.local_session === true;
  } catch {}
  setActiveTab(parseHashTab(), false);
  watch();
}

document.addEventListener('studio-language-change', () => {
  updateSessionUi();
  localChat.translate();
  syncFullscreen();
  if (activeTab === 'endurance') refreshEndurance(true).catch(() => {});
  else if (activeTab === 'workspace') refresh().catch(() => {});
});

renderBrandLogo();
startStudio();
