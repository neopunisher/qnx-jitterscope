"""Self-contained HTML report: summary, blame chains and a zoomable per-CPU timeline."""
from __future__ import annotations

import html
import json
import os

from .analyze import Analysis, fmt_ns
from .kev import STATES

STATE_GROUP = {1: "run", 2: "ready", 13: "mutex", 4: "msg", 6: "msg", 5: "idle"}


def _interesting(an: Analysis):
    """RT thread first, then lock owners / servers / culprits that appear in blame chains."""
    keys = [an.rt]
    roles = {an.rt: "task"}

    def walk(node):
        for b in node["blocked"]:
            k = b.get("owner") or b.get("server")
            if k and k not in roles:
                roles[k] = "owner" if b["kind"] == "mutex" else "server"
                keys.append(k)
            if b.get("chain"):
                walk(b["chain"])

    for c in an.misses:
        if c.blame:
            walk(c.blame["node"])
            cul = c.blame.get("culprit")
            if cul and cul not in roles:
                roles[cul] = "culprit"
                keys.append(cul)
    # also the evidence path: an owner/server seen in on-time cycles (inherit / msg scenarios)
    if len(keys) == 1:
        from .analyze import explain_thread
        for c in an.cycles[:200]:
            walk(explain_thread(an.model, an.rt, c.release, c.end, depth=3))
            if len(keys) > 1:
                break
    return keys[:8], roles


def build_data(an: Analysis, su: dict, path: str) -> dict:
    m = an.model
    tr = m.tr
    t0 = m.t_start
    us = lambda t: round((t - t0) * 1e6 / tr.cycles_per_sec, 2)
    keys, roles = _interesting(an)
    tid_index = {}
    threads = []

    def tidx(k, prio=None):
        if k not in tid_index:
            tid_index[k] = len(threads)
            th = m.threads.get(k)
            threads.append({"label": m.label(k), "pid": k[0], "tid": k[1], "base": m.base_prio(k),
                            "role": roles.get(k, "kernel" if k[0] == 1 else ""),
                            "idle": m.is_idle(k)})
        return tid_index[k]

    for k in keys:
        tidx(k)
    cpus = []
    for cpu in range(tr.ncpu):
        segs = []
        ts = m.cpu_t.get(cpu, [])
        for i, s in enumerate(ts):
            k = m.cpu_who[cpu][i]
            if m.is_idle(k):
                continue
            e = ts[i + 1] if i + 1 < len(ts) else m.t_end
            segs.append([us(s), us(e), tidx(k), m.cpu_prio[cpu][i]])
        cpus.append(segs)
    lanes = []
    for k in keys:
        th = m.threads.get(k)
        segs = []
        if th:
            for i, s in enumerate(th.t):
                e = th.t[i + 1] if i + 1 < len(th.t) else m.t_end
                segs.append([us(s), us(e), th.state[i], th.prio[i], th.cpu[i]])
        lanes.append({"thread": tid_index[k], "segs": segs})
    cycles = [[c.n, us(c.release), us(c.end), round(c.resp_ns / 1e3, 1), 1 if c.miss else 0] for c in an.cycles]
    misses = []
    for c in sorted(an.misses, key=lambda c: -c.late_ns)[:300]:
        if not c.blame:
            continue
        from .text import Style, chain_lines
        misses.append({"cycle": c.n, "t0": us(c.release), "t1": us(c.end), "dl": us(c.deadline),
                       "late": fmt_ns(c.late_ns), "late_ns": c.late_ns, "title": c.blame["title"],
                       "cat": c.blame["category"], "text": c.blame["text"], "fix": c.blame["fix"],
                       "chain": "\n".join(chain_lines(m, c.blame["node"], Style(False), ""))})
    h = tr.header
    return {
        "file": os.path.basename(path), "sys": f"{h.get('SYSNAME', '')} {h.get('SYS_RELEASE', '')}",
        "node": h.get("NODENAME", ""), "date": h.get("DATE", ""), "ncpu": tr.ncpu,
        "events": len(tr.events), "dur": us(m.t_end), "threads": threads, "cpus": cpus, "lanes": lanes,
        "cycles": cycles, "misses": misses, "summary": {k: v for k, v in su.items() if k != "evidence"},
        "evidence": su["evidence"], "states": {str(k): v for k, v in STATES.items()},
        "period_us": an.period_ns / 1e3, "deadline_us": an.deadline_ns / 1e3,
        "rt_label": m.label(an.rt) if an.rt else "", "scenario": an.scenario,
    }


def write_html(an: Analysis, su: dict, path: str, out: str):
    data = build_data(an, su, path)
    doc = TEMPLATE.replace("/*DATA*/null", json.dumps(data, separators=(",", ":")))
    doc = doc.replace("{{TITLE}}", html.escape(f"jitterscope · {data['file']}"))
    with open(out, "w") as f:
        f.write(doc)


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{TITLE}}</title>
<style>
:root{--bg:#0d1117;--panel:#161b22;--line:#30363d;--fg:#e6edf3;--dim:#8b949e;--red:#f85149;--grn:#3fb950;
--yel:#d29922;--mag:#db61a2;--blu:#58a6ff;--org:#f0883e;font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font-size:14px}
header{padding:18px 24px 8px;border-bottom:1px solid var(--line)}
h1{font-size:20px;margin:0 0 4px;letter-spacing:.5px}h1 b{color:var(--grn)}
.meta{color:var(--dim);font-size:12.5px}
.kpis{display:flex;gap:12px;padding:14px 24px;flex-wrap:wrap}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px 16px;min-width:140px}
.kpi .v{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}.kpi .l{color:var(--dim);font-size:12px}
.bad{color:var(--red)}.good{color:var(--grn)}
main{display:grid;grid-template-columns:minmax(0,1fr) 460px;gap:16px;padding:0 24px 24px}
section{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin-bottom:16px}
section h2{font-size:13px;text-transform:uppercase;letter-spacing:1px;color:var(--dim);margin:0 0 10px}
table{border-collapse:collapse;width:100%}td,th{padding:5px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--dim);font-weight:500;font-size:12px}td.n{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
#tl{width:100%;display:block;cursor:grab;border-radius:4px}#tl:active{cursor:grabbing}
#rc{width:100%;height:150px;display:block;cursor:pointer}
.tools{display:flex;gap:8px;align-items:center;margin-bottom:8px;flex-wrap:wrap}
button{background:#21262d;color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:4px 10px;cursor:pointer;font-size:12.5px}
button:hover{border-color:var(--dim)}.hint{color:var(--dim);font-size:12px}
.miss{padding:8px 10px;border:1px solid var(--line);border-radius:6px;margin-bottom:8px;cursor:pointer}
.miss:hover,.miss.sel{border-color:var(--red);background:#1c1416}
.miss .h{display:flex;justify-content:space-between;font-weight:600}.miss .h span:last-child{color:var(--red)}
.miss .c{color:var(--dim);font-size:12px;margin-top:2px}
#detail{white-space:pre-wrap;font-size:13px;line-height:1.45}
#detail pre{background:#0d1117;border:1px solid var(--line);border-radius:6px;padding:8px;overflow:auto;font-size:12px;margin:8px 0}
#detail .fix{color:var(--grn)}
#tip{position:fixed;pointer-events:none;background:#1f2428;border:1px solid var(--line);border-radius:6px;padding:6px 9px;font-size:12px;display:none;max-width:420px;z-index:9;white-space:pre}
.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--dim);margin-top:8px}
.legend i{display:inline-block;width:11px;height:11px;border-radius:2px;margin-right:5px;vertical-align:-1px}
#missList{max-height:520px;overflow:auto}
.ev li{margin-bottom:4px}
</style></head><body>
<header><h1>JITTER<b>SCOPE</b> <span id="file" style="font-weight:400;color:var(--dim)"></span></h1><div class="meta" id="meta"></div></header>
<div class="kpis" id="kpis"></div>
<main><div>
<section><h2>Timeline</h2>
<div class="tools"><button id="fit">Fit all</button><button id="prev">◀ worst miss</button><button id="next">next miss ▶</button>
<span class="hint">wheel = zoom · drag = pan · click a miss to jump</span><span class="hint" id="span" style="margin-left:auto"></span></div>
<canvas id="tl"></canvas><div class="legend" id="legend"></div></section>
<section><h2>Response time per cycle <span class="hint">(red = deadline miss · dashed = deadline · click to zoom)</span></h2><canvas id="rc"></canvas></section>
<section><h2>Why the deadlines were missed</h2><table id="groups"></table></section>
<section><h2>What the task waited on (all cycles)</h2><ul class="ev" id="evid"></ul></section>
</div><div>
<section><h2>Selected miss</h2><div id="detail" class="hint">Click a miss.</div></section>
<section><h2>Misses (worst first)</h2><div id="missList"></div></section>
</div></main><div id="tip"></div>
<script>
const D=/*DATA*/null;
const $=id=>document.getElementById(id);
const fmt=us=>Math.abs(us)>=1000?(us/1000).toFixed(2)+' ms':Math.round(us)+' us';
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const S=D.summary;
$('file').textContent=D.file;
$('meta').textContent=`${D.sys} on ${D.node} · ${D.ncpu} CPUs · ${fmt(D.dur)} traced · ${D.events.toLocaleString()} events · task ${D.rt_label} · period ${fmt(D.period_us)} · deadline ${fmt(D.deadline_us)}`+(D.scenario?` · scenario ${D.scenario}`:'');
const k=(v,l,c)=>`<div class="kpi"><div class="v ${c||''}">${v}</div><div class="l">${l}</div></div>`;
$('kpis').innerHTML=k(S.cycles.toLocaleString(),'cycles')+k(S.misses,'deadline misses ('+S.miss_pct.toFixed(2)+'%)',S.misses?'bad':'good')
 +k(fmt(S.worst_late_ns/1e3),'worst lateness',S.misses?'bad':'')+k(fmt(S.p99_resp_ns/1e3),'p99 response')+k(fmt(S.typical_run_ns/1e3),'typical run time / cycle');
$('groups').innerHTML='<tr><th>misses</th><th>cause</th><th>culprit</th><th>worst</th><th>fix</th></tr>'+(S.groups.length?S.groups.map(g=>
 `<tr><td class="n bad">${g.count}</td><td>${esc(g.title)}</td><td>${esc(g.culprit||'')}</td><td class="n">${fmt(g.worst_late_ns/1e3)}</td><td class="hint">${esc(g.fix)}</td></tr>`).join(''):'<tr><td colspan=5 class="good">No deadline misses.</td></tr>');
const E=D.evidence,ev=[];
if(E.mutex_waits)ev.push(`Blocked on a mutex in ${E.mutex_waits} cycles (owner ${esc(E.mutex_owner)}); `+(E.mutex_inherited?`<span class="good">priority inheritance boosted the owner ${E.mutex_boost} in ${E.mutex_inherited}</span>`:`<span class="bad">owner never boosted (no priority inheritance)</span>`)+`; longest wait ${fmt(E.mutex_wait_max_ns/1e3)}`);
if(E.msg_waits)ev.push(`MsgSend to ${esc(E.msg_server)} in ${E.msg_waits} cycles; `+(E.msg_inherited*2>E.msg_waits?`<span class="good">server ran at the client's priority in ${E.msg_inherited}</span>`:`<span class="bad">server ran at its own priority ${E.msg_server_prio} (no inheritance)</span>`)+`; longest wait ${fmt(E.msg_wait_max_ns/1e3)}`);
if(E.preempted_cycles)ev.push(`Preempted (&gt;20 us READY) in ${E.preempted_cycles} cycles, longest ${fmt(E.preempt_max_ns/1e3)}`);
$('evid').innerHTML=ev.map(x=>'<li>'+x+'</li>').join('')||'<li class="hint">nothing notable</li>';

// ---------- colors
const T=D.threads;
const roleCol={task:'#3fb950',owner:'#f0883e',server:'#58a6ff',culprit:'#f85149'};
function hcol(i){const t=T[i];if(roleCol[t.role])return roleCol[t.role];if(t.base>=254)return '#6e7681';
 let h=0;for(const c of t.label)h=(h*31+c.charCodeAt(0))>>>0;return `hsl(${h%360},22%,${38+h%14}%)`;}
const stCol=s=>({1:'#3fb950',2:'#d29922',13:'#db61a2',4:'#a371f7',6:'#a371f7'})[s]||null;

// ---------- timeline
const cv=$('tl'),cx=cv.getContext('2d');const LH=26,LG=6,TOP=22,LEFT=170;
const lanes=[];D.cpus.forEach((s,i)=>lanes.push({kind:'cpu',name:'cpu'+i,segs:s}));
D.lanes.forEach(l=>lanes.push({kind:'th',name:T[l.thread].label,role:T[l.thread].role,segs:l.segs,ti:l.thread}));
let v0=0,v1=D.dur,dpr=window.devicePixelRatio||1,W=0,H=0,sel=null;
function size(){W=cv.clientWidth;H=TOP+lanes.length*(LH+LG)+14;cv.style.height=H+'px';cv.width=W*dpr;cv.height=H*dpr;cx.setTransform(dpr,0,0,dpr,0,0);draw();}
const X=t=>LEFT+(t-v0)/(v1-v0)*(W-LEFT-8);
function bs(a,t){let lo=0,hi=a.length;while(lo<hi){const m=(lo+hi)>>1;if(a[m][1]<t)lo=m+1;else hi=m;}return lo;}
function draw(){
 cx.clearRect(0,0,W,H);cx.font='12px ui-sans-serif,system-ui';cx.textBaseline='middle';
 const span=v1-v0;$('span').textContent='window '+fmt(span)+' @ '+fmt(v0);
 // grid
 const step=Math.pow(10,Math.floor(Math.log10(span/6)));const st=span/step>30?step*5:span/step>12?step*2:step;
 cx.strokeStyle='#21262d';cx.fillStyle='#8b949e';cx.lineWidth=1;
 for(let t=Math.ceil(v0/st)*st;t<v1;t+=st){const x=X(t);cx.beginPath();cx.moveTo(x,TOP-4);cx.lineTo(x,H-10);cx.stroke();cx.fillText(fmt(t),x+3,9);}
 // miss bands
 for(const m of D.misses){if(m.t1<v0||m.t0>v1)continue;const a=Math.max(X(m.t0),LEFT),b=Math.min(X(m.t1),W);
  cx.fillStyle=sel&&sel.cycle===m.cycle?'rgba(248,81,73,.22)':'rgba(248,81,73,.10)';cx.fillRect(a,TOP-4,Math.max(b-a,2),H-TOP-6);}
 lanes.forEach((L,i)=>{const y=TOP+i*(LH+LG);
  cx.fillStyle='#0d1117';cx.fillRect(LEFT,y,W-LEFT-8,LH);
  cx.fillStyle=L.kind==='cpu'?'#e6edf3':(roleCol[L.role]||'#e6edf3');cx.textAlign='right';
  cx.fillText((L.kind==='cpu'?L.name+'  (who ran)':L.name.slice(0,22)),LEFT-8,y+LH/2);cx.textAlign='left';
  const segs=L.segs;let i0=Math.max(bs(segs,v0)-1,0);let lastx=-1;
  for(let j=i0;j<segs.length&&segs[j][0]<v1;j++){const s=segs[j];
   const col=L.kind==='cpu'?hcol(s[2]):stCol(s[2]);if(!col)continue;
   let a=X(Math.max(s[0],v0)),b=X(Math.min(s[1],v1));if(b<LEFT)continue;a=Math.max(a,LEFT);
   if(b-a<0.6){if(Math.floor(a)===lastx)continue;b=a+0.6;}lastx=Math.floor(a);
   cx.fillStyle=col;cx.fillRect(a,y+2,b-a,LH-4);
   if(b-a>60){cx.fillStyle='#0d1117';const lab=L.kind==='cpu'?T[s[2]].label+' ·'+s[3]:(D.states[s[2]]||s[2])+' ·'+s[3];cx.fillText(lab.slice(0,Math.floor((b-a-8)/6.5)),a+4,y+LH/2);}}
 });
 // releases + deadlines when zoomed in
 if(span<D.period_us*40){for(const c of D.cycles){if(c[1]<v0-D.period_us||c[1]>v1)continue;const x=X(c[1]);
  cx.strokeStyle='rgba(88,166,255,.35)';cx.setLineDash([]);cx.beginPath();cx.moveTo(x,TOP-4);cx.lineTo(x,H-10);cx.stroke();
  const xd=X(c[1]+D.deadline_us);cx.strokeStyle='rgba(248,81,73,.55)';cx.setLineDash([3,3]);cx.beginPath();cx.moveTo(xd,TOP-4);cx.lineTo(xd,H-10);cx.stroke();cx.setLineDash([]);}}
}
function zoomTo(a,b){v0=Math.max(0,a);v1=Math.min(D.dur,b);if(v1-v0<5){const c=(v0+v1)/2;v0=c-2.5;v1=c+2.5;}draw();}
cv.addEventListener('wheel',e=>{e.preventDefault();const r=cv.getBoundingClientRect();const x=e.clientX-r.left;if(x<LEFT)return;
 const t=v0+(x-LEFT)/(W-LEFT-8)*(v1-v0);const f=Math.exp(e.deltaY*0.0015);zoomTo(t-(t-v0)*f,t+(v1-t)*f);},{passive:false});
let drag=null;cv.addEventListener('mousedown',e=>{drag={x:e.clientX,a:v0,b:v1};});
window.addEventListener('mouseup',()=>drag=null);
window.addEventListener('mousemove',e=>{if(drag){const d=(e.clientX-drag.x)/(W-LEFT-8)*(drag.b-drag.a);let a=drag.a-d,b=drag.b-d;if(a<0){b-=a;a=0;}if(b>D.dur){a-=b-D.dur;b=D.dur;}v0=a;v1=b;draw();}tip(e);});
const tipEl=$('tip');
function tip(e){const r=cv.getBoundingClientRect();const x=e.clientX-r.left,y=e.clientY-r.top;
 if(drag||x<LEFT||y<TOP||x>W||y>H||e.target!==cv){tipEl.style.display='none';return;}
 const li=Math.floor((y-TOP)/(LH+LG));const L=lanes[li];if(!L){tipEl.style.display='none';return;}
 const t=v0+(x-LEFT)/(W-LEFT-8)*(v1-v0);const j=bs(L.segs,t);const s=L.segs[j];
 if(!s||s[0]>t){tipEl.style.display='none';return;}
 tipEl.textContent=L.kind==='cpu'?`${L.name}: ${T[s[2]].label} (pid ${T[s[2]].pid} tid ${T[s[2]].tid}) prio ${s[3]}\n${fmt(s[0])} → ${fmt(s[1])}  (${fmt(s[1]-s[0])})`
  :`${L.name}: ${D.states[s[2]]||s[2]} at prio ${s[3]} (cpu${s[4]})\n${fmt(s[0])} → ${fmt(s[1])}  (${fmt(s[1]-s[0])})`;
 tipEl.style.display='block';tipEl.style.left=(e.clientX+14)+'px';tipEl.style.top=(e.clientY+12)+'px';}
// legend
const lg=[];T.forEach((t,i)=>{if(roleCol[t.role])lg.push(`<span><i style="background:${hcol(i)}"></i>${esc(t.label)} (${t.role}, prio ${t.base})</span>`)});
lg.push('<span><i style="background:#6e7681"></i>interrupt / kernel threads (prio 254-255)</span>');
lg.push('<span>task lanes: <i style="background:#3fb950"></i>RUNNING <i style="background:#d29922"></i>READY <i style="background:#db61a2"></i>MUTEX <i style="background:#a371f7"></i>SEND/REPLY</span>');
lg.push('<span><i style="background:rgba(88,166,255,.6)"></i>release <i style="background:rgba(248,81,73,.7)"></i>deadline (zoom in)</span>');
$('legend').innerHTML=lg.join('');
// misses list
function pick(m){sel=m;document.querySelectorAll('.miss').forEach(n=>n.classList.toggle('sel',+n.dataset.c===m.cycle));
 const pad=Math.max(D.period_us*1.5,(m.t1-m.t0)*0.25);zoomTo(m.t0-pad,m.t1+pad);
 $('detail').classList.remove('hint');
 $('detail').innerHTML=`<b>cycle ${m.cycle}</b> · <span class="bad">${esc(m.title)}</span>\n\n${esc(m.text)}\n<pre>${esc(m.chain)}</pre>`+(m.fix?`<span class="fix">fix: ${esc(m.fix)}</span>`:'');}
$('missList').innerHTML=D.misses.map(m=>`<div class="miss" data-c="${m.cycle}"><div class="h"><span>cycle ${m.cycle}</span><span>+${m.late}</span></div><div class="c">${esc(m.title)}</div></div>`).join('')||'<div class="good">No deadline misses.</div>';
document.querySelectorAll('.miss').forEach(n=>n.onclick=()=>pick(D.misses.find(m=>m.cycle===+n.dataset.c)));
let mi=0;const byTime=[...D.misses].sort((a,b)=>a.t0-b.t0);
$('fit').onclick=()=>{sel=null;zoomTo(0,D.dur);};
$('prev').onclick=()=>{if(D.misses.length){mi=0;pick(D.misses[0]);}};
$('next').onclick=()=>{if(!byTime.length)return;const cur=sel?sel.t0:-1;const n=byTime.find(m=>m.t0>cur)||byTime[0];pick(n);};
// response chart
const rc=$('rc'),rx=rc.getContext('2d');
function drawRC(){const w=rc.clientWidth,h=rc.clientHeight;rc.width=w*dpr;rc.height=h*dpr;rx.setTransform(dpr,0,0,dpr,0,0);
 const C=D.cycles;if(!C.length)return;let mx=D.deadline_us*1.6,lo=1e9;for(const c of C){if(c[3]>mx)mx=c[3];if(c[3]<lo)lo=c[3];}lo=Math.max(1,lo*0.7);const ly=v=>h-8-(Math.log10(Math.max(v,lo))-Math.log10(lo))/(Math.log10(mx*1.1)-Math.log10(lo))*(h-16);
 rx.fillStyle='#8b949e';rx.font='11px ui-sans-serif';
 [30,100,300,1000,3000,10000].forEach(v=>{if(v<mx&&v>lo){rx.fillText(fmt(v),2,ly(v)-2);rx.strokeStyle='#21262d';rx.beginPath();rx.moveTo(40,ly(v));rx.lineTo(w,ly(v));rx.stroke();}});
 rx.strokeStyle='#f85149';rx.setLineDash([4,3]);rx.beginPath();rx.moveTo(40,ly(D.deadline_us));rx.lineTo(w,ly(D.deadline_us));rx.stroke();rx.setLineDash([]);
 for(const c of C){const x=40+c[1]/D.dur*(w-44);rx.fillStyle=c[4]?'#f85149':'rgba(63,185,80,.55)';rx.fillRect(x,ly(c[3])-1.5,c[4]?3:1.5,c[4]?3:1.5);}}
rc.onclick=e=>{const r=rc.getBoundingClientRect();const t=(e.clientX-r.left-40)/(r.width-44)*D.dur;
 const m=byTime.reduce((b,m)=>!b||Math.abs(m.t0-t)<Math.abs(b.t0-t)?m:b,null);if(m&&Math.abs(m.t0-t)<D.dur/40)pick(m);else zoomTo(t-D.period_us*20,t+D.period_us*20);};
window.addEventListener('resize',()=>{size();drawRC();});size();drawRC();
if(D.misses.length)pick(D.misses[0]);
</script></body></html>
"""
