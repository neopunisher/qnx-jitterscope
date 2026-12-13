"""Find deadline misses and explain them as causal blame chains."""
from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .kev import ST_MUTEX, ST_READY, ST_RECEIVE, ST_REPLY, ST_RUNNING, ST_SEND
from .model import Model

EV_START, EV_END, EV_MISS, EV_CONFIG = 100, 101, 102, 110

# verdict categories
INVERSION = "priority-inversion"
MUTEX_WAIT = "mutex-blocking"
MSG_NO_INHERIT = "server-no-inheritance"
MSG_SLOW = "slow-server"
PREEMPT = "preempted-higher-prio"
PEER = "same-prio-peer"
IRQ = "interrupt-load"
WAKE = "late-release"
STALL = "hidden-stall"
MIGRATE = "cpu-migration"
CASCADE = "previous-overrun"
IRQ_LATE = "late-clock-interrupt"
SRV_NOT_READY = "server-not-receiving"
OTHER = "blocked-other"

TITLES = {
    INVERSION: "Unbounded priority inversion (mutex)",
    MUTEX_WAIT: "Blocked on a mutex (bounded, inheritance worked)",
    MSG_NO_INHERIT: "Message-passing server ran without the client's priority",
    MSG_SLOW: "Waiting on a message-passing server",
    PREEMPT: "Preempted by a higher-priority thread",
    PEER: "Shared the CPU with a same-priority thread",
    IRQ: "Interrupt / kernel handling",
    WAKE: "Release arrived late (timer / pulse delivery)",
    STALL: "CPU time lost below the OS (hypervisor or SMI)",
    MIGRATE: "Migrated between CPUs",
    CASCADE: "Previous cycle overran into this release",
    IRQ_LATE: "Clock interrupt arrived late (host / hardware)",
    SRV_NOT_READY: "Server had not reached MsgReceive (no inheritance yet)",
    OTHER: "Blocked",
}

FIXES = {
    INVERSION: "create the mutex with PTHREAD_PRIO_INHERIT (the QNX default) or "
               "PTHREAD_PRIO_PROTECT, or keep the medium-priority thread off this CPU",
    MUTEX_WAIT: "shorten the critical section of the lock holder",
    MSG_NO_INHERIT: "drop _NTO_CHF_FIXED_PRIORITY from the server's ChannelCreate() so the "
                    "receiving thread inherits the client's priority, or raise the server's priority",
    MSG_SLOW: "make the server's handling shorter, or move the call out of the control loop",
    PREEMPT: "lower that thread below the real-time task, or move it to another CPU "
             "(runmask / scheduling cluster)",
    PEER: "give the real-time task a unique priority",
    IRQ: "move the interrupt (or its IST) to another CPU, or lower its rate",
    WAKE: "check the timer: TIMER_PRECISE, tick alignment, or a higher pulse priority",
    STALL: "on a VM, pin and isolate the vCPU on the host; on hardware, check SMIs/power states",
    MIGRATE: "pin the task with a runmask (ThreadCtl _NTO_TCTL_RUNMASK)",
    CASCADE: "fix the cause of the previous cycle's overrun",
    IRQ_LATE: "nothing in the guest: on a VM pin and isolate the vCPU on the host (cpu-pm, dedicated core); "
              "on hardware look for SMIs or deep C-states",
    SRV_NOT_READY: "start the server and let it block in MsgReceive before the control loop starts, or run the "
                   "server above the priority of competing work",
    OTHER: "",
}


@dataclass
class Cycle:
    n: int
    release: int      # ideal release (cycles)
    start: int        # START marker / wake
    end: int
    deadline: int
    resp_ns: float
    miss: bool
    late_ns: float = 0.0
    blame: dict = None


@dataclass
class Analysis:
    model: Model
    rt: tuple
    period_ns: float
    deadline_ns: float
    scenario: str
    cycles: list = field(default_factory=list)
    typical_run_ns: float = 0.0

    @property
    def misses(self):
        return [c for c in self.cycles if c.miss]


def fmt_ns(ns: float) -> str:
    if abs(ns) >= 1e6:
        return f"{ns / 1e6:.2f} ms"
    return f"{ns / 1e3:.0f} us"


# ----------------------------------------------------------------------
def find_cycles(m: Model, thread: str | None, period_us: float | None, deadline_us: float | None):
    """Cycles from jsc-demo style markers, or from a thread's wake-ups."""
    tr = m.tr
    cfg = {}
    for t, cpu, who, code, words, txt in m.user:
        if code == EV_CONFIG and txt:
            cfg = dict(re.findall(r"(\w+)=(\S+)", txt))
    period_ns = float(period_us * 1e3) if period_us else float(cfg.get("period_ns", 1e6))
    deadline_ns = float(deadline_us * 1e3) if deadline_us else float(cfg.get("deadline_ns", period_ns))
    scenario = cfg.get("scenario", "")

    starts, ends, rt = {}, {}, None
    for t, cpu, who, code, words, txt in m.user:
        if txt is not None:
            continue
        if code == EV_START:
            starts[words[0]] = (t, words[1])
            rt = rt or who
        elif code == EV_END:
            ends[words[0]] = (t, words[1])
    cycles = []
    if starts and not thread:
        for n in sorted(starts):
            if n not in ends:
                continue
            ts, wake_ns = starts[n]
            te, resp_ns = ends[n]
            rel = ts - tr.cyc(wake_ns)
            dl = rel + tr.cyc(deadline_ns)
            cycles.append(Cycle(n, rel, ts, te, dl, float(resp_ns), resp_ns > deadline_ns,
                                max(0.0, resp_ns - deadline_ns)))
        return rt, period_ns, deadline_ns, scenario, cycles

    # generic mode: a periodic thread named by --thread, cycle = wake-up .. next block
    if not thread:
        raise SystemExit("no jsc-demo markers in this trace: pass --thread NAME --period-us P [--deadline-us D]")
    cands = [th for th in m.threads.values() if th.name == thread or f"{th.pid}/{th.tid}" == thread
             or m.label(th.key) == thread]
    if not cands:  # a process name: take its busiest thread
        cands = [th for th in m.threads.values() if m.pnames.get(th.pid, "").rsplit("/", 1)[-1] == thread]
    if not cands:
        raise SystemExit(f"no thread named {thread!r} in the trace")
    th = max(cands, key=lambda x: len(x.t))
    rt = th.key
    # the state it waits in most often is its "idle" state (RECEIVE for pulse loops)
    waits = Counter(s for s in th.state if s not in (ST_RUNNING, ST_READY))
    idle = waits.most_common(1)[0][0] if waits else ST_RECEIVE
    n = 0
    i = 0
    while i < len(th.t):
        if th.state[i] == ST_READY and i > 0 and th.state[i - 1] == idle:
            rel = th.t[i]
            j = i + 1
            while j < len(th.t) and th.state[j] != idle:
                j += 1
            if j >= len(th.t):
                break
            end = th.t[j]
            resp = tr.ns(end - rel)
            cycles.append(Cycle(n, rel, rel, end, rel + tr.cyc(deadline_ns), resp, resp > deadline_ns,
                                max(0.0, resp - deadline_ns)))
            n += 1
            i = j
        i += 1
    return rt, period_ns, deadline_ns, f"generic ({thread})", cycles


# ----------------------------------------------------------------------
def explain_thread(m: Model, key, t0: int, t1: int, depth: int = 0, seen=None) -> dict:
    """Where did thread `key` spend [t0, t1)? Recurses into lock owners / servers."""
    tr = m.tr
    seen = set(seen or ()) | {key}
    th = m.threads.get(key)
    node = {"thread": key, "label": m.label(key), "t0": t0, "t1": t1, "running_ns": 0.0,
            "ready_ns": 0.0, "ready_by": {}, "blocked": [], "other": {}, "cpus": [],
            "prio_min": None, "prio_max": None, "irq_count": 0, "irq_ns": 0.0,
            "base_prio": m.base_prio(key)}
    if th is None:
        return node
    ready_by = defaultdict(float)
    ready_prio = {}
    cpus = []
    for s, e, st, prio, cpu in th.segments(t0, t1):
        dur = tr.ns(e - s)
        node["prio_min"] = prio if node["prio_min"] is None else min(node["prio_min"], prio)
        node["prio_max"] = prio if node["prio_max"] is None else max(node["prio_max"], prio)
        if st == ST_RUNNING:
            node["running_ns"] += dur
            if not cpus or cpus[-1] != cpu:
                cpus.append(cpu)
            node["irq_count"] += m.interrupts(cpu, s, e)
        elif st == ST_READY:
            node["ready_ns"] += dur
            for rs, re_, who, rprio in m.running_on(cpu, s, e):
                if who == key:
                    continue
                d = tr.ns(re_ - rs)
                ready_by[who] += d
                ready_prio[who] = max(rprio, ready_prio.get(who, 0))
                if m.is_kernel_irq(who, rprio):
                    node["irq_ns"] += d
            node["irq_count"] += m.interrupts(cpu, s, e)
            node["ready_cpu"] = cpu
            node["ready_self_prio"] = prio
        elif st == ST_MUTEX and depth < 4:
            sync, owner = m.mutex_wait(key, s)
            b = {"kind": "mutex", "t0": s, "t1": e, "ns": dur, "sync": sync, "owner": owner,
                 "waiter_prio": prio}
            if owner and owner not in seen:
                b["chain"] = explain_thread(m, owner, s, e, depth + 1, seen)
            _merge_blocked(node, b)
        elif st in (ST_REPLY, ST_SEND) and depth < 4:
            snd = m.send_wait(key, s)
            b = {"kind": "msg", "state": m.state_name(st), "t0": s, "t1": e, "ns": dur,
                 "waiter_prio": prio, "server_pid": snd.server_pid if snd else None,
                 "server": snd.server if snd else None, "coid": snd.coid if snd else None}
            srv = snd.server if snd else None
            if srv and srv not in seen:
                b["chain"] = explain_thread(m, srv, s, e, depth + 1, seen)
            _merge_blocked(node, b)
        else:
            nm = m.state_name(st)
            node["other"][nm] = node["other"].get(nm, 0.0) + dur
    node["ready_by"] = {k: (v, ready_prio[k]) for k, v in sorted(ready_by.items(), key=lambda kv: -kv[1])}
    node["cpus"] = cpus
    return node


def _merge_blocked(node, b):
    """Consecutive waits on the same object are one wait."""
    for o in node["blocked"]:
        if o["kind"] == b["kind"] and o.get("sync") == b.get("sync") and o.get("server") == b.get("server"):
            o["ns"] += b["ns"]
            o["t1"] = b["t1"]
            c, c2 = o.get("chain"), b.get("chain")
            if c and c2:
                _merge_nodes(c, c2)
            elif c2:
                o["chain"] = c2
            return
    node["blocked"].append(b)


def _merge_nodes(a, b):
    for k in ("running_ns", "ready_ns", "irq_ns"):
        a[k] += b[k]
    a["irq_count"] += b["irq_count"]
    a["t1"] = b["t1"]
    for k, (v, p) in b["ready_by"].items():
        ov, op = a["ready_by"].get(k, (0.0, 0))
        a["ready_by"][k] = (ov + v, max(op, p))
    a["ready_by"] = dict(sorted(a["ready_by"].items(), key=lambda kv: -kv[1][0]))
    for x in ("prio_min", "prio_max"):
        vals = [v for v in (a[x], b[x]) if v is not None]
        a[x] = (min if x == "prio_min" else max)(vals) if vals else None
    for o in b["blocked"]:
        _merge_blocked(a, o)
    for k, v in b["other"].items():
        a["other"][k] = a["other"].get(k, 0.0) + v
    for c in b["cpus"]:
        if c not in a["cpus"]:
            a["cpus"].append(c)


# ----------------------------------------------------------------------
def top_preemptor(m: Model, node, above_prio=None, below_prio=None, exclude=()):
    """Biggest non-idle, non-interrupt thread that ran while `node`'s thread was READY."""
    for k, (ns, p) in node["ready_by"].items():
        if m.is_idle(k) or m.is_kernel_irq(k, p) or k in exclude or ns <= 0:
            continue
        if above_prio is not None and p <= above_prio:
            continue
        if below_prio is not None and p >= below_prio:
            continue
        return k, ns, p
    return None


def tname(m: Model, key, prio=None):
    s = f"{m.label(key)} (tid {key[1]}"
    if prio is not None:
        s += f", prio {prio}"
    return s + ")"


def classify(m: Model, an: Analysis, cyc: Cycle, prev: Cycle | None = None) -> dict:
    tr = m.tr
    rt = an.rt
    node = explain_thread(m, rt, cyc.release, cyc.end)
    rt_prio = node["prio_max"] or 0
    late = fmt_ns(cyc.late_ns)
    head = (f"cycle {cyc.n} finished {late} late (response {fmt_ns(cyc.resp_ns)}, "
            f"deadline {fmt_ns(an.deadline_ns)})")
    wake_ns = tr.ns(cyc.start - cyc.release)
    parts = []           # (ns, category, sentence, culprit)
    who = tname(m, rt, rt_prio)

    # 1. blocked on something
    for b in node["blocked"]:
        ch = b.get("chain")
        if b["kind"] == "mutex":
            owner = b.get("owner")
            if owner is None:
                parts.append((b["ns"], MUTEX_WAIT, f"{who} was MUTEX-blocked for {fmt_ns(b['ns'])} on mutex "
                              f"{b['sync'] or 0:#x} (owner unknown)", None))
                continue
            op_min = ch["prio_min"] if ch else None
            op_max = ch["prio_max"] if ch else None
            s = (f"{who} was MUTEX-blocked for {fmt_ns(b['ns'])} on mutex {b['sync'] or 0:#x} owned by "
                 f"{tname(m, owner, op_min)}")
            if ch:
                inherited = op_max is not None and op_max >= b["waiter_prio"]
                hog = top_preemptor(m, ch, above_prio=op_min, below_prio=None if inherited else b["waiter_prio"],
                                    exclude=(rt,))
                if not inherited and hog and ch["ready_ns"] > 0.3 * b["ns"]:
                    s += (f", which stayed at prio {op_min} (no priority inheritance) and sat READY for "
                          f"{fmt_ns(ch['ready_ns'])} while {tname(m, hog[0], hog[2])} RAN for {fmt_ns(hog[1])}"
                          f" on cpu{ch.get('ready_cpu', '?')}")
                    s += (f" -> unbounded priority inversion: a medium-priority thread delayed a "
                          f"prio-{b['waiter_prio']} thread through a prio-{op_min} lock holder")
                    parts.append((b["ns"], INVERSION, s, hog[0]))
                    continue
                if inherited:
                    s += (f", boosted {ch['base_prio']}->{op_max} by priority inheritance; it ran "
                          f"{fmt_ns(ch['running_ns'])} to release the lock")
                else:
                    s += f" (ran {fmt_ns(ch['running_ns'])}, READY {fmt_ns(ch['ready_ns'])})"
            parts.append((b["ns"], MUTEX_WAIT, s, owner))
        else:
            srv = b.get("server")
            pname = m.pnames.get(b.get("server_pid"), "").rsplit("/", 1)[-1] if b.get("server_pid") else "?"
            if srv is None:
                parts.append((b["ns"], MSG_SLOW, f"{who} was {b['state']}-blocked for {fmt_ns(b['ns'])} in MsgSend "
                              f"to pid {b.get('server_pid')} ({pname}), not yet received", None))
                continue
            s = (f"{who} was {b['state']}-blocked for {fmt_ns(b['ns'])} in MsgSend to "
                 f"{tname(m, srv)} of pid {srv[0]} ({pname})")
            if ch:
                sp_min, sp_max = ch["prio_min"], ch["prio_max"]
                if sp_max is not None and sp_max < b["waiter_prio"]:
                    hog = top_preemptor(m, ch, above_prio=sp_min, below_prio=b["waiter_prio"], exclude=(rt,))
                    s += (f", which handled the message at prio {sp_max}, not the client's "
                          f"{b['waiter_prio']} (no inheritance: channel created with _NTO_CHF_FIXED_PRIORITY?)")
                    if hog:
                        s += (f", and sat READY for {fmt_ns(ch['ready_ns'])} while {tname(m, hog[0], hog[2])} "
                              f"RAN for {fmt_ns(hog[1])}")
                    parts.append((b["ns"], MSG_NO_INHERIT, s, hog[0] if hog else srv))
                    continue
                base = ch["base_prio"]
                hog = top_preemptor(m, ch, above_prio=min(sp_min or 0, base) , below_prio=b["waiter_prio"],
                                    exclude=(rt,))
                if b["state"] == "SEND" and hog and ch["ready_ns"] > 0.3 * b["ns"]:
                    s += (f", which had not received the message yet: it sat READY at its own prio {sp_min} for "
                          f"{fmt_ns(ch['ready_ns'])} while {tname(m, hog[0], hog[2])} RAN for {fmt_ns(hog[1])}; "
                          f"it ran at the client's prio {sp_max} only once it received (priority inheritance "
                          f"starts at MsgReceive)")
                    parts.append((b["ns"], SRV_NOT_READY, s, hog[0]))
                    continue
                s += (f", which ran at prio {sp_max} (inherited from the client) for "
                      f"{fmt_ns(ch['running_ns'])}")
                hog = top_preemptor(m, ch, above_prio=(sp_max or 0) - 1, exclude=(rt,))
                if hog and ch["ready_ns"] > 0.3 * b["ns"]:
                    s += f", but was preempted by {tname(m, hog[0], hog[2])} for {fmt_ns(hog[1])}"
            parts.append((b["ns"], MSG_SLOW, s, srv))

    # 2. READY: preempted
    if node["ready_ns"] > 0:
        rest = node["ready_ns"]
        for k, (ns, p) in node["ready_by"].items():
            if m.is_idle(k):
                continue
            if m.is_kernel_irq(k, p):
                continue
            cat = PREEMPT if p > rt_prio else PEER if p == rt_prio else OTHER
            if cat == OTHER:
                continue
            parts.append((ns, cat, f"{who} was READY while {tname(m, k, p)} RAN for {fmt_ns(ns)} on "
                          f"cpu{node.get('ready_cpu', '?')}", k))
            rest -= ns
        if node["irq_ns"] > 0:
            parts.append((node["irq_ns"], IRQ, f"{fmt_ns(node['irq_ns'])} of interrupt/kernel threads "
                          f"(prio 254-255, {node['irq_count']} interrupts) ran on its CPU", None))

    # 3. late release: split release -> timer expiry -> wake-up
    if wake_ns > 0:
        unexplained = wake_ns - min(wake_ns, node["ready_ns"])
        if prev is not None and prev.end > cyc.release:
            carry = tr.ns(prev.end - cyc.release)
            pc = prev.blame["title"].lower() if prev.blame else "see that cycle"
            parts.append((min(carry, wake_ns), CASCADE, f"the previous cycle {prev.n} ran {fmt_ns(carry)} past "
                          f"this cycle's release ({pc})", None))
            unexplained -= min(carry, unexplained)
        if unexplained > 0:
            fire = m.timer_fire_before(rt[0], cyc.release - tr.cyc(0.2 * an.period_ns), cyc.start)
            cpu = node["cpus"][0] if node["cpus"] else 0
            if fire is not None and fire > cyc.release:
                busy = sum(tr.ns(e - s) for s, e, k, p in m.running_on(cpu, cyc.release, fire) if not m.is_idle(k))
                idle_pct = 100.0 * (1 - busy / max(tr.ns(fire - cyc.release), 1))
                txt = (f"its timer expired {fmt_ns(tr.ns(fire - cyc.release))} after the ideal release "
                       f"(cpu{cpu} was {idle_pct:.0f}% idle until then), so the release pulse was late")
                gap = m.int_gap(cpu, fire)
                tick = m.int_period(cpu)
                cat = WAKE
                if gap is not None:
                    txt += (f"; the interrupt before the expiry arrived {fmt_ns(tr.ns(gap))} after the "
                            f"previous one on cpu{cpu}")
                if gap and tick and gap > 1.5 * tick:
                    txt += (f" (the clock ticks every {fmt_ns(tr.ns(tick))}): the clock interrupt itself came "
                            f"late, which on a VM usually means the host delayed the vCPU")
                    cat = IRQ_LATE
                parts.append((unexplained, cat, txt, None))
            else:
                parts.append((unexplained, WAKE, f"the release pulse woke it {fmt_ns(wake_ns)} after the "
                              f"ideal release time", None))

    # 4. running much longer than usual with nothing else visible
    typ = an.typical_run_ns or node["running_ns"]
    excess = node["running_ns"] - typ
    if excess > 0.25 * max(cyc.late_ns, 1):
        parts.append((excess, STALL, f"{who} was RUNNING for {fmt_ns(node['running_ns'])} (typical "
                      f"{fmt_ns(typ)}) with {node['irq_count']} interrupts recorded: the guest lost CPU time "
                      f"it cannot see (vCPU preempted on the host?)", None))

    if len(node["cpus"]) > 1:
        parts.append((0.0, MIGRATE, f"it ran on cpus {node['cpus']}", None))

    for k, v in node["other"].items():
        if v > 0.25 * max(cyc.late_ns, 1) and k not in ("RECEIVE",):
            parts.append((v, OTHER, f"{who} was {k}-blocked for {fmt_ns(v)}", None))

    parts.sort(key=lambda p: -p[0])
    main = parts[0] if parts else (0.0, OTHER, "no cause found in the trace", None)
    cat = main[1]
    text = head + ": " + main[2] + "."
    extra = [p[2] for p in parts[1:3] if p[0] > 0.1 * max(cyc.late_ns, 1)]
    return {"category": cat, "title": TITLES[cat], "culprit": main[3],
            "culprit_label": m.label(main[3]) if main[3] else None,
            "text": text, "also": extra, "fix": FIXES.get(cat, ""), "node": node,
            "wake_ns": wake_ns}


def analyze(m: Model, thread=None, period_us=None, deadline_us=None, max_explain=500) -> Analysis:
    rt, period_ns, deadline_ns, scenario, cycles = find_cycles(m, thread, period_us, deadline_us)
    an = Analysis(m, rt, period_ns, deadline_ns, scenario, cycles)
    if rt is None or not cycles:
        return an
    th = m.threads.get(rt)
    # typical RUNNING time per on-time cycle (median of a sample)
    runs = []
    if th:
        for c in [c for c in cycles if not c.miss][:400]:
            runs.append(sum(m.tr.ns(e - s) for s, e, st, _, _ in th.segments(c.release, c.end) if st == ST_RUNNING))
    an.typical_run_ns = statistics.median(runs) if runs else 0.0
    prev = None
    done = 0
    for c in cycles:
        if c.miss and done < max_explain:
            c.blame = classify(m, an, c, prev)
            done += 1
        prev = c
    return an


def near_misses(an: Analysis, frac=0.6):
    return [c for c in an.cycles if not c.miss and c.resp_ns > frac * an.deadline_ns]


def summarize(an: Analysis) -> dict:
    m = an.model
    misses = an.misses
    resp = [c.resp_ns for c in an.cycles]
    groups = defaultdict(list)
    for c in misses:
        if c.blame:
            groups[(c.blame["category"], c.blame["culprit_label"])].append(c)
    g = []
    for (cat, cul), cs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        worst = max(cs, key=lambda c: c.late_ns)
        g.append({"category": cat, "title": TITLES[cat], "culprit": cul, "count": len(cs),
                  "worst_late_ns": worst.late_ns, "worst_cycle": worst.n, "fix": FIXES.get(cat, ""),
                  "example": worst.blame["text"]})
    return {
        "scenario": an.scenario,
        "rt_thread": m.label(an.rt) if an.rt else None,
        "rt_key": list(an.rt) if an.rt else None,
        "cycles": len(an.cycles),
        "misses": len(misses),
        "miss_pct": 100.0 * len(misses) / len(an.cycles) if an.cycles else 0.0,
        "worst_late_ns": max((c.late_ns for c in misses), default=0.0),
        "worst_resp_ns": max(resp, default=0.0),
        "p50_resp_ns": statistics.median(resp) if resp else 0.0,
        "p99_resp_ns": sorted(resp)[int(0.99 * (len(resp) - 1))] if resp else 0.0,
        "period_ns": an.period_ns,
        "deadline_ns": an.deadline_ns,
        "typical_run_ns": an.typical_run_ns,
        "groups": g,
        "near_misses": len(near_misses(an)),
        "evidence": evidence(an),
    }


def evidence(an: Analysis) -> dict:
    """What the task waited on in every cycle (misses or not): shows a fix working,
    e.g. "blocked on the mutex in 1,312 cycles, owner boosted 10->50 every time"."""
    m = an.model
    ev = {"mutex_waits": 0, "mutex_inherited": 0, "mutex_wait_max_ns": 0.0, "mutex_owner": None,
          "mutex_boost": None, "msg_waits": 0, "msg_inherited": 0, "msg_wait_max_ns": 0.0,
          "msg_server": None, "msg_server_prio": None, "preempted_cycles": 0, "preempt_max_ns": 0.0}
    for c in an.cycles:
        node = explain_thread(m, an.rt, c.release, c.end, depth=3)  # depth 3: one level of chain
        kinds = set()
        for b in node["blocked"]:
            if b["kind"] in kinds or (b["kind"] == "msg" and not b.get("chain")):
                continue
            kinds.add(b["kind"])
            ch = b.get("chain")
            if b["kind"] == "mutex":
                ev["mutex_waits"] += 1
                ev["mutex_wait_max_ns"] = max(ev["mutex_wait_max_ns"], b["ns"])
                if ch:
                    ev["mutex_owner"] = ch["label"]
                    if ch["prio_max"] is not None and ch["prio_max"] >= b["waiter_prio"]:
                        ev["mutex_inherited"] += 1
                        ev["mutex_boost"] = f"{ch['base_prio']}->{ch['prio_max']}"
            else:
                ev["msg_waits"] += 1
                ev["msg_wait_max_ns"] = max(ev["msg_wait_max_ns"], b["ns"])
                if ch:
                    ev["msg_server"] = ch["label"]
                    ev["msg_server_prio"] = ch["prio_max"]
                    if ch["prio_max"] is not None and ch["prio_max"] >= b["waiter_prio"]:
                        ev["msg_inherited"] += 1
        if node["ready_ns"] > 20e3:
            ev["preempted_cycles"] += 1
            ev["preempt_max_ns"] = max(ev["preempt_max_ns"], node["ready_ns"])
    return ev
