# run1: Jitterscope on QNX 8.0 (Dec 13, 2026)

**Target:** QNX 8.0.0 (`uname`: `QNX jsc-qnx 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64`), image built with
`mkqnximage` from SDP 8.0 (`image-cfg/make-image.sh`). The kernel is the instrumented `procnto-smp-instr`.
It ran in a QEMU/KVM guest under Docker (`docker/run-qemu.sh`): 2 vCPUs pinned to host cores 1 and 2, `-cpu host,+invtsc`,
`-overcommit cpu-pm=on`, `--cpu-shares 262144`. The host is a busy shared Ryzen 9 3900X running Linux (load average about 18).

**Method:** `scripts/run-campaign.sh results/run1 <first-entry rt_servo>` ran these steps for each scenario:
`jsc-capture /data/<s>.kev 4 -- jsc-demo --scenario <s> --duration-s 3` on the target. That is `tracelogger -w`, all classes, 4 s.
The `.kev` went to `traces/<s>.kev.gz` on the host and was analyzed by `jitterscope` into `reports/<s>.{txt,ansi,json,html}`.
Every scenario uses a 1 kHz release, a 500 µs deadline, the RT thread `rt-control` at SCHED_FIFO 50 pinned to cpu0, and 100 µs of work per cycle.

## Numbers

| scenario | cycles | misses (jsc-demo's own count) | misses (jitterscope, from the trace) | worst late | p99 response | main cause found |
|---|---:|---:|---:|---:|---:|---|
| clean | 2,999 | 0 | 0 | — | 149 µs | — |
| inversion: `PTHREAD_PRIO_NONE` mutex + prio-30 hog | 2,704 | 61 | 61 | 6.54 ms | 6.30 ms | 59 × **unbounded priority inversion**, culprit `hog` (prio 30) preempting lock owner `logger` (prio 10); 2 × late clock interrupt |
| inherit: same with `PTHREAD_PRIO_INHERIT` | 2,994 | 4 | 4 | 0.61 ms | 343 µs | 3 × late clock interrupt (host), 1 × late timer expiry. **No inversion.** |
| msg: MsgSend to a prio-10 server, hog running | 2,991 | 4 | 4 | 4.37 ms | 314 µs | 2 × late clock interrupt, 1 × CPU time lost below the OS, 1 × knock-on of that |
| msgfixed: server channel `_NTO_CHF_FIXED_PRIORITY` | 2,283 | 287 | 287 | 6.89 ms | 6.32 ms | 143 × **server ran without the client's priority**, culprit `hog`; 141 × knock-on (previous cycle overran); 3 × late clock interrupt |
| preempt: prio-60 `watchdog` on cpu0 | 2,942 | 59 | 59 | 0.17 ms | 654 µs | 58 × **preempted by a higher-priority thread**, culprit `watchdog`; 1 × late timer expiry |
| rt_servo (first entry, unmodified, `--thread` mode) + prio-60 watchdog | 2,942 | 116 ¹ | 58 | 1.05 ms | — | 58 × preempted by `watchdog` |

"cycles" counts executed jobs. Releases that an overrun skipped entirely are counted separately by jsc-demo
(`reports/<s>.target.txt`, e.g. 296 in inversion and 717 in msgfixed).

¹ rt_servo counts misses against ideal release times and adds the 58 skipped releases. Generic `--thread` mode measures from
each wake-up, so it sees the 58 late jobs.

## What the analyzer showed

- **Inversion is blamed correctly.** Worst miss, cycle 1,004: `rt-control` (prio 50) was MUTEX-blocked for 6.8 ms on the shared mutex.
  The mutex was owned by `logger` (prio 10), which stayed at prio 10 (no inheritance) and sat READY while `hog` (prio 30) ran on cpu0.
  The fix suggested is `PTHREAD_PRIO_INHERIT`. Across all cycles, the task blocked on the mutex in 1,292 cycles and the owner was never boosted.
- **Inheritance is shown to fix it.** In `inherit` the task still blocks on the same mutex, in 1,218 cycles. The trace shows the owner
  boosted **10 → 50 in all 1,218**, and the longest wait is 200 µs, which is exactly the logger's critical section. The remaining 4 misses
  are not the application's fault. In 3 of them no interrupt reached cpu0 for 1.9–2.8 ms (the clock ticks every 1 ms), so the host
  delayed the vCPU.
- **Message-passing priority inheritance.** In `msg` the server handled all 2,991 messages at the client's priority 50. In `msgfixed`
  it handled all 2,283 at its own priority 10, and the hog preempted it for up to 7 ms.
- **Direct preemption.** In `preempt` every app-caused miss names `watchdog` (prio 60 > 50) and the CPU.
- **Unmodified binaries work too.** The first entry's `rt_servo` has no trace markers. `--thread rt_servo --period-us 1000 --deadline-us 500`
  rebuilt its cycles from the thread's wake-ups and blamed all 58 late jobs on the watchdog.

## Validation

- The `.kev` reader agrees with the SDP's host `traceprinter` on every thread and user event: count, CPU and 64-bit timestamp
  (`tests/test_kev.py`; golden data in `tests/golden/`).
- Jitterscope's miss count equals jsc-demo's own on-target count in all six scenarios (`tests/test_analyze.py`).
- `tracelogger` reported no dropped events (no CONTROL/DROPPED in any trace).

## Files

- `traces/*.kev.gz`: raw tracelogger output, gzipped. Copies are in `samples/` for the tests.
- `reports/<s>.txt` and `.ansi`: terminal report. `.json`: machine-readable. `.html`: self-contained report with the zoomable timeline.
- `reports/<s>.target.txt`: what jsc-demo and tracelogger printed on the target. `target.txt`: `uname -a` and `pidin info`.
- `compare.txt`: `jitterscope compare` over all six.
