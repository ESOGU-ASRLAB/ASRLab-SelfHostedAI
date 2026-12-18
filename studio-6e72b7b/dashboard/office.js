'use strict';
/*
 * ASRLab virtual office renderer
 * Preserves window.ASRLabVirtualOffice API and MIT-licensed zone coordinates from
 * dashboard/vendor/star-office/layout.js while rendering a crisp, corporate
 * vector CAD floorplan and live multi-agent operational topology (zero external
 * assets, zero artificial activity, full prefers-reduced-motion support).
 */
(function () {
  const { t } = window.studioI18n;
  const ROLE_META = {
    main:          { short: 'ORC', name: 'Orchestrator', color: '#4a9ce8', accent: '#1b3550', seat: 0 },
    requirements:  { short: 'REQ', name: 'Requirements', color: '#5ba8ed', accent: '#1d3650', seat: 1 },
    architect:     { short: 'ARC', name: 'Architect',    color: '#939ee0', accent: '#272c4a', seat: 2 },
    developer:     { short: 'DEV', name: 'Developer',    color: '#47b881', accent: '#17372b', seat: 3 },
    qa:            { short: 'QA',  name: 'QA',           color: '#f0ab00', accent: '#3d3012', seat: 4 },
    security:      { short: 'SEC', name: 'Security',     color: '#e07a5f', accent: '#3c231e', seat: 5 },
    devops:        { short: 'OPS', name: 'DevOps',       color: '#4db8c9', accent: '#17363e', seat: 6 },
    documentation: { short: 'DOC', name: 'Docs',         color: '#b59ce0', accent: '#2e2645', seat: 7 },
  };

  const ACTIVE_STATES = new Set([
    'planning', 'reading', 'coding', 'testing', 'reviewing', 'packaging', 'documenting'
  ]);

  const STATE_COLORS = {
    idle: '#47b881',
    planning: '#57b1ff',
    reading: '#57b1ff',
    coding: '#57b1ff',
    testing: '#57b1ff',
    reviewing: '#57b1ff',
    packaging: '#57b1ff',
    documenting: '#57b1ff',
    waiting_for_approval: '#f0ab00',
    paused: '#939ee0',
    failed: '#e05252',
    unknown: '#71859c',
  };

  const FONT_SANS = '"72", "Tahoma", "Liberation Sans", "DejaVu Sans", Arial, sans-serif';
  const FONT_MONO = '"Cascadia Mono", "Liberation Mono", "DejaVu Sans Mono", monospace';

  function getLayout() {
    if (typeof LAYOUT !== 'undefined' && LAYOUT && LAYOUT.game) return LAYOUT;
    return {
      game: { width: 1280, height: 720 },
      areas: {
        door: { x: 640, y: 550 },
        writing: { x: 320, y: 360 },
        researching: { x: 320, y: 360 },
        error: { x: 1066, y: 180 },
        breakroom: { x: 640, y: 360 },
      },
      furniture: {
        sofa: { x: 670, y: 144 },
        desk: { x: 218, y: 417 },
        coffeeMachine: { x: 659, y: 397 },
        serverroom: { x: 1021, y: 142 },
      },
      plaque: { x: 640, y: 684, width: 1220, height: 40 },
    };
  }

  function zoneFor(actor, layout) {
    const seat = (ROLE_META[actor.agentId] || { seat: 0 }).seat;
    const col = seat % 4;
    const row = Math.floor(seat / 4);
    const s = actor.office_state || 'unknown';
    switch (s) {
      case 'planning':
        return { x: 145 + (seat % 3) * 120, y: 192 };
      case 'reading':
        return { x: 165 + (seat % 2) * 135, y: 368 };
      case 'coding':
        return { x: 255, y: 382 };
      case 'testing':
        return { x: 175, y: 562 };
      case 'reviewing':
        return { x: 370, y: 562 };
      case 'packaging':
        return { x: 1090, y: 245 };
      case 'documenting':
        return { x: 405, y: 382 };
      case 'waiting_for_approval':
        return { x: 585 + (seat % 4) * 86, y: 552 };
      case 'failed':
        return { x: 1015 + (seat % 3) * 76, y: 500 };
      case 'paused':
      case 'idle':
        return { x: 582 + col * 89, y: 214 + row * 124 };
      default:
        return { x: 582 + col * 89, y: 214 + row * 124 };
    }
  }

  function formatElapsed(sec) {
    if (!Number.isFinite(sec) || sec < 0) return '';
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return m > 0 ? m + 'm ' + String(s).padStart(2, '0') + 's' : s + 's';
  }

  function roundRectPath(ctx, x, y, w, h, r) {
    const rad = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.lineTo(x + w - rad, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rad);
    ctx.lineTo(x + w, y + h - rad);
    ctx.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
    ctx.lineTo(x + rad, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - rad);
    ctx.lineTo(x, y + rad);
    ctx.quadraticCurveTo(x, y, x + rad, y);
    ctx.closePath();
  }

  function drawZonePanel(ctx, x, y, w, h, title, code, accentColor, tintColor) {
    // Subtle drop shadow
    ctx.fillStyle = 'rgba(0, 0, 0, 0.34)';
    roundRectPath(ctx, x + 2, y + 3, w, h, 4);
    ctx.fill();

    // Panel body
    ctx.fillStyle = tintColor || '#152f4b';
    roundRectPath(ctx, x, y, w, h, 4);
    ctx.fill();

    // Subtle interior engineering grid
    ctx.save();
    roundRectPath(ctx, x + 1, y + 31, w - 2, h - 32, 3);
    ctx.clip();
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.028)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let gx = x + 28; gx < x + w; gx += 28) {
      ctx.moveTo(gx + 0.5, y + 31);
      ctx.lineTo(gx + 0.5, y + h);
    }
    for (let gy = y + 58; gy < y + h; gy += 28) {
      ctx.moveTo(x, gy + 0.5);
      ctx.lineTo(x + w, gy + 0.5);
    }
    ctx.stroke();
    ctx.restore();

    // SAP Quartz Dark Panel Header Strip
    const grad = ctx.createLinearGradient(0, y, 0, y + 30);
    grad.addColorStop(0, '#1e2229');
    grad.addColorStop(1, '#181c22');
    ctx.fillStyle = grad;
    roundRectPath(ctx, x + 1, y + 1, w - 2, 29, 3);
    ctx.fill();

    // Header bottom divider
    ctx.fillStyle = '#292e37';
    ctx.fillRect(x + 1, y + 30, w - 2, 1);

    // Left semantic accent indicator bar
    ctx.fillStyle = accentColor;
    ctx.fillRect(x + 10, y + 8, 3, 14);

    // Zone title
    ctx.font = 'bold 12px ' + FONT_SANS;
    ctx.fillStyle = '#e6eaf0';
    ctx.textAlign = 'left';
    ctx.fillText(t(title), x + 20, y + 19, w - 64);

    // Zone technical code badge on right
    ctx.font = '600 10.5px ' + FONT_MONO;
    ctx.fillStyle = '#7e8794';
    ctx.textAlign = 'right';
    ctx.fillText(code, x + w - 10, y + 19);
    ctx.textAlign = 'left';

    // Outer structural frame
    ctx.strokeStyle = '#305477';
    ctx.lineWidth = 1;
    roundRectPath(ctx, x + 0.5, y + 0.5, w - 1, h - 1, 4);
    ctx.stroke();
  }

  function drawWorkstation(ctx, x, y, w, accent, dual) {
    // Minimalist architectural console footprint
    ctx.fillStyle = '#1b1f26';
    ctx.strokeStyle = '#2c323c';
    ctx.lineWidth = 1;
    roundRectPath(ctx, x, y, w, 18, 2);
    ctx.fill();
    ctx.stroke();

    const offsets = dual ? [w * 0.28, w * 0.72] : [w * 0.5];
    for (const cx of offsets) {
      // Sleek display monitor wireframe
      ctx.fillStyle = '#111418';
      ctx.strokeStyle = '#383f4b';
      ctx.fillRect(Math.round(x + cx - 18), y - 20, 36, 17);
      ctx.strokeRect(Math.round(x + cx - 18) + 0.5, y - 20 + 0.5, 35, 16);
      // Display telemetry line
      ctx.fillStyle = accent;
      ctx.fillRect(Math.round(x + cx - 13), y - 15, 18, 2);
      ctx.fillStyle = 'rgba(200, 208, 220, 0.28)';
      ctx.fillRect(Math.round(x + cx - 13), y - 10, 24, 1.5);
      // Stand stem
      ctx.fillStyle = '#345573';
      ctx.fillRect(Math.round(x + cx - 2), y - 3, 4, 3);
    }
  }

  function drawSchematicBoard(ctx, x, y, w, h, accent, label) {
    ctx.fillStyle = '#111418';
    ctx.strokeStyle = '#2b303a';
    ctx.lineWidth = 1;
    roundRectPath(ctx, x, y, w, h, 2);
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = accent;
    ctx.fillRect(x, y, w, 2);

    // Subtle architecture schematic bars (kept clear of bottom-right label)
    ctx.fillStyle = 'rgba(220, 226, 234, 0.20)';
    ctx.fillRect(x + 10, y + 9, w * 0.34, 3);
    ctx.fillStyle = 'rgba(155, 164, 178, 0.20)';
    ctx.fillRect(x + 10, y + 16, w * 0.50, 2);
    ctx.fillRect(x + 10, y + 22, w * 0.36, 2);

    if (label) {
      ctx.font = '600 9.5px ' + FONT_MONO;
      ctx.fillStyle = '#7f8896';
      ctx.textAlign = 'right';
      ctx.fillText(t(label), x + w - 8, y + h - 6, w - 16);
      ctx.textAlign = 'left';
    }
  }

  function drawServerRack(ctx, x, y) {
    ctx.fillStyle = '#111418';
    ctx.strokeStyle = '#2e343e';
    ctx.lineWidth = 1;
    roundRectPath(ctx, x, y, 54, 108, 2);
    ctx.fill();
    ctx.stroke();

    // Rack top bezel
    ctx.fillStyle = '#20252d';
    ctx.fillRect(x + 1, y + 1, 52, 8);

    for (let u = 0; u < 5; u += 1) {
      const uy = y + 14 + u * 18;
      ctx.fillStyle = '#181c22';
      ctx.strokeStyle = '#282d36';
      ctx.fillRect(x + 5, uy, 44, 13);
      ctx.strokeRect(x + 5.5, uy + 0.5, 43, 12);
      // Telemetry LED
      ctx.fillStyle = u === 0 ? '#f0ab00' : (u % 2 ? '#47b881' : '#4a9ce8');
      ctx.fillRect(x + 9, uy + 5, 4, 3);
      // Blade ventilation slots
      ctx.fillStyle = '#333a45';
      ctx.fillRect(x + 17, uy + 5, 27, 2);
    }
  }

  function drawDockingSlot(ctx, cx, cy, index) {
    const sw = 74, sh = 92;
    const sx = Math.round(cx - sw / 2);
    const sy = Math.round(cy - 36);
    ctx.fillStyle = 'rgba(15, 18, 22, 0.72)';
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.09)';
    ctx.lineWidth = 1;
    roundRectPath(ctx, sx, sy, sw, sh, 3);
    ctx.fill();
    ctx.stroke();

    // Corner precision ticks
    ctx.fillStyle = 'rgba(255, 255, 255, 0.22)';
    ctx.fillRect(sx, sy, 6, 1);
    ctx.fillRect(sx, sy, 1, 6);
    ctx.fillRect(sx + sw - 6, sy, 6, 1);
    ctx.fillRect(sx + sw - 1, sy, 1, 6);

    ctx.font = '600 9.5px ' + FONT_MONO;
    ctx.fillStyle = 'rgba(160, 168, 180, 0.48)';
    ctx.textAlign = 'right';
    ctx.fillText('0' + (index + 1), sx + sw - 5, sy + 12);
    ctx.textAlign = 'left';
  }

  function drawConnector(ctx, x1, y1, x2, y2) {
    ctx.save();
    ctx.strokeStyle = 'rgba(92, 126, 166, 0.35)';
    ctx.lineWidth = 1.25;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = 'rgba(240, 171, 0, 0.55)';
    ctx.beginPath();
    ctx.arc(x2, y2, 2.5, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  class VirtualOffice {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.layout = getLayout();
      this.canvas.width = this.layout.game.width;
      this.canvas.height = this.layout.game.height;
      this.floor = document.createElement('canvas');
      this.floor.width = this.canvas.width;
      this.floor.height = this.canvas.height;
      this.drawRoom(this.floor.getContext('2d'), this.floor.width, this.floor.height);
      document.addEventListener('studio-language-change', () => {
        this.drawRoom(this.floor.getContext('2d'), this.floor.width, this.floor.height);
        this.render();
      });
      this.actors = [];
      this.positions = new Map();
      this.activeSummary = null;
      this.reducedMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      this.frame = 0;
      this.lastFrame = 0;
      this.loop = this.loop.bind(this);
      requestAnimationFrame(this.loop);
    }

    update(actors, activeSummary) {
      this.actors = Array.isArray(actors) ? actors : [];
      this.activeSummary = activeSummary || null;
      for (const actor of this.actors) {
        const target = zoneFor(actor, this.layout);
        const existing = this.positions.get(actor.agentId);
        if (!existing) {
          this.positions.set(actor.agentId, { x: target.x, y: target.y, tx: target.x, ty: target.y });
        } else {
          existing.tx = target.x;
          existing.ty = target.y;
          if (this.reducedMotion) {
            existing.x = target.x;
            existing.y = target.y;
          }
        }
      }
      if (this.reducedMotion) this.render();
    }

    loop(now) {
      if (!this.reducedMotion) requestAnimationFrame(this.loop);
      if (!this.reducedMotion && now - this.lastFrame < 30) return;
      const movement = Math.min(now - this.lastFrame, 60) * 0.24;
      this.lastFrame = now;
      this.frame += 1;
      if (!this.reducedMotion) {
        for (const pos of this.positions.values()) {
          const dx = pos.tx - pos.x, dy = pos.ty - pos.y;
          const distance = Math.hypot(dx, dy);
          pos.moving = distance > movement;
          if (pos.moving && distance > 0) {
            pos.x += movement * dx / distance;
            pos.y += movement * dy / distance;
          } else {
            pos.x = pos.tx;
            pos.y = pos.ty;
          }
        }
      }
      this.render();
    }

    drawRoom(ctx, w, h) {
      ctx.fillStyle = '#10253f';
      ctx.fillRect(0, 0, w, h);

      // Subtle architectural blueprint background grid
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.025)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let gx = 32; gx < w; gx += 32) {
        ctx.moveTo(gx + 0.5, 52);
        ctx.lineTo(gx + 0.5, h);
      }
      for (let gy = 52; gy < h; gy += 32) {
        ctx.moveTo(0, gy + 0.5);
        ctx.lineTo(w, gy + 0.5);
      }
      ctx.stroke();

      // Top Neutral Charcoal Command Header Bar
      const hgrad = ctx.createLinearGradient(0, 0, 0, 50);
      hgrad.addColorStop(0, '#1c2026');
      hgrad.addColorStop(1, '#18334f');
      ctx.fillStyle = hgrad;
      ctx.fillRect(0, 0, w, 50);
      ctx.fillStyle = '#57b1ff';
      ctx.fillRect(0, 0, w, 2);
      ctx.fillStyle = '#292e37';
      ctx.fillRect(0, 50, w, 1);

      // Header left lockup
      ctx.fillStyle = '#57b1ff';
      ctx.fillRect(28, 16, 3, 18);
      ctx.font = 'bold 16px ' + FONT_SANS;
      ctx.fillStyle = '#eef1f5';
      ctx.textAlign = 'left';
      ctx.fillText(t('ASRLab  ·  Engineering Operations Floor'), 40, 30);

      // Header right telemetry badge
      ctx.fillStyle = '#111418';
      ctx.strokeStyle = '#2d333d';
      ctx.lineWidth = 1;
      roundRectPath(ctx, w - 244, 12, 216, 26, 3);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = '#47b881';
      ctx.beginPath();
      ctx.arc(w - 230, 25, 3.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.font = '600 11.5px ' + FONT_MONO;
      ctx.fillStyle = '#b4bcc8';
      ctx.textAlign = 'right';
      ctx.fillText(t('OpenClaw SDLC Topology'), w - 40, 29);
      ctx.textAlign = 'left';

      // Subtle inter-zone SDLC pipeline routing lines
      drawConnector(ctx, 265, 252, 265, 272);
      drawConnector(ctx, 265, 466, 265, 486);
      drawConnector(ctx, 500, 558, 522, 558);
      drawConnector(ctx, 910, 200, 932, 200);
      drawConnector(ctx, 910, 515, 932, 515);

      // 7 Engineered Operational Zones (Calm Neutral Graphite Surfaces)
      drawZonePanel(ctx, 28,  72, 472, 180, 'PLANNING & ARCHITECTURE',        'Z-01', '#4a9ce8', '#152f4b');
      drawZonePanel(ctx, 28, 272, 472, 194, 'CODING, READING & DOCUMENTATION','Z-02', '#47b881', '#152f4b');
      drawZonePanel(ctx, 28, 486, 472, 152, 'QA TESTING & SECURITY LAB',      'Z-03', '#f0ab00', '#18334f');

      drawZonePanel(ctx, 522,  72, 388, 366, 'STANDBY POOL  ·  IDLE / PAUSED','Z-04', '#828b98', '#152f4b');
      drawZonePanel(ctx, 522, 456, 388, 182, 'HUMAN APPROVAL GATE (SHA-256)', 'Z-05', '#f0ab00', '#18334f');

      drawZonePanel(ctx, 932,  72, 320, 258, 'DEVOPS PACKAGING & SERVER BAY', 'Z-06', '#4db8c9', '#152f4b');
      drawZonePanel(ctx, 932, 348, 320, 290, 'ALERT & RECONCILIATION BAY',    'Z-07', '#e05252', '#172b43');

      // Z-01 Planning & Architecture fixtures
      drawSchematicBoard(ctx, 138, 114, 252, 40, '#4a9ce8', 'SPEC / ARCH');
      drawWorkstation(ctx, 52, 212, 108, '#4a9ce8', false);
      drawWorkstation(ctx, 366, 212, 108, '#939ee0', false);

      // Z-02 Coding, Reading & Documentation fixtures
      drawSchematicBoard(ctx, 326, 314, 152, 38, '#47b881', 'CODE / DOCS');
      drawWorkstation(ctx, 52, 424, 128, '#47b881', true);
      drawWorkstation(ctx, 202, 424, 136, '#47b881', true);
      drawWorkstation(ctx, 358, 424, 118, '#b59ce0', false);

      // Z-03 QA & Security Lab fixtures
      drawWorkstation(ctx, 88, 594, 152, '#f0ab00', true);
      drawWorkstation(ctx, 286, 594, 152, '#e07a5f', true);

      // Z-04 Standby Pool: 8 precision numbered docking stations (4x2)
      for (let i = 0; i < 8; i += 1) {
        const col = i % 4;
        const row = Math.floor(i / 4);
        drawDockingSlot(ctx, 582 + col * 89, 214 + row * 124, i);
      }

      // Z-05 Human Approval Gate fixtures
      drawSchematicBoard(ctx, 596, 498, 240, 34, '#f0ab00', 'GOVERNANCE GATE');
      drawWorkstation(ctx, 574, 596, 284, '#f0ab00', true);

      // Z-06 DevOps Server Bay fixtures
      for (let i = 0; i < 4; i += 1) {
        drawServerRack(ctx, 954 + i * 71, 116);
      }
      drawWorkstation(ctx, 958, 286, 166, '#4db8c9', true);

      // Z-07 Alert & Reconciliation Bay fixtures
      drawSchematicBoard(ctx, 984, 392, 216, 36, '#e05252', 'FAIL-CLOSED AUDIT');
      drawWorkstation(ctx, 1020, 586, 156, '#e05252', true);
    }

    drawAvatar(ctx, actor, pos) {
      const meta = ROLE_META[actor.agentId] || { short: 'AGT', name: 'Agent', color: '#4a9ce8', accent: '#1b3550', seat: 0 };
      const state = actor.office_state || 'unknown';
      const active = ACTIVE_STATES.has(state);
      const isCtrl = Boolean(actor.controller_driven);
      const stateColor = isCtrl && !active && state !== 'failed' ? '#4a9ce8' : (STATE_COLORS[state] || '#71859c');
      const roleAccent = state === 'unknown' ? '#58697c' : (active ? '#57b1ff' : meta.color);

      const x = Math.round(pos.x);
      const y = Math.round(pos.y);

      // Subtle ambient pulse ring when active / waiting / failed
      if (active || state === 'waiting_for_approval' || state === 'failed') {
        const pulse = this.reducedMotion ? 0.55 : 0.30 + 0.28 * Math.sin(this.frame * 0.11);
        const radius = this.reducedMotion ? 27 : 26 + 3 * Math.sin(this.frame * 0.11);
        ctx.save();
        ctx.strokeStyle = stateColor;
        ctx.globalAlpha = pulse;
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(x, y, radius, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
      }

      // Soft node elevation shadow
      ctx.fillStyle = 'rgba(0, 0, 0, 0.42)';
      ctx.beginPath();
      ctx.arc(x, y + 3, 21, 0, Math.PI * 2);
      ctx.fill();

      // Sleek Enterprise Agent Badge (Neutral Graphite Circle + Role Ring)
      const nodeGrad = ctx.createLinearGradient(x, y - 20, x, y + 20);
      nodeGrad.addColorStop(0, active ? '#2b2514' : '#22262e');
      nodeGrad.addColorStop(1, active ? '#163a5d' : '#142d48');
      ctx.fillStyle = nodeGrad;
      ctx.beginPath();
      ctx.arc(x, y, 20, 0, Math.PI * 2);
      ctx.fill();

      ctx.strokeStyle = roleAccent;
      ctx.lineWidth = active ? 2.2 : 1.6;
      ctx.beginPath();
      ctx.arc(x, y, 20, 0, Math.PI * 2);
      ctx.stroke();

      // Inner hairline ring
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.08)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(x, y, 16.5, 0, Math.PI * 2);
      ctx.stroke();

      // Crisp role monogram inside badge
      const monogram = isCtrl ? 'CTRL' : meta.short;
      ctx.font = 'bold 11px ' + FONT_MONO;
      ctx.fillStyle = active ? '#ffd454' : (state === 'unknown' ? '#8c9fb3' : '#edf3f9');
      ctx.textAlign = 'center';
      ctx.fillText(monogram, x, y + 4);

      // Corner operational LED dot
      const ledX = x + 14;
      const ledY = y - 14;
      ctx.fillStyle = '#0e2137';
      ctx.beginPath();
      ctx.arc(ledX, ledY, 5.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = stateColor;
      ctx.beginPath();
      ctx.arc(ledX, ledY, 3.6, 0, Math.PI * 2);
      ctx.fill();

      // Clean SAP Nameplate Pill beneath node
      const pillLabel = t(isCtrl ? 'Orchestrator' : (meta.name || meta.short));
      ctx.font = '600 10.5px ' + FONT_SANS;
      const labelWidth = Math.max(58, Math.min(86, ctx.measureText(pillLabel).width + 12));
      const labelX = Math.max(labelWidth / 2 + 4, Math.min(this.canvas.width - labelWidth / 2 - 4, x));
      const pillY = y + 26;

      ctx.fillStyle = '#12151a';
      roundRectPath(ctx, labelX - labelWidth / 2, pillY, labelWidth, 18, 2);
      ctx.fill();

      ctx.strokeStyle = active ? '#57b1ff' : (isCtrl ? '#4a9ce8' : '#345573');
      ctx.lineWidth = 1;
      roundRectPath(ctx, labelX - labelWidth / 2 + 0.5, pillY + 0.5, labelWidth - 1, 17, 2);
      ctx.stroke();

      ctx.fillStyle = active ? '#ffd454' : (isCtrl ? '#9fd0fa' : '#d8e3ef');
      ctx.fillText(pillLabel, labelX, pillY + 12.5, labelWidth - 6);

      // Active / Waiting / Paused / Failed Status Callout above node
      if (active || state === 'waiting_for_approval' || state === 'failed' || state === 'paused') {
        const elapsed = formatElapsed(actor.elapsed_seconds);
        const label = t(actor.office_label || actor.detail) + (elapsed ? ' · ' + elapsed : '');
        ctx.font = 'bold 11.5px ' + FONT_SANS;
        const tw = Math.max(82, Math.min(280, ctx.measureText(label).width + 18));
        const bx = Math.max(12, Math.min(this.layout.game.width - tw - 12, x - tw / 2));
        const by = y - 48;

        ctx.fillStyle = '#0f1722';
        roundRectPath(ctx, bx, by, tw, 22, 3);
        ctx.fill();
        ctx.strokeStyle = stateColor;
        ctx.lineWidth = 1.25;
        roundRectPath(ctx, bx + 0.5, by + 0.5, tw - 1, 21, 3);
        ctx.stroke();

        ctx.fillStyle = stateColor;
        ctx.fillText(label, bx + tw / 2, by + 15, tw - 12);
      }
      ctx.textAlign = 'left';
    }

    drawPlaque(ctx) {
      const w = this.layout.game.width;
      const px = 28;
      const pw = w - 56;
      const ph = 38;
      const py = 660;

      let accent = '#47b881';
      let line = t(this.actors.length ? 'All specialist roles in standby · Ready for dispatch' : 'Agent telemetry unavailable');
      if (this.activeSummary) {
        accent = '#57b1ff';
        const a = this.activeSummary;
        const parts = [
          t(a.name),
          t(a.office_label),
          a.project ? t('Project:') + ' ' + a.project : null,
          a.elapsed_seconds != null ? formatElapsed(a.elapsed_seconds) : null,
          a.model ? a.model : null,
          t('Turns {0} / Reqs {1}', a.agent_turns || 0, a.model_requests || 0),
        ].filter(Boolean);
        line = parts.join('   ·   ');
      } else {
        const waiting = this.actors.find(a => a.office_state === 'waiting_for_approval');
        const failed = this.actors.find(a => a.office_state === 'failed');
        const paused = this.actors.find(a => a.office_state === 'paused');
        const unknown = this.actors.length && this.actors.every(a => a.office_state === 'unknown');
        if (failed) {
          accent = '#e05252';
          line = t('{0} · Failed ({1})', t(failed.name), failed.detail);
        } else if (waiting) {
          accent = '#f0ab00';
          line = t('{0} · Waiting for human SHA-256 approval', t(waiting.name));
        } else if (paused) {
          accent = '#939ee0';
          line = t('Project paused · Worker will not dispatch new stages');
        } else if (unknown) {
          accent = '#71859c';
          line = t('Telemetry offline or unknown · Confirm local worker service');
        }
      }

      // SAP GUI Bottom Status Strip
      ctx.fillStyle = '#152f4b';
      roundRectPath(ctx, px, py, pw, ph, 3);
      ctx.fill();
      ctx.strokeStyle = '#305477';
      ctx.lineWidth = 1;
      roundRectPath(ctx, px + 0.5, py + 0.5, pw - 1, ph - 1, 3);
      ctx.stroke();

      // Left status bar
      ctx.fillStyle = accent;
      ctx.fillRect(px + 1, py + 1, 4, ph - 2);

      // Status dot + text
      ctx.fillStyle = accent;
      ctx.beginPath();
      ctx.arc(px + 20, py + ph / 2, 4, 0, Math.PI * 2);
      ctx.fill();

      ctx.fillStyle = '#e6eef7';
      ctx.font = '600 12.5px ' + FONT_MONO;
      ctx.textAlign = 'left';
      ctx.fillText(line, px + 34, py + 23.5, pw - 210);

      // Right operational count readout
      const online = this.actors.filter(a => (a.office_state || 'unknown') !== 'unknown').length;
      const rightText = this.actors.length ? t('{0}/{1} ROLES READY', online, this.actors.length) : t('NO TELEMETRY');
      ctx.font = '600 11px ' + FONT_MONO;
      ctx.fillStyle = '#8fa4bc';
      ctx.textAlign = 'right';
      ctx.fillText(rightText, px + pw - 14, py + 23);
      ctx.textAlign = 'left';
    }

    render() {
      const ctx = this.ctx;
      const { width, height } = this.layout.game;
      ctx.imageSmoothingEnabled = true;
      ctx.drawImage(this.floor, 0, 0, width, height);
      const sorted = [...this.actors].sort((a, b) => {
        const pa = this.positions.get(a.agentId) || { y: 0 };
        const pb = this.positions.get(b.agentId) || { y: 0 };
        return pa.y - pb.y;
      });
      for (const actor of sorted) {
        const pos = this.positions.get(actor.agentId) || zoneFor(actor, this.layout);
        this.drawAvatar(ctx, actor, pos);
      }
      this.drawPlaque(ctx);
    }
  }

  window.ASRLabVirtualOffice = VirtualOffice;
})();
