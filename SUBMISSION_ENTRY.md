# Devpost entry text: Jitterscope

Paste-ready text for the Devpost form. Numbers come from the **QNX 8.0** run in `results/run1/` (Dec 13, 2026).
Only `[[REPO URL]]` and `[[YOUTUBE URL]]` are left to fill.

---

## Project name

Jitterscope: why did my QNX real-time task miss its deadline?

## Tagline (≤ 200 characters)

A host tool that reads QNX 8.0 kernel traces and explains each missed real-time deadline in plain words: who preempted it, which lock it waited on, and whether priority inheritance worked.

## Category

- **Developer Tooling & Host Tools.**
- This is Carter's second entry. It is a different project from the first (/dev/llm, an LLM resource manager next to a 1 kHz
  servo, Robotics & Medical). Jitterscope is a host-side analysis tool with its own QNX workload. It only reuses the first entry's
  `rt_servo` binary as one extra sample trace, unmodified.

## Inspiration

When a QNX control loop misses a deadline, the evidence is almost always in the kernel event trace: `tracelogger` records
every context switch, priority change, mutex call and message pass. But a 3-second trace is 100,000 events. Reading it means
scrolling a timeline and keeping the causal chain in your head: "my task was blocked… on a mutex… held by a low-priority
thread… which wasn't running because…". We wanted a tool that does that reasoning for you and prints the answer, the
way a senior real-time engineer would say it, with the fix.

## What it does

- **Reads QNX kernel event traces directly.** A from-scratch reader for the `.kev` format written by `tracelogger`, in plain Python
  with no dependencies. It handles the header, syspage, 16-byte events, combined events and per-CPU 64-bit clock reconstruction.
  It agrees with the SDP's own `traceprinter` on every thread and user event, timestamps included.
- **Rebuilds the scheduler's view:** per-CPU "who ran" timelines, every thread's state and priority over time, contended mutexes
  with their owners, message passing from `MsgSend` through receive and reply, interrupts, and timer expiries.
- **Finds every deadline miss.** It uses cycle markers emitted with `TraceEvent()`, or, for programs that have none, infers cycles
  from a thread's wake-ups (`--thread NAME --period-us P --deadline-us D`).
- **Builds a blame chain for each miss** and names the cause, the culprit and the fix:
  - *unbounded priority inversion*: the task was MUTEX-blocked on a lock owned by a lower-priority thread, which was not boosted
    and sat READY while a medium-priority thread ran
  - *server ran without the client's priority*: `MsgSend` to a server whose channel uses `_NTO_CHF_FIXED_PRIORITY`
  - *server had not reached MsgReceive yet*: no inheritance yet
  - *preempted by a higher-priority thread* or a same-priority peer, interrupt and kernel thread load, CPU migration
  - *late release*: the previous cycle overran, the timer expired late, or the **clock interrupt itself came late** (on a VM: the host),
    or CPU time was lost below the OS
- **Shows when a fix works.** An evidence pass over *all* cycles, including the ones that met the deadline, reports for example
  "priority inheritance boosted the owner 10→50 in 1,218 of 1,218 waits; longest wait 200 µs".
- **Outputs:** a colored terminal report, JSON, and a self-contained HTML report. The HTML report has a zoomable per-CPU timeline,
  lanes for the task, lock owner, server and culprit, the deadline lines, a response-time chart, and click-to-zoom on every miss.
  `jitterscope compare` prints a before/after table. An optional `--llm` flag has a local LLM narrate the (deterministic) findings.
- **Ships a QNX workload to prove it:** `jsc-demo`, a 1 kHz SCHED_FIFO task released by a kernel timer pulse, with six scenarios:
  clean, priority inversion (`PTHREAD_PRIO_NONE`), the same fixed with `PTHREAD_PRIO_INHERIT`, `MsgSend` to a server with
  inheritance, the same with `_NTO_CHF_FIXED_PRIORITY`, and a higher-priority thread.

Results on QNX 8.0 (3 s per scenario, 1 kHz, 500 µs deadline, `results/run1`):

| scenario | misses | worst late | what Jitterscope found |
|---|---:|---:|---|
| clean | 0 | — | — |
| inversion (`PTHREAD_PRIO_NONE`) | 61 | 6.54 ms | 59 × unbounded priority inversion: `hog` (prio 30) ran while lock owner `logger` (prio 10) was never boosted |
| inherit (`PTHREAD_PRIO_INHERIT`) | 4 | 0.61 ms | no inversion: owner boosted 10→50 in all 1,218 waits, longest 200 µs. The 4 misses were late clock interrupts from the host |
| msg (server inherits) | 4 | 4.37 ms | server ran at the client's priority 50 in all 2,991 calls. Misses caused by the host |
| msgfixed (`_NTO_CHF_FIXED_PRIORITY`) | 287 | 6.89 ms | 143 × server ran at prio 10 without the client's priority and was preempted by `hog`. 141 knock-on |
| preempt (prio-60 thread) | 59 | 0.17 ms | 58 × preempted by `watchdog` (prio 60) on cpu0 |

In every scenario the miss count from the trace equals the count jsc-demo measured itself on the target. Jitterscope also analyzed
our first entry's unmodified `rt_servo` binary, which has no markers, from wake-ups alone. It blamed all 58 late jobs on the
priority-60 thread running beside it.

## How we built it

- **Target side (C, QNX SDP 8.0, `qcc` / GCC 12.2, x86_64):**
  - `target/jsc-demo.c` uses `TimerCreate` + `TimerSettime(TIMER_ABSTIME | TIMER_PRECISE)` to send a pulse on a private channel
    (`ChannelCreate`, `ConnectAttach`, `SIGEV_PULSE_INIT`, `MsgReceivePulse`), and marks every cycle with
    `TraceEvent(_NTO_TRACE_INSERTSUSEREVENT)` plus a config string via `_NTO_TRACE_INSERTUSRSTREVENT`.
  - Its threads are pinned with `ThreadCtl(_NTO_TCTL_RUNMASK)`. The mutex scenarios use `pthread_mutexattr_setprotocol`.
  - The message scenarios fork a server that does `ChannelCreate(0 or _NTO_CHF_FIXED_PRIORITY)` / `MsgReceive` / `MsgReply`.
  - `target/jsc-capture.sh` wraps `tracelogger -w` (wide mode, so priorities and kernel-call arguments are recorded).
- **Image:** `mkqnximage --type=qemu --arch=x86_64` from the SDP, with a buildfile snippet that adds our binaries. It boots under
  QEMU/KVM in Docker (`docker/run-qemu.sh`), with vCPUs pinned to host cores.
- **Host side (Python 3, standard library only):**
  - `kev.py` implements the trace format from `<sys/trace.h>` / `<sys/traceparser.h>`.
  - `model.py` reconstructs scheduling state.
  - `analyze.py` holds the blame rules. It recurses through lock owners and servers, and decides inheritance from the priorities
    in the trace rather than from assumptions.
  - `html.py` draws the timeline on a canvas in one HTML file with the data embedded.
- **Verification:** golden data from the SDP's `traceprinter`. A test checks the reader against `traceprinter` live when the SDP is on
  `PATH`. Scenario tests on the committed QNX traces, and a cross-check of miss counts against the target's own measurements.

## Challenges we ran into

- **Undocumented corners of the trace format.** Kernel-call events encode the call number, an exit bit and a 64-bit-arguments bit
  in the event code. Combined events span several records. The clock is stored as 32-bit stamps that wrap every ~1.1 s per CPU.
  We found each detail by decoding real traces and diffing against `traceprinter` until all 41,053 thread and user events matched.
- **Who owns the mutex?** The trace gives the waiter and the mutex address, not a thread id for the owner. The owner word in
  `SyncMutexLock` turned out to be `(pid & 0x7fff) << 16 | tid`. We confirmed it against the thread that later calls `SyncMutexUnlock`,
  and fall back to that unlocker when decoding fails.
- **Making inversion actually happen.** Our first inversion scenario almost never inverted: logger and hog both woke on the same
  1 ms tick, so the hog never caught the logger inside its lock. A CPU-bound logger that holds the lock two-thirds of the time made it
  reproducible, about 2% of cycles.
- **The VM is part of the system.** At Docker's default CPU weight, even the clean scenario missed 2.4% of deadlines because host
  services preempted the vCPUs. At maximum weight it missed 0.02%. Rather than hide the leftovers, we taught Jitterscope to recognise
  them: a timer that expired late after no interrupt reached the CPU for 2–3 ticks is a late clock interrupt, and a cycle that ran
  40× longer than usual with nothing else visible is CPU time lost below the OS.
- **Overruns cascade.** A 6 ms inversion makes the next release late too. Those cycles are labelled "previous cycle overran" and
  point back to the root cause, so they don't count as a separate problem.

## Accomplishments that we're proud of

- Every inversion miss is blamed on the right thread, through the right lock, with the right fix. The same tool shows the fix
  working: 1,218 of 1,218 waits boosted.
- QNX message-passing priority inheritance is made visible: 2,991 of 2,991 messages handled at the client's priority with a normal
  channel, and 0 of 2,283 with `_NTO_CHF_FIXED_PRIORITY`.
- An honest answer for misses that aren't the application's fault.
- No dependencies: a judge can clone the repo and run it on the committed QNX traces with any Python 3.10+.
- It works on an unmodified binary from another project.

## What we learned

- The QNX kernel already records everything you need to explain a deadline miss. The hard part is turning 100,000 events into one
  sentence.
- Priority inheritance is the QNX default for mutexes and channels, so the bugs come from opting out
  (`PTHREAD_PRIO_NONE`, `_NTO_CHF_FIXED_PRIORITY`) or from inheritance that hasn't started yet (a server not yet in `MsgReceive`).
- In a VM, a "late timer" is often a late clock interrupt from the host. The trace can tell the two apart.

## What's next

- More blocking objects with owner chains: condvars (via the mutex they wait on), semaphores, rwlocks, and `InterruptWait` / IST latency per IRQ.
- Live mode: stream `tracelogger -f -` from the target and flag misses as they happen.
- Adaptive partitioning: explain misses caused by partition budgets (`APS` system events).
- An IDE-friendly export (Chrome trace / Perfetto JSON) with the blame annotations.
- Validation on hardware (aarch64le, Raspberry Pi) and with fast-mode traces.

## Built with

`qnx` `qnx-8.0` `qnx-sdp` `tracelogger` `python` `c` `qemu` `kvm` `docker` `html5-canvas` `real-time`

## Links

- Code (public, MIT): [[REPO URL]]
- Demo video (YouTube, public, under 3 minutes): [[YOUTUBE URL]]

## QNX evidence (where reviewers can verify the QNX connection)

- `jitterscope/kev.py`: QNX `.kev` trace format (`<sys/trace.h>`, `<sys/traceparser.h>`, `<sys/states.h>`, `<sys/kercalls.h>`), tested against SDP `traceprinter` in `tests/test_kev.py`
- `jitterscope/analyze.py`: rules for QNX priority inheritance (mutex protocols, message passing, `_NTO_CHF_FIXED_PRIORITY`), procnto interrupt/clock threads
- `target/jsc-demo.c`: `TraceEvent`, `TimerCreate`/`TimerSettime`, `ChannelCreate`/`ConnectAttach`/`SIGEV_PULSE_INIT`/`MsgReceivePulse`, `ThreadCtl(_NTO_TCTL_RUNMASK)`, `MsgSend`/`MsgReceive`/`MsgReply`, `pthread_mutexattr_setprotocol`
- `target/jsc-capture.sh`: `tracelogger -w` on the target
- `target/Makefile`: `qcc -Vgcc_ntox86_64` (SDP 8.0, GCC 12.2)
- `image-cfg/make-image.sh`, `image-cfg/snippets/system_files.custom`: `mkqnximage` QNX 8.0 QEMU image
- `docker/run-qemu.sh`: QEMU/KVM runner for that image
- `results/run1/`: traces recorded on QNX 8.0 (`target.txt` shows `uname -a`: `QNX jsc-qnx 8.0.0 … x86_64`), reports and `summary.md`
- Build/run instructions: `README.md`. Target: QNX 8.0, QEMU x86_64 under KVM. Toolchain: QNX SDP 8.0 `qcc` (GCC 12.2.0). Host: Ubuntu Linux x86_64.

---

## Carter must confirm

- [ ] Create a **new** public repo under CarterCole, push this directory, and check that the MIT license shows in the About section.
- [ ] Fill `[[REPO URL]]` and `[[YOUTUBE URL]]`; search for `[[` before submitting.
- [ ] Video (`video/out/jitterscope-demo.mp4`) uploaded **public** on YouTube; it is under 3:00 and shows QNX 8.0 running (`uname -a`).
- [ ] Category: Developer Tooling & Host Tools.
- [ ] This entry is distinct from the /dev/llm entry (different category, different code). Only the `rt_servo` binary is reused, as a sample trace.
- [ ] Submitted by Tue Dec 15, 1:00 PM CT.
