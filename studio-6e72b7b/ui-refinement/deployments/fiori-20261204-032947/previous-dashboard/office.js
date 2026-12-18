'use strict';
/*
 * ASRLab Local Virtual Office Renderer
 * Reuses MIT-licensed room layout coordinates from dashboard/vendor/star-office/layout.js
 * (ringhyacinth/Star-Office-UI @ f29c107e9728a72f2635f10b4e8203b29b37221d).
 * All pixel-art avatars, furniture, and room graphics below are original lightweight
 * Canvas drawings created locally for this workspace (zero non-commercial artwork,
 * zero external CDN dependencies, zero artificial activity).
 */
(function () {
  const ROLE_META = {
    main:          { short: 'ORC', color: '#7ee7c7', accent: '#235c4b', seat: 0 },
    requirements:  { short: 'REQ', color: '#8cc8ff', accent: '#244a73', seat: 1 },
    architect:     { short: 'ARC', color: '#c4a7ff', accent: '#483473', seat: 2 },
    developer:     { short: 'DEV', color: '#c9f793', accent: '#3d5e21', seat: 3 },
    qa:            { short: 'QA',  color: '#ffd580', accent: '#6b4f1b', seat: 4 },
    security:      { short: 'SEC', color: '#ff9e9e', accent: '#6e2828', seat: 5 },
    devops:        { short: 'OPS', color: '#7de3f4', accent: '#1e5863', seat: 6 },
    documentation: { short: 'DOC', color: '#f2b8e8', accent: '#632e5a', seat: 7 },
  };

  const ACTIVE_STATES = new Set([
    'planning', 'reading', 'coding', 'testing', 'reviewing', 'packaging', 'documenting'
  ]);

  const STATE_COLORS = {
    idle: '#738c84',
    planning: '#8cc8ff',
    reading: '#a6e3ff',
    coding: '#c9f793',
    testing: '#ffd580',
    reviewing: '#ffb380',
    packaging: '#7de3f4',
    documenting: '#f2b8e8',
    waiting_for_approval: '#ffe07d',
    paused: '#9db4d9',
    failed: '#ff7d70',
    unknown: '#828d8a',
  };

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
      plaque: { x: 640, y: 684, width: 620, height: 42 },
    };
  }

  function zoneFor(actor, layout) {
    const seat = (ROLE_META[actor.agentId] || { seat: 0 }).seat;
    const col = seat % 4;
    const row = Math.floor(seat / 4);
    const s = actor.office_state || 'unknown';
    switch (s) {
      case 'planning':
        return { x: 170 + (seat % 3) * 115, y: 210 };
      case 'reading':
        return { x: 220 + (seat % 2) * 120, y: 325 };
      case 'coding':
        return { x: layout.furniture.desk.x + 15, y: layout.furniture.desk.y - 35 };
      case 'testing':
        return { x: 190, y: 550 };
      case 'reviewing':
        return { x: 385, y: 550 };
      case 'packaging':
        return { x: layout.furniture.serverroom.x - 10, y: layout.furniture.serverroom.y + 135 };
      case 'documenting':
        return { x: 430, y: 345 };
      case 'waiting_for_approval':
        return { x: layout.areas.door.x - 105 + (seat % 4) * 70, y: layout.areas.door.y - 10 };
      case 'failed':
        return { x: layout.areas.error.x - 45 + (seat % 3) * 55, y: layout.areas.error.y + 255 };
      case 'paused':
        return { x: 565 + col * 85, y: 210 + row * 95 };
      case 'idle':
        return { x: 565 + col * 85, y: 210 + row * 95 };
      default:
        return { x: 540 + col * 68, y: 540 + row * 48 };
    }
  }

  function formatElapsed(sec) {
    if (!Number.isFinite(sec) || sec < 0) return '';
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return m > 0 ? m + 'm ' + String(s).padStart(2, '0') + 's' : s + 's';
  }

  class VirtualOffice {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.layout = getLayout();
      this.canvas.width = this.layout.game.width;
      this.canvas.height = this.layout.game.height;
      this.actors = [];
      this.positions = new Map();
      this.activeSummary = null;
      this.reducedMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      this.frame = 0;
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

    loop() {
      this.frame += 1;
      for (const pos of this.positions.values()) {
        if (!this.reducedMotion) {
          pos.x += (pos.tx - pos.x) * 0.12;
          pos.y += (pos.ty - pos.y) * 0.12;
          if (Math.abs(pos.tx - pos.x) < 0.5) pos.x = pos.tx;
          if (Math.abs(pos.ty - pos.y) < 0.5) pos.y = pos.ty;
        }
      }
      this.render();
      if (!this.reducedMotion) requestAnimationFrame(this.loop);
    }

    drawRoom(ctx, w, h) {
      // Base floor
      ctx.fillStyle = '#111a19';
      ctx.fillRect(0, 0, w, h);

      // Subtle floor grid tiles
      ctx.strokeStyle = '#192725';
      ctx.lineWidth = 1;
      for (let x = 0; x <= w; x += 40) {
        ctx.beginPath(); ctx.moveTo(x, 60); ctx.lineTo(x, h); ctx.stroke();
      }
      for (let y = 60; y <= h; y += 40) {
        ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
      }

      // Top wall band
      ctx.fillStyle = '#192624';
      ctx.fillRect(0, 0, w, 64);
      ctx.fillStyle = '#2d433d';
      ctx.fillRect(0, 62, w, 4);

      // Room zones
      const zones = [
        { x: 30,  y: 84,  w: 470, h: 175, title: 'PLANNING & ARCHITECTURE', color: '#1b2b33', border: '#2e4e5c' },
        { x: 30,  y: 274, w: 470, h: 195, title: 'CODING, READING & DOCS', color: '#1a2c24', border: '#315443' },
        { x: 30,  y: 484, w: 470, h: 145, title: 'QA TESTING & SECURITY LAB', color: '#27241b', border: '#544a2d' },
        { x: 520, y: 84,  w: 390, h: 350, title: 'LOUNGE · IDLE / PAUSED', color: '#172322', border: '#2e423e' },
        { x: 520, y: 452, w: 390, h: 177, title: 'HUMAN APPROVAL GATE', color: '#262319', border: '#5e5229' },
        { x: 930, y: 84,  w: 320, h: 245, title: 'DEVOPS SERVER ROOM', color: '#152429', border: '#2a4c57' },
        { x: 930, y: 344, w: 320, h: 285, title: 'ALERT & RECONCILIATION BAY', color: '#2b1b1b', border: '#5e3230' },
      ];
      for (const z of zones) {
        ctx.fillStyle = z.color;
        ctx.fillRect(z.x, z.y, z.w, z.h);
        ctx.strokeStyle = z.border;
        ctx.lineWidth = 2;
        ctx.strokeRect(z.x, z.y, z.w, z.h);
        ctx.fillStyle = '#97b2aa';
        ctx.font = 'bold 12px monospace';
        ctx.fillText(z.title, z.x + 12, z.y + 20);
      }

      // Furniture: Whiteboard in Planning
      ctx.fillStyle = '#253942';
      ctx.fillRect(150, 108, 220, 42);
      ctx.strokeStyle = '#6da6c7';
      ctx.strokeRect(150, 108, 220, 42);
      ctx.fillStyle = '#8cc8ff';
      ctx.fillRect(164, 120, 68, 5);
      ctx.fillRect(164, 132, 118, 5);

      // Furniture: Developer Desk (LAYOUT.furniture.desk)
      const dx = this.layout.furniture.desk.x;
      const dy = this.layout.furniture.desk.y;
      ctx.fillStyle = '#3c2e22';
      ctx.fillRect(dx - 70, dy - 16, 140, 34);
      ctx.fillStyle = '#574331';
      ctx.fillRect(dx - 66, dy - 12, 132, 10);
      // Monitor on desk
      ctx.fillStyle = '#1b2629';
      ctx.fillRect(dx - 24, dy - 38, 48, 24);
      const devActive = this.actors.some(a => a.office_state === 'coding' || a.office_state === 'reading');
      ctx.fillStyle = devActive ? '#c9f793' : '#2d4540';
      ctx.fillRect(dx - 20, dy - 34, 40, 16);

      // Furniture: Documentation Desk
      ctx.fillStyle = '#3c2e22';
      ctx.fillRect(365, 375, 115, 30);
      ctx.fillStyle = '#f2b8e8';
      ctx.fillRect(410, 382, 26, 14);

      // Furniture: QA & Security Benches
      ctx.fillStyle = '#332f23';
      ctx.fillRect(115, 575, 140, 26);
      ctx.fillRect(315, 575, 140, 26);

      // Furniture: Lounge Sofa & Coffee Machine (LAYOUT.furniture.sofa & coffeeMachine)
      ctx.fillStyle = '#2b4740';
      ctx.fillRect(555, 126, 320, 34);
      ctx.fillStyle = '#3b6157';
      ctx.fillRect(560, 132, 310, 18);
      // Coffee station
      const cx = this.layout.furniture.coffeeMachine.x;
      const cy = this.layout.furniture.coffeeMachine.y;
      ctx.fillStyle = '#2a3335';
      ctx.fillRect(cx - 24, cy - 26, 48, 36);
      ctx.fillStyle = '#c89b6b';
      ctx.fillRect(cx - 10, cy - 12, 20, 14);

      // Furniture: Approval Gate Counter
      ctx.fillStyle = '#473e22';
      ctx.fillRect(555, 575, 320, 22);
      ctx.fillStyle = '#ffe07d';
      ctx.font = 'bold 11px monospace';
      ctx.fillText('SHA-256 REVIEW COUNTER', 636, 590);

      // Furniture: Server Racks (LAYOUT.furniture.serverroom)
      const sx = this.layout.furniture.serverroom.x;
      const sy = this.layout.furniture.serverroom.y;
      const opsActive = this.actors.some(a => a.office_state === 'packaging');
      for (let i = 0; i < 3; i++) {
        const rx = sx - 65 + i * 70;
        ctx.fillStyle = '#1b2b30';
        ctx.fillRect(rx, sy - 22, 54, 96);
        ctx.strokeStyle = '#3c5d66';
        ctx.strokeRect(rx, sy - 22, 54, 96);
        for (let led = 0; led < 4; led++) {
          const blink = opsActive && ((Math.floor(this.frame / 10) + i + led) % 2 === 0);
          ctx.fillStyle = blink ? '#7de3f4' : '#2d4d52';
          ctx.fillRect(rx + 8, sy - 10 + led * 20, 38, 8);
        }
      }

      // Header title inside canvas wall
      ctx.fillStyle = '#d7ebe4';
      ctx.font = 'bold 18px system-ui, sans-serif';
      ctx.fillText('ASRLab Local Engineering Office', 30, 40);
      ctx.fillStyle = '#8fb0a5';
      ctx.font = '13px monospace';
      ctx.textAlign = 'right';
      ctx.fillText('8 OpenClaw Roles · Real Controller State · Loopback Only', w - 30, 40);
      ctx.textAlign = 'left';
    }

    drawAvatar(ctx, actor, pos) {
      const meta = ROLE_META[actor.agentId] || { short: 'AGT', color: '#9bc4b5', accent: '#2b473f' };
      const state = actor.office_state || 'unknown';
      const active = ACTIVE_STATES.has(state);
      const stateColor = STATE_COLORS[state] || '#828d8a';
      const bob = (active && !this.reducedMotion) ? Math.round(Math.sin(this.frame * 0.16 + meta.seat) * 3) : 0;
      const x = Math.round(pos.x);
      const y = Math.round(pos.y) + bob;

      // Ground shadow
      ctx.fillStyle = 'rgba(0,0,0,0.4)';
      ctx.beginPath();
      ctx.ellipse(x, Math.round(pos.y) + 26, 20, 7, 0, 0, Math.PI * 2);
      ctx.fill();

      // Active glow ring
      if (active || state === 'waiting_for_approval' || state === 'failed') {
        const pulse = this.reducedMotion ? 0.55 : 0.35 + 0.25 * Math.sin(this.frame * 0.12);
        ctx.strokeStyle = stateColor;
        ctx.globalAlpha = pulse;
        ctx.lineWidth = 3;
        ctx.beginPath();
        ctx.arc(x, y + 4, 29, 0, Math.PI * 2);
        ctx.stroke();
        ctx.globalAlpha = 1;
      }

      // Pixel-art torso
      ctx.fillStyle = state === 'unknown' ? '#495452' : meta.accent;
      ctx.fillRect(x - 14, y + 4, 28, 20);
      ctx.fillStyle = state === 'unknown' ? '#6d7a77' : meta.color;
      ctx.fillRect(x - 10, y + 7, 20, 14);

      // Arms (animate slightly when active)
      const armOffset = (active && !this.reducedMotion) ? ((Math.floor(this.frame / 8) % 2) * 3) : 0;
      ctx.fillStyle = state === 'unknown' ? '#586361' : meta.color;
      ctx.fillRect(x - 19, y + 6 - armOffset, 5, 13);
      ctx.fillRect(x + 14, y + 6 - (active ? (3 - armOffset) : 0), 5, 13);

      // Head
      ctx.fillStyle = state === 'unknown' ? '#8c9694' : '#f2dfcc';
      ctx.fillRect(x - 12, y - 18, 24, 22);
      // Role cap / visor band
      ctx.fillStyle = stateColor;
      ctx.fillRect(x - 13, y - 21, 26, 6);
      // Eyes
      ctx.fillStyle = '#121c1b';
      ctx.fillRect(x - 7, y - 9, 4, 4);
      ctx.fillRect(x + 3, y - 9, 4, 4);

      // Role badge pill below feet
      const pillLabel = actor.controller_driven ? 'CTRL' : meta.short;
      const pillBorder = actor.controller_driven ? '#6ec6b8' : stateColor;
      ctx.fillStyle = '#0e1716';
      ctx.fillRect(x - 24, Math.round(pos.y) + 29, 48, 16);
      ctx.strokeStyle = pillBorder;
      ctx.lineWidth = 1.5;
      ctx.strokeRect(x - 24, Math.round(pos.y) + 29, 48, 16);
      ctx.fillStyle = actor.controller_driven ? '#9ff2e2' : '#eaf4f0';
      ctx.font = 'bold 11px monospace';
      ctx.textAlign = 'center';
      ctx.fillText(pillLabel, x, Math.round(pos.y) + 41);

      // Status bubble for active, waiting, paused, failed
      if (active || state === 'waiting_for_approval' || state === 'failed' || state === 'paused') {
        const elapsed = formatElapsed(actor.elapsed_seconds);
        const label = (actor.office_label || actor.detail) + (elapsed ? ' · ' + elapsed : '');
        ctx.font = 'bold 11px system-ui, sans-serif';
        const tw = Math.max(76, ctx.measureText(label).width + 18);
        const bx = Math.max(12, Math.min(this.layout.game.width - tw - 12, x - tw / 2));
        const by = y - 48;
        ctx.fillStyle = '#0e1716';
        ctx.fillRect(bx, by, tw, 22);
        ctx.strokeStyle = stateColor;
        ctx.lineWidth = 1.5;
        ctx.strokeRect(bx, by, tw, 22);
        ctx.fillStyle = stateColor;
        ctx.fillText(label, bx + tw / 2, by + 15);
      }
      ctx.textAlign = 'left';
    }

    drawPlaque(ctx) {
      const p = this.layout.plaque;
      const pw = Math.max(p.width, 780);
      const px = p.x - pw / 2;
      const py = p.y - p.height / 2;
      ctx.fillStyle = '#0d1514';
      ctx.fillRect(px, py, pw, p.height);
      ctx.strokeStyle = '#334d46';
      ctx.lineWidth = 2;
      ctx.strokeRect(px, py, pw, p.height);

      let line = 'All 8 roles idle · Waiting for local task';
      if (this.activeSummary) {
        const a = this.activeSummary;
        const parts = [
          a.name,
          a.office_label,
          a.project ? 'Project: ' + a.project : null,
          a.elapsed_seconds != null ? formatElapsed(a.elapsed_seconds) : null,
          a.model ? a.model : null,
          'Turns ' + (a.agent_turns || 0) + ' / Reqs ' + (a.model_requests || 0),
        ].filter(Boolean);
        line = parts.join('  ·  ');
      } else {
        const waiting = this.actors.find(a => a.office_state === 'waiting_for_approval');
        const failed = this.actors.find(a => a.office_state === 'failed');
        const paused = this.actors.find(a => a.office_state === 'paused');
        const unknown = this.actors.length && this.actors.every(a => a.office_state === 'unknown');
        if (failed) line = failed.name + ' · Failed (' + failed.detail + ')';
        else if (waiting) line = waiting.name + ' · Waiting for human SHA-256 approval';
        else if (paused) line = 'Project paused · Worker will not dispatch new stages';
        else if (unknown) line = 'Telemetry offline or unknown · Confirm local worker service';
      }
      ctx.fillStyle = '#d7ebe4';
      ctx.font = 'bold 13px monospace';
      ctx.textAlign = 'center';
      ctx.fillText(line, p.x, p.y + 5);
      ctx.textAlign = 'left';
    }

    render() {
      const ctx = this.ctx;
      const { width, height } = this.layout.game;
      ctx.imageSmoothingEnabled = false;
      this.drawRoom(ctx, width, height);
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
