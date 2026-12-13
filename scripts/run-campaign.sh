#!/usr/bin/env bash
# run-campaign.sh - capture one QNX kernel trace per jsc-demo scenario on the
# running jsc-qemu guest, copy them to the host and analyze them.
#
# usage: scripts/run-campaign.sh OUT_DIR [RT_SERVO_BINARY]
#   needs the guest up (docker/run-qemu.sh) and reachable with scripts/qssh.
#   RT_SERVO_BINARY (optional): the first entry's rt_servo for QNX x86_64; it is
#   traced unmodified (no markers) next to a priority-60 load and analyzed in
#   jitterscope's generic --thread mode.
# env: DUR (jsc-demo seconds, default 3), SCENARIOS (default all six)
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
OUT=$(mkdir -p "$1" && cd "$1" && pwd)
SERVO=${2:-}
DUR=${DUR:-3}
SCENARIOS=${SCENARIOS:-"clean inversion inherit msg msgfixed preempt"}
Q="$ROOT/scripts/qssh"
JSC="$ROOT/jsc"
mkdir -p "$OUT/traces" "$OUT/reports"
"$Q" 'uname -a; pidin info | head -3' | tee "$OUT/target.txt"
for s in $SCENARIOS; do
  echo "== $s"
  "$Q" "jsc-capture /data/$s.kev $((DUR + 1)) -- jsc-demo --scenario $s --duration-s $DUR" | tee "$OUT/reports/$s.target.txt"
  "$Q" "cat /data/$s.kev" | gzip -9 > "$OUT/traces/$s.kev.gz"
  "$Q" "rm -f /data/$s.kev"
done
if [ -n "$SERVO" ]; then
  echo "== rt_servo (unmodified first-entry binary, generic mode)"
  "$Q" 'cat > /data/rt_servo; chmod +x /data/rt_servo' < "$SERVO"
  "$Q" "jsc-capture /data/rt_servo.kev $((DUR + 1)) -- sh -c 'jsc-demo --scenario preempt --prio 40 --duration-s $DUR --quiet & /data/rt_servo --period-us 1000 --deadline-us 500 --duration-s $DUR --prio 50 --cpu 0 --quiet; wait'" \
    | tee "$OUT/reports/rt_servo.target.txt"
  "$Q" "cat /data/rt_servo.kev" | gzip -9 > "$OUT/traces/rt_servo.kev.gz"
  "$Q" "rm -f /data/rt_servo.kev"
fi
"$ROOT/scripts/analyze-run.sh" "$OUT"
