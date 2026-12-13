"""jitterscope command line.

  jitterscope TRACE.kev [--html out.html] [--json out.json]        explain deadline misses
  jitterscope TRACE.kev --thread NAME --period-us 1000 --deadline-us 500   (traces without markers)
  jitterscope compare BEFORE.kev AFTER.kev                         before/after table
  jitterscope dump TRACE.kev [--limit N]                           decoded events (debug)
"""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .analyze import analyze, fmt_ns, summarize
from .kev import read_kev
from .model import Model
from .text import Style, render, use_color


def load(path, args):
    m = Model(read_kev(path))
    an = analyze(m, thread=args.thread, period_us=args.period_us, deadline_us=args.deadline_us)
    return m, an, summarize(an)


def jsonable(an, su):
    m = an.model
    out = dict(su)
    out["misses_detail"] = [
        {"cycle": c.n, "release_ms": m.tr.ns(c.release - m.t_start) / 1e6, "response_ns": c.resp_ns,
         "late_ns": c.late_ns, "category": c.blame["category"] if c.blame else None,
         "culprit": c.blame["culprit_label"] if c.blame else None,
         "text": c.blame["text"] if c.blame else None, "fix": c.blame["fix"] if c.blame else None}
        for c in an.misses]
    return out


def cmd_analyze(args):
    m, an, su = load(args.trace, args)
    color = use_color() if args.color == "auto" else args.color == "always"
    print(render(an, su, args.trace, color, top=args.top))
    if args.json:
        with open(args.json, "w") as f:
            json.dump(jsonable(an, su), f, indent=1, default=str)
    if args.html:
        from .html import write_html
        write_html(an, su, args.trace, args.html)
        print(f"\nHTML report: {args.html}")
    if args.llm:
        from .llm import narrate
        print("\n" + narrate(an, su))
    return 0


def cmd_compare(args):
    color = use_color() if args.color == "auto" else args.color == "always"
    S = Style(color)
    rows = []
    for p in args.traces:
        m, an, su = load(p, args)
        top = su["groups"][0] if su["groups"] else None
        rows.append((su["scenario"] or p, su["cycles"], su["misses"], su["worst_late_ns"], su["p99_resp_ns"],
                     f"{top['title']} ({top['culprit']})" if top and top["culprit"] else (top["title"] if top else "-")))
    w = max(len(r[0]) for r in rows) + 2
    print(S.b(f"{'scenario'.ljust(w)}{'cycles':>7} {'misses':>7} {'worst late':>11} {'p99 resp':>9}   main cause"))
    for r in rows:
        mis = (S.red if r[2] else S.grn)(f"{r[2]:>7}")
        print(f"{r[0].ljust(w)}{r[1]:>7} {mis} {fmt_ns(r[3]):>11} {fmt_ns(r[4]):>9}   {r[5]}")
    return 0


def cmd_dump(args):
    tr = read_kev(args.trace)
    for k, v in tr.header.items():
        print(f"{k}:: {v}")
    t0 = tr.events[0].t if tr.events else 0
    for e in tr.events[: args.limit]:
        print(f"{(e.t - t0) / tr.cycles_per_sec * 1e6:12.3f}us cpu{e.cpu} {e.name:28s} "
              + (repr(e.text(2)) if e.combined and e.cls in (4,) and e.ev >= 64 else
                 repr(e.text()) if e.combined and e.cls == 6 else " ".join(f"{w:#x}" for w in e.words[:8])))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--thread", help="periodic thread to analyze when the trace has no jsc markers")
    common.add_argument("--period-us", type=float, help="period (default: from the jsc-demo config event)")
    common.add_argument("--deadline-us", type=float, help="deadline relative to release (default: from trace)")
    common.add_argument("--color", choices=["auto", "always", "never"], default="auto")

    ap = argparse.ArgumentParser(prog="jitterscope", description="Explain real-time deadline misses in QNX "
                                 "kernel event traces (.kev from tracelogger).", parents=[common])
    ap.add_argument("--version", action="version", version=f"jitterscope {__version__}")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("analyze", parents=[common], help="explain the deadline misses in one trace")
    a.add_argument("trace")
    a.add_argument("--html", help="write a self-contained HTML report with a zoomable timeline")
    a.add_argument("--json", help="write the analysis as JSON")
    a.add_argument("--top", type=int, default=3, help="distinct misses to explain in detail")
    a.add_argument("--llm", action="store_true", help="also ask an LLM (OpenAI-compatible endpoint in "
                   "JSC_LLM_URL) to narrate the blame chains; the analysis itself is deterministic")
    a.set_defaults(fn=cmd_analyze)
    c = sub.add_parser("compare", parents=[common], help="one line per trace: misses, worst, main cause")
    c.add_argument("traces", nargs="+")
    c.set_defaults(fn=cmd_compare)
    d = sub.add_parser("dump", help="print decoded events")
    d.add_argument("trace")
    d.add_argument("--limit", type=int, default=200)
    d.set_defaults(fn=cmd_dump)
    if argv and argv[0] not in ("analyze", "compare", "dump", "-h", "--help", "--version"):
        argv = ["analyze"] + argv  # `jitterscope trace.kev` = analyze
    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        ap.print_help()
        return 2
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
