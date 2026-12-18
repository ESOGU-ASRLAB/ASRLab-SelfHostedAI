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
      case 'idle':
        return { x: 558 + col * 98, y: 210 + row * 95 };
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

  function fill(ctx, color, x, y, w, h) {
    ctx.fillStyle = color;
    ctx.fillRect(Math.round(x), Math.round(y), w, h);
  }

  function cabinet(ctx, x, y, w, h, face, edge) {
    fill(ctx, '#08100e85', x + 6, y + 7, w, h);
    fill(ctx, face, x, y, w, h);
    fill(ctx, edge, x, y, w, 6);
    fill(ctx, '#0e1818', x + w - 4, y + 6, 4, h - 6);
  }

  function plant(ctx, x, y) {
    fill(ctx, '#855f46', x + 5, y + 20, 16, 12);
    fill(ctx, '#b4825d', x + 3, y + 18, 20, 5);
    fill(ctx, '#497658', x + 11, y + 4, 4, 15);
    fill(ctx, '#5d976b', x + 3, y + 1, 11, 11);
    fill(ctx, '#84aa67', x + 15, y + 4, 9, 11);
    fill(ctx, '#427c64', x - 1, y + 10, 7, 7);
  }

  function deskAt(ctx, x, y, w, color, dual = false) {
    fill(ctx, '#080e0c80', x + 8, y + 10, w, 22);
    fill(ctx, '#292922', x + 6, y + 10, 7, 18);
    fill(ctx, '#292922', x + w - 16, y + 10, 7, 18);
    cabinet(ctx, x, y, w, 15, '#715741', '#9d7958');
    for (const offset of dual ? [16, 60] : [21]) {
      const mx = x + offset;
      fill(ctx, '#202d2c', mx + 13, y - 5, 12, 7);
      cabinet(ctx, mx, y - 25, 37, 22, '#1b292b', '#45585a');
      fill(ctx, '#2d4748', mx + 3, y - 21, 28, 13);
      fill(ctx, color, mx + 6, y - 18, 21, 2);
      fill(ctx, '#89a29a', mx + 6, y - 14, 14, 2);
    }
    cabinet(ctx, x + w * .59, y + 27, 26, 18, '#3d5652', '#659087');
    fill(ctx, '#172320', x + w * .59 + 8, y + 44, 10, 5);
  }

  function board(ctx, x, y, w, color) {
    cabinet(ctx, x, y, w, 34, '#899c97', '#acbdb4');
    fill(ctx, '#d0d9c9', x + 4, y + 6, w - 11, 22);
    fill(ctx, color, x + 10, y + 10, 38, 3);
    fill(ctx, '#748b82', x + 10, y + 16, w * .6, 2);
    fill(ctx, '#748b82', x + 10, y + 21, w * .45, 2);
  }

  function rack(ctx, x, y) {
    cabinet(ctx, x, y, 53, 100, '#203235', '#3f5759');
    for (let unit = 0; unit < 5; unit += 1) {
      const uy = y + 12 + unit * 16;
      fill(ctx, '#324b4c', x + 5, uy, 39, 10);
      fill(ctx, unit % 2 ? '#7c9b6a' : '#699f9e', x + 9, uy + 3, 4, 3);
      fill(ctx, '#4a6262', x + 17, uy + 3, 19, 3);
    }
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
      const movement = Math.min(now - this.lastFrame, 60) * .24;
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
      fill(ctx, '#101918', 0, 0, w, h);
      fill(ctx, '#202c2a', 0, 0, w, 55);
      fill(ctx, '#446057', 0, 52, w, 4);
      fill(ctx, '#141f1e', 10, 65, w - 20, 576);
      const zones = [
        [30, 84, 470, 175, 'PLANNING & ARCHITECTURE', '#20313a', '#3c5e6a'],
        [30, 274, 470, 195, 'CODING, READING & DOCUMENTATION', '#20392f', '#4b7562'],
        [30, 484, 470, 145, 'QA TESTING & SECURITY LAB', '#352f24', '#756245'],
        [520, 84, 390, 350, 'LOUNGE · IDLE / PAUSED', '#233834', '#45645c'],
        [520, 452, 390, 177, 'HUMAN APPROVAL GATE', '#373222', '#78673b'],
        [930, 84, 320, 245, 'DEVOPS SERVER ROOM', '#23363b', '#486872'],
        [930, 344, 320, 285, 'ALERT & RECONCILIATION BAY', '#37292b', '#765153'],
      ];
      for (const [x, y, width, height, title, color, edge] of zones) {
        fill(ctx, '#080e0d90', x + 3, y + 6, width + 3, height + 1);
        fill(ctx, '#101e1c', x, y, width, height);
        fill(ctx, color, x + 3, y + 31, width - 6, height - 35);
        for (let j = 32; j + 14 < height - 3; j += 17) {
          for (let i = 4; i + 24 < width - 3; i += 27) {
            fill(ctx, (i + j) % 5 ? '#09141022' : '#e1ece00e', x + i, y + j, 24, 14);
          }
        }
        fill(ctx, edge, x + 2, y + 27, width - 4, 3);
        fill(ctx, '#95b2a555', x + 3, y + height - 3, width - 6, 2);
        ctx.font = 'bold 15px monospace';
        ctx.fillStyle = '#d2e1da';
        ctx.fillText(title, x + 11, y + 21);
      }

      board(ctx, 143, 118, 214, '#4d868c');
      deskAt(ctx, 46, 200, 94, '#70a8b1');
      deskAt(ctx, 385, 188, 94, '#97acd2');
      plant(ctx, 454, 126);

      const dx = this.layout.furniture.desk.x;
      deskAt(ctx, dx - 68, this.layout.furniture.desk.y, 138, '#88ad85', true);
      deskAt(ctx, 357, 386, 122, '#c49aa8');
      deskAt(ctx, 51, 379, 86, '#81a49c');
      cabinet(ctx, 378, 309, 98, 40, '#453e30', '#836e4e');
      for (let i = 0; i < 7; i++) {
        fill(ctx, ['#a77f70', '#8d9c73', '#738f90'][i % 3], 384 + i * 11, 319 + i % 2 * 4, 8, 21 - i % 2 * 4);
      }
      plant(ctx, 49, 310);
      deskAt(ctx, 103, 578, 150, '#bca66a', true);
      deskAt(ctx, 313, 578, 150, '#b49db7', true);

      cabinet(ctx, 570, 131, 264, 44, '#34534b', '#699187');
      fill(ctx, '#5c8276', 579, 144, 247, 13);
      fill(ctx, '#42655b', 674, 165, 58, 23);
      cabinet(ctx, 746, 359, 108, 48, '#493d31', '#927156');
      cabinet(ctx, 762, 335, 27, 28, '#384845', '#738c86');
      fill(ctx, '#bf9e72', 773, 349, 8, 7);
      plant(ctx, 865, 133);
      plant(ctx, 538, 377);

      deskAt(ctx, 565, 572, 295, '#c2ab68', true);
      board(ctx, 609, 489, 180, '#ad9461');
      for (let i = 0; i < 4; i++) rack(ctx, 946 + i * 70, 127);
      deskAt(ctx, 950, 268, 144, '#79a8a9', true);
      plant(ctx, 1203, 265);

      board(ctx, 1043, 382, 178, '#ae7c79');
      deskAt(ctx, 1098, 551, 130, '#ba8680', true);
      cabinet(ctx, 947, 544, 64, 53, '#46373a', '#78535c');
      fill(ctx, '#c18c7a', 962, 560, 30, 3);

      ctx.font = 'bold 20px system-ui, sans-serif';
      ctx.fillStyle = '#d8eae1';
      ctx.fillText('ASRLab · Local engineering office', 30, 34);
      ctx.font = '14px monospace';
      ctx.textAlign = 'right';
      ctx.fillStyle = '#acc2b8';
      ctx.fillText('OpenClaw workspace', w - 30, 33);
      ctx.textAlign = 'left';
    }

    drawAvatar(ctx, actor, pos) {
      const meta = ROLE_META[actor.agentId] || { short: 'AGT', color: '#9bc4b5', accent: '#2b473f' };
      const state = actor.office_state || 'unknown';
      const active = ACTIVE_STATES.has(state);
      const stateColor = STATE_COLORS[state] || '#828d8a';
      const walking = pos.moving && !this.reducedMotion;
      const stride = walking ? Math.floor(this.frame / 3) % 2 * 4 : 0;
      const bob = walking ? stride / 2 : (active && !this.reducedMotion ? Math.round(Math.sin(this.frame * .22) * 2) : 0);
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

      // Alternate feet while moving between reported activity zones.
      fill(ctx, '#16221f', x - 8, y + 21, 6, 7 + stride);
      fill(ctx, '#16221f', x + 2, y + 21, 6, 11 - stride);

      ctx.fillStyle = state === 'unknown' ? '#495452' : meta.accent;
      ctx.fillRect(x - 14, y + 4, 28, 20);
      ctx.fillStyle = state === 'unknown' ? '#6d7a77' : meta.color;
      ctx.fillRect(x - 10, y + 7, 20, 14);

      // Arms (animate slightly when active)
      const armOffset = walking ? stride : active && !this.reducedMotion ? (Math.floor(this.frame / 4) % 2) * 3 : 0;
      ctx.fillStyle = state === 'unknown' ? '#586361' : meta.color;
      ctx.fillRect(x - 19, y + 6 - armOffset, 5, 13);
      ctx.fillRect(x + 14, y + 6 - (active || walking ? (4 - armOffset) : 0), 5, 13);

      // Head
      const skin = ['#e0ad88', '#b37b5a', '#deb28d', '#bd896d', '#996957', '#c9997c', '#ab7258', '#e2b49a'];
      ctx.fillStyle = state === 'unknown' ? '#8c9694' : skin[meta.seat] || '#dfb391';
      ctx.fillRect(x - 12, y - 18, 24, 22);
      // Role cap / visor band
      ctx.fillStyle = stateColor;
      ctx.fillRect(x - 13, y - 21, 26, 6);
      // Eyes
      ctx.fillStyle = '#121c1b';
      ctx.fillRect(x - 7, y - 9, 4, 4);
      ctx.fillRect(x + 3, y - 9, 4, 4);

      // Role badge pill below feet
      // The status cards below expose full names. Canvas labels stay readable at native size.
      const names = { main: 'Orchestrator', requirements: 'Requirements', architect: 'Architect',
        developer: 'Developer', qa: 'QA', security: 'Security', devops: 'DevOps', documentation: 'Docs' };
      const pillLabel = actor.controller_driven ? 'CTRL' : names[actor.agentId] || meta.short;
      const pillBorder = actor.controller_driven ? '#6ec6b8' : stateColor;
      ctx.font = 'bold 14px monospace';
      const labelWidth = Math.min(99, ctx.measureText(pillLabel).width + 10);
      const labelX = Math.max(labelWidth / 2 + 4, Math.min(this.canvas.width - labelWidth / 2 - 4, x));
      ctx.fillStyle = '#0e1716';
      ctx.fillRect(labelX - labelWidth / 2, Math.round(pos.y) + 31, labelWidth, 19);
      ctx.strokeStyle = pillBorder;
      ctx.lineWidth = 1.5;
      ctx.strokeRect(labelX - labelWidth / 2, Math.round(pos.y) + 31, labelWidth, 19);
      ctx.fillStyle = actor.controller_driven ? '#9ff2e2' : '#eaf4f0';
      ctx.textAlign = 'center';
      ctx.fillText(pillLabel, labelX, Math.round(pos.y) + 45, labelWidth - 5);

      // Status bubble for active, waiting, paused, failed
      if (active || state === 'waiting_for_approval' || state === 'failed' || state === 'paused') {
        const elapsed = formatElapsed(actor.elapsed_seconds);
        const label = (actor.office_label || actor.detail) + (elapsed ? ' · ' + elapsed : '');
        ctx.font = 'bold 15px system-ui, sans-serif';
        const tw = Math.max(76, Math.min(300, ctx.measureText(label).width + 18));
        const bx = Math.max(12, Math.min(this.layout.game.width - tw - 12, x - tw / 2));
        const by = y - 48;
        ctx.fillStyle = '#0e1716';
        ctx.fillRect(bx, by, tw, 22);
        ctx.strokeStyle = stateColor;
        ctx.lineWidth = 1.5;
        ctx.strokeRect(bx, by, tw, 22);
        ctx.fillStyle = stateColor;
        ctx.fillText(label, bx + tw / 2, by + 16, tw - 12);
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

      let line = this.actors.length ? 'No active role reported' : 'Agent telemetry unavailable';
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
      ctx.fillText(line, p.x, p.y + 5, pw - 24);
      ctx.textAlign = 'left';
    }

    render() {
      const ctx = this.ctx;
      const { width, height } = this.layout.game;
      ctx.imageSmoothingEnabled = false;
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
