# /// script
# dependencies = ["matplotlib"]
# ///
"""Bar chart of deadline misses per scenario from a campaign's reports/*.json."""
import json, sys
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

run = Path(sys.argv[1]); out = sys.argv[2]
order = ["clean", "inversion", "inherit", "msg", "msgfixed", "preempt"]
label = {"clean": "clean", "inversion": "inversion (PRIO_NONE mutex)", "inherit": "inherit (PRIO_INHERIT mutex)",
         "msg": "msg (server inherits)", "msgfixed": "msgfixed (_NTO_CHF_FIXED_PRIORITY)", "preempt": "preempt (prio-60 thread)"}
rows = [json.loads((run / "reports" / f"{s}.json").read_text()) for s in order]
BG, FG, DIM, GRID = "#0d1117", "#e6edf3", "#8b949e", "#21262d"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 13})
fig, ax = plt.subplots(figsize=(12, 5.2), dpi=150, facecolor=BG)
ax.set_facecolor(BG)
y = range(len(rows))[::-1]
for yi, r, s in zip(y, rows, order):
    app = r["groups"] and r["groups"][0]["category"] in ("priority-inversion", "server-no-inheritance", "preempted-higher-prio")
    ax.barh(yi, max(r["misses"], 0.0001), height=0.62, color="#f85149" if app else "#6e7681")
    short = {"priority-inversion": "priority inversion", "server-no-inheritance": "server without inheritance", "preempted-higher-prio": "higher-prio preemption"}
    cause = short[r["groups"][0]["category"]] if app else ("host / VM noise" if r["misses"] else "none")
    ax.text(r["misses"] + 4, yi, f'{r["misses"]}  ·  worst +{r["worst_late_ns"]/1e6:.2f} ms  ·  {cause}',
            va="center", color=FG, fontsize=12)
ax.set_yticks(list(y)); ax.set_yticklabels([label[s] for s in order], color=FG)
ax.set_xlim(0, 600); ax.tick_params(colors=DIM)
for sp in ax.spines.values(): sp.set_visible(False)
ax.xaxis.grid(True, color=GRID); ax.set_axisbelow(True)
ax.set_xlabel("deadline misses in 3 s at 1 kHz (500 µs deadline), QNX 8.0", color=DIM)
ax.set_title("Jitterscope: misses per scenario and the cause it found", color=FG, loc="left", x=-0.33, fontsize=15, pad=12)
fig.tight_layout(); fig.savefig(out, facecolor=BG)
