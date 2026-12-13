#!/bin/sh
# jsc-capture - run on the QNX 8.0 target: record a kernel event trace (.kev)
# with tracelogger while jsc-demo (or any command) runs.
#
# usage: jsc-capture OUT.kev SECONDS -- COMMAND [ARGS...]
#   e.g. jsc-capture /data/inversion.kev 4 -- jsc-demo --scenario inversion --duration-s 3
#
# tracelogger options used:
#   -w        wide mode: kernel calls carry their arguments, thread events carry
#             priority/policy, so jitterscope can see mutex addresses, MsgSend
#             connection ids and priority boosts
#   -s SECS   stop after SECS seconds (timed mode), -n 0 = no iteration limit
#   -k 64     64 kernel buffers per CPU (~1 MB) so a 1 kHz task with every class
#   -b 1024   enabled is not dropped while tracelogger writes the file
# The trace is started before COMMAND so every thread it creates is named in
# the trace (tracelogger records the names of existing threads at start too).
set -u
OUT=${1:?OUT.kev}; SECS=${2:?seconds}; shift 2
[ "${1:-}" = -- ] && shift
tracelogger -w -n 0 -s "$SECS" -k 64 -b 1024 -f "$OUT" &
TL=$!
sleep 0.3
"$@"
RC=$?
wait $TL
ls -l "$OUT"
exit $RC
