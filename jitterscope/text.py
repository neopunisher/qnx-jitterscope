"""Terminal report."""
from __future__ import annotations

import os
import sys

from .analyze import Analysis, fmt_ns


class Style:
    def __init__(self, color: bool):
        self.c = color

    def _w(self, code, s):
        return f"\033[{code}m{s}\033[0m" if self.c else s

    def b(self, s): return self._w("1", s)
    def red(self, s): return self._w("1;31", s)
    def grn(self, s): return self._w("1;32", s)
    def yel(self, s): return self._w("1;33", s)
    def cyn(self, s): return self._w("36", s)
    def dim(self, s): return self._w("2", s)
    def mag(self, s): return self._w("35", s)


def use_color(stream=sys.stdout) -> bool:
    return stream.isatty() and os.environ.get("NO_COLOR") is None or os.environ.get("FORCE_COLOR") is not None


def chain_lines(m, node, S: Style, indent="  ", depth=0):
    """Render a blame node as an indented causal chain."""
    out = []
    lab = node["label"]
    pr = node["prio_max"] if node["prio_max"] == node["base_prio"] else f"{node['base_prio']}->{node['prio_max']}"
    pad = indent + "   " * depth
    arrow = "" if depth == 0 else "└─ "
    facts = []
    if node["running_ns"]:
        facts.append(f"RUNNING {fmt_ns(node['running_ns'])}")
    if node["ready_ns"] > 1e3:
        facts.append(S.yel(f"READY {fmt_ns(node['ready_ns'])}"))
    out.append(f"{pad}{arrow}{S.b(lab)} {S.dim('prio ' + str(pr))}  " + ", ".join(facts))
    sub = pad + ("   " if depth else "") + "   "
    shown = 0
    for k, (ns, p) in node["ready_by"].items():
        if ns < 5e3 or m.is_idle(k) or shown >= 3:
            continue
        tag = S.red if p > (node["prio_min"] or 0) and not m.is_kernel_irq(k, p) else S.dim
        out.append(f"{sub}{tag('preempted by')} {m.label(k)} {S.dim('prio ' + str(p))} ran {fmt_ns(ns)}")
        shown += 1
    for b in node["blocked"]:
        if b["kind"] == "mutex":
            who = m.label(b["owner"]) if b.get("owner") else "unknown owner"
            out.append(f"{sub}{S.mag('MUTEX-blocked')} {fmt_ns(b['ns'])} on {b['sync'] or 0:#x} owned by {S.b(who)}")
        else:
            who = m.label(b["server"]) if b.get("server") else f"pid {b.get('server_pid')}"
            out.append(f"{sub}{S.mag(b['state'] + '-blocked')} {fmt_ns(b['ns'])} in MsgSend to {S.b(who)}")
        if b.get("chain"):
            out.extend(chain_lines(m, b["chain"], S, indent, depth + 1))
    return out


def render(an: Analysis, su: dict, path: str, color: bool, top: int = 3) -> str:
    S = Style(color)
    m = an.model
    tr = m.tr
    h = tr.header
    L = []
    dur = tr.ns(m.t_end - m.t_start)
    L.append(S.b("JITTERSCOPE") + S.dim(f"  {os.path.basename(path)}  ·  {h.get('SYSNAME', '')} "
             f"{h.get('SYS_RELEASE', '')} on {h.get('NODENAME', '')}  ·  {tr.ncpu} CPUs  ·  "
             f"{fmt_ns(dur)} traced  ·  {len(tr.events):,} events"))
    if not an.rt:
        L.append("no real-time task found")
        return "\n".join(L)
    rt = m.threads[an.rt]
    L.append(f"task  {S.b(m.label(an.rt))} {S.dim(f'(pid {an.rt[0]} tid {an.rt[1]}, prio {max(rt.prio) if rt.prio else 0})')}"
             f"  period {fmt_ns(an.period_ns)}  deadline {fmt_ns(an.deadline_ns)}"
             + (f"  scenario {S.cyn(an.scenario)}" if an.scenario else ""))
    miss = su["misses"]
    mstr = (S.red if miss else S.grn)(f"{miss} misses ({su['miss_pct']:.2f}%)")
    L.append(f"cycles {su['cycles']:,}   {mstr}   worst late {fmt_ns(su['worst_late_ns'])}   "
             f"response p50 {fmt_ns(su['p50_resp_ns'])}  p99 {fmt_ns(su['p99_resp_ns'])}  "
             f"max {fmt_ns(su['worst_resp_ns'])}")
    L.append("")
    if su["groups"]:
        L.append(S.b("WHY THE DEADLINES WERE MISSED"))
        for g in su["groups"][:8]:
            cul = f"  culprit {S.b(g['culprit'])}" if g["culprit"] else ""
            L.append(f"  {S.red(str(g['count']).rjust(4) + 'x')}  {g['title']}{cul}  "
                     f"{S.dim('worst +' + fmt_ns(g['worst_late_ns']))}")
        L.append("")
        worst = sorted([c for c in an.misses if c.blame], key=lambda c: -c.late_ns)
        seen_cat = set()
        shown = 0
        for c in worst:
            if shown >= top:
                break
            key = (c.blame["category"], c.blame["culprit_label"])
            if key in seen_cat:
                continue
            seen_cat.add(key)
            shown += 1
            L.append(S.b(f"MISS #{shown}") + S.dim(f"  cycle {c.n} at t={tr.ns(c.release - m.t_start) / 1e6:.3f} ms") +
                     "  " + S.red(c.blame["title"]))
            L.extend(_wrap(c.blame["text"], 100, "  "))
            L.append(S.dim("  blame chain:"))
            L.extend(chain_lines(m, c.blame["node"], S, "    "))
            if c.blame["fix"]:
                L.extend(_wrap(S.grn("fix: ") + c.blame["fix"], 100, "  ", first_extra=len(S.grn("")) ))
            L.append("")
    else:
        L.append(S.grn("No deadline misses."))
    ev = su["evidence"]
    notes = []
    if ev["mutex_waits"]:
        inh = ev["mutex_inherited"]
        notes.append(f"blocked on a mutex in {ev['mutex_waits']} cycles (owner {ev['mutex_owner']}); "
                     + (S.grn(f"priority inheritance boosted the owner {ev['mutex_boost']} in {inh}")
                        if inh else S.red("the owner was never boosted (no priority inheritance)"))
                     + f"; longest wait {fmt_ns(ev['mutex_wait_max_ns'])}")
    if ev["msg_waits"]:
        inh = ev["msg_inherited"]
        notes.append(f"MsgSend to {ev['msg_server']} in {ev['msg_waits']} cycles; "
                     + (S.grn(f"server ran at the client's priority in {inh}") if inh * 2 > ev["msg_waits"]
                        else S.red(f"server ran at its own prio {ev['msg_server_prio']} (no inheritance) "
                                   f"in {ev['msg_waits'] - inh}"))
                     + f"; longest wait {fmt_ns(ev['msg_wait_max_ns'])}")
    if ev["preempted_cycles"]:
        notes.append(f"preempted (>20 us READY) in {ev['preempted_cycles']} cycles, longest "
                     f"{fmt_ns(ev['preempt_max_ns'])}")
    if notes:
        L.append(S.b("WHAT THE TASK WAITED ON (all cycles)"))
        for n in notes:
            L.extend(_wrap(n, 100, "  • ", "    "))
    return "\n".join(L)


def _wrap(s, width, first, rest=None, first_extra=0):
    import textwrap
    rest = rest if rest is not None else first
    return textwrap.wrap(s, width=width + first_extra, initial_indent=first, subsequent_indent=rest,
                         break_on_hyphens=False) or [first]
