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
