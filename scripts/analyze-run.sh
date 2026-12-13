#!/usr/bin/env bash
# analyze-run.sh - (re)analyze every trace of a campaign directory on the host.
# usage: scripts/analyze-run.sh OUT_DIR      (OUT_DIR/traces/*.kev.gz -> OUT_DIR/reports, compare.txt)
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
OUT=$(cd "$1" && pwd)
JSC="$ROOT/jsc"
SCENARIOS=${SCENARIOS:-"clean inversion inherit msg msgfixed preempt"}
mkdir -p "$OUT/reports"
for f in "$OUT"/traces/*.kev.gz; do
  s=$(basename "$f" .kev.gz)
  extra=()
  [ "$s" = rt_servo ] && extra=(--thread rt_servo --period-us 1000 --deadline-us 500)
  "$JSC" analyze "$f" "${extra[@]}" --color never --json "$OUT/reports/$s.json" --html "$OUT/reports/$s.html" > "$OUT/reports/$s.txt"
  "$JSC" analyze "$f" "${extra[@]}" --color always > "$OUT/reports/$s.ansi"
done
"$JSC" compare --color never $(for s in $SCENARIOS; do echo "$OUT/traces/$s.kev.gz"; done) | tee "$OUT/compare.txt"
