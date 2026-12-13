# Jitterscope

**Jitterscope explains, in plain words, why a QNX real-time task missed its deadline.**

Give it a kernel event trace (`.kev`) recorded with QNX's `tracelogger`. It finds every late cycle of your periodic task
and follows the chain of causes through the scheduler. That means who preempted the task, which mutex it was blocked on and who
owned it, whether priority inheritance boosted the owner, which server a `MsgSend()` was waiting on and at what priority it ran,
and whether a late clock interrupt or the hypervisor is to blame. It writes a terminal summary and a self-contained HTML report
with a zoomable per-CPU timeline.

```
MISS #1  cycle 1004 at t=1303.533 ms  Unbounded priority inversion (mutex)
  cycle 1004 finished 6.54 ms late (response 7.04 ms, deadline 500 us): jsc-demo/rt-control (tid 1,
  prio 50) was MUTEX-blocked for 6.82 ms on mutex 0x2f8b124280 owned by jsc-demo/logger (tid 2, prio
  10), which stayed at prio 10 (no priority inheritance) and sat READY for 6.68 ms while
  jsc-demo/hog (tid 3, prio 30) RAN for 6.53 ms on cpu0 -> unbounded priority inversion ...
  blame chain:
    jsc-demo/rt-control prio 50  RUNNING 109 us, READY 3 us
       MUTEX-blocked 6.82 ms on 0x2f8b124280 owned by jsc-demo/logger
       └─ jsc-demo/logger prio 10  RUNNING 149 us, READY 6.68 ms
             preempted by jsc-demo/hog prio 30 ran 6.53 ms
             preempted by clock_cpu_0 prio 254 ran 145 us
  fix: create the mutex with PTHREAD_PRIO_INHERIT (the QNX default) or PTHREAD_PRIO_PROTECT, ...
```

![HTML report](docs/img/report-inversion.png)

Category: **Developer Tooling & Host Tools**. Built for the QNX Global Hackathon 2026. MIT licensed.

## What's in the repo

| path | what |
|---|---|
| `jitterscope/` | the host analyzer (Python ≥ 3.10, standard library only) |
| `jitterscope/kev.py` | reader for the QNX `.kev` trace format (header, syspage, 16-byte events, combined events, per-CPU clock unwrapping) |
| `jitterscope/model.py` | rebuilds per-thread states and priorities, per-CPU run timelines, mutex kernel calls, message passing and interrupts |
| `jitterscope/analyze.py` | finds misses and builds the blame chains (the rules) |
| `jitterscope/text.py`, `html.py` | terminal and HTML reports |
| `target/jsc-demo.c` | the QNX workload: a 1 kHz task that misses deadlines on purpose in six ways, with trace markers |
| `target/jsc-capture.sh` | runs `tracelogger` around a command on the target |
| `image-cfg/` | `mkqnximage` snippets and script for the QNX 8.0 QEMU image |
| `docker/` | QEMU/KVM runner for the image (Docker, no root needed) |
| `samples/` | real traces recorded on QNX 8.0, so you can try the analyzer without a QNX target |
| `results/run1/` | the measurement run: traces, reports, `summary.md` |
| `tests/` | unit tests against `traceprinter` golden data and the recorded traces |

## Try it without QNX (host only)

Linux or macOS, Python 3.10 or newer, no packages needed:

```sh
./jsc samples/inversion.kev.gz                      # explain the misses
./jsc samples/inversion.kev.gz --html report.html   # + zoomable timeline
./jsc compare samples/{clean,inversion,inherit,msg,msgfixed,preempt}.kev.gz
./jsc samples/rt_servo.kev.gz --thread rt_servo --period-us 1000 --deadline-us 500   # a binary with no markers
python3 -m unittest discover -s tests -t .          # 17 tests
```

`pip install .` installs a `jitterscope` command that does the same as `./jsc`. Traces can be plain `.kev` or `.kev.gz`.

**On your own program:** record a trace with `tracelogger -w` while it runs. Then
`jitterscope trace.kev --thread <thread or process name> --period-us P --deadline-us D`. Without markers, a cycle runs from
the thread's wake-up to the moment it blocks again in its usual wait state (for example RECEIVE for a pulse-driven loop). For exact
release times, emit `TraceEvent(_NTO_TRACE_INSERTSUSEREVENT, 100, cycle, wake_ns)` at the start of each cycle and
`(..., 101, cycle, response_ns)` at the end, as `jsc-demo` does.

## Build and run on QNX 8.0

**Versions used:** QNX SDP 8.0 (QNX 8.0.0 target, kernel 2.8.0), the SDP's `qcc` with GCC 12.2.0 (`gcc_ntox86_64`). The host
was Ubuntu Linux x86_64 with Docker and KVM. Target: **QNX 8.0 x86_64 under QEMU/KVM**. The same code builds for aarch64le
(`make -C target ARCH=aarch64le`) but was only run on x86_64.

```sh
source ~/qnx800/qnxsdp-env.sh                 # QNX SDP 8.0 environment (qcc, mkqnximage)
make -C target                                # -> target/build/x86_64/jsc-demo
image-cfg/make-image.sh                       # mkqnximage --type=qemu --arch=x86_64 -> ./image/output
HEADLESS=1 docker/run-qemu.sh image/output    # boots in container "jsc-qemu", ssh on 127.0.0.1:2223
scripts/qssh uname -a                         # QNX jsc-qnx 8.0.0 ... x86_64
```

`image-cfg/make-image.sh` uses the SDP's stock QNX 8.0 QEMU image, which already contains the instrumented kernel
(`procnto-smp-instr`) and `tracelogger`. It adds `/system/bin/jsc-demo` and `/system/bin/jsc-capture` through a
`local/snippets/system_files.custom` buildfile snippet, plus your ssh public key (`SSH_KEY`, default `~/.ssh/id_ed25519.pub`).
`docker/run-qemu.sh` builds a small QEMU image the first time. It needs `/dev/kvm` and leaves two host cores busy (`cpu-pm=on`).
Stop it with `docker rm -f jsc-qemu`.

Capture and analyze one scenario:

```sh
scripts/qssh 'jsc-capture /data/inv.kev 4 -- jsc-demo --scenario inversion --duration-s 3'
scripts/qssh 'cat /data/inv.kev' > inv.kev
./jsc inv.kev --html inv.html
```

Or run the whole campaign, which captures all six scenarios plus the optional `rt_servo` and writes the reports:
`scripts/run-campaign.sh results/runN [path/to/rt_servo]`.

### jsc-demo scenarios

`jsc-demo --scenario S [--duration-s 3] [--period-us 1000] [--deadline-us 500] [--prio 50] [--cpu 0]`. Every scenario has a
1 kHz `rt-control` thread at SCHED_FIFO 50 on cpu0, released by a kernel timer pulse.

| scenario | setup | expected |
|---|---|---|
| `clean` | the RT task alone | baseline |
| `inversion` | RT task shares a `PTHREAD_PRIO_NONE` mutex with a prio-10 `logger`, and a prio-30 `hog` burns 6 ms every 20 ms | unbounded priority inversion |
| `inherit` | the same with `PTHREAD_PRIO_INHERIT` | fixed: blocking bounded by the 200 µs critical section |
| `msg` | RT task `MsgSend()`s to a prio-10 `server` process every cycle, hog running | server inherits prio 50 and stays on time |
| `msgfixed` | the same, server channel created with `_NTO_CHF_FIXED_PRIORITY` | server stays at 10, hog preempts it |
| `preempt` | a prio-60 `watchdog` burns 1.5 ms every 50 ms on cpu0 | direct preemption |

## Results (QNX 8.0, `results/run1`)

![misses per scenario](docs/img/misses.png)

| scenario | cycles | misses | worst late | cause jitterscope reports |
|---|---:|---:|---:|---|
| clean | 2,999 | 0 | — | — |
| inversion | 2,704 | 61 | 6.54 ms | 59 × unbounded priority inversion (culprit `hog`, owner `logger` never boosted) |
| inherit | 2,994 | 4 | 0.61 ms | no inversion. Owner boosted 10→50 in all 1,218 waits, longest wait 200 µs. 3 late clock interrupts (host) |
| msg | 2,991 | 4 | 4.37 ms | server ran at the client's prio 50 in all 2,991 calls. Misses: host / hypervisor |
| msgfixed | 2,283 | 287 | 6.89 ms | 143 × server ran at prio 10 without the client's priority (culprit `hog`), 141 knock-on |
| preempt | 2,942 | 59 | 0.17 ms | 58 × preempted by `watchdog` (prio 60) |

In every scenario the miss count from the trace equals jsc-demo's own count on the target. The `.kev` reader agrees with
the SDP's `traceprinter` on every thread and user event. See `results/run1/summary.md`.

These numbers come from a QNX 8.0 guest under KVM on a shared, loaded Linux host. Jitterscope attributes the handful of misses
that remain in the "fixed" scenarios to late clock interrupts and lost vCPU time, not to the application.

## How the analysis works

1. **Parse.** `kev.py` reads the `TRACE_*::` header, skips the syspage, and decodes 16-byte events. Each header word packs
   struct (simple/combined), CPU, class and event. It reassembles combined events (names, strings, wide kernel-call
   arguments) and unwraps the 32-bit `ClockCycles()` stamps per CPU from `CONTROL/TIME`, then merges all CPUs by time.
2. **Model.** `model.py` gets thread states and priorities from the THREAD class (wide mode carries priority and policy) and who ran on
   each CPU from `THRUNNING`. It records `SyncMutexLock`/`SyncMutexUnlock` arguments: mutex address and owner word, decoded as
   `(pid & 0x7fff) << 16 | tid`, checked against the unlocking thread. It follows message passing from `MsgSendv` (coid) through
   `SND_MESSAGE`, `REC_MESSAGE` and `REPLY_MESSAGE`, and also records interrupt deliveries, timer expiries and user events.
3. **Cycles.** Release time comes from the jsc markers (`release = start − wake_ns`), or from a thread's wake-ups in `--thread` mode.
4. **Blame.** For each miss it splits the task's time in `[release, end)` into RUNNING, READY, blocked states and wake delay:
   - READY: who ran on its CPU, at what priority (higher prio, same-prio peer, interrupt threads at 254/255)
   - MUTEX: the owner, and recursively the owner's time: was it boosted (inheritance), and who ran while it was READY?
     A lower-priority owner preempted by a thread with priority between owner and waiter means **unbounded priority inversion**.
   - SEND/REPLY: the server thread and its priority while handling the message. If it stayed below the client, the channel did not
     inherit (`_NTO_CHF_FIXED_PRIORITY`), plus who preempted it. If it was not yet receiving, inheritance had not started.
   - wake delay: the previous cycle overran into this release, or the timer expired late. If no interrupt reached the CPU for
     more than 1.5 ticks, the clock interrupt itself was late (on a VM: the host).
   - RUNNING much longer than the typical cycle with nothing visible: CPU time lost below the OS.

   The largest component becomes the verdict, with a culprit and a fix. Misses are grouped by (cause, culprit).
   Separately, an "evidence" pass over *all* cycles shows a fix working ("owner boosted 10→50 in 1,218 of 1,218 waits").
5. **Optional `--llm`:** sends the deterministic findings to any OpenAI-compatible endpoint (`JSC_LLM_URL`) for a prose summary.
   The analysis never depends on it.

## Where QNX is used

- **Kernel event trace format:** `jitterscope/kev.py` implements the `.kev` layout from `<sys/trace.h>` and
  `<sys/traceparser.h>` (SDP 8.0): `_NTO_TRACE_*` classes and events, `_TRACE_STRUCT_CB/CC/CE` combined events,
  `_NTO_TRACE_GETCPU`, `_TRACE_*_C` internal classes, `CONTROL/TIME` clock words, thread states from `<sys/states.h>`, and
  kernel call numbers from `<sys/kercalls.h>` (`__KER_SYNC_MUTEX_LOCK`, `__KER_MSG_SENDV`, …). It is checked against the
  SDP's `traceprinter` in `tests/test_kev.py`.
- **QNX scheduling semantics in the rules** (`jitterscope/analyze.py`): `PTHREAD_PRIO_INHERIT` vs `PTHREAD_PRIO_NONE`,
  priority inheritance through `MsgSend`/`MsgReceive`, `_NTO_CHF_FIXED_PRIORITY`, procnto's interrupt and clock threads
  (prio 254/255), the QNX mutex owner encoding.
- **`target/jsc-demo.c`** (QNX-only C, built with `qcc`):
  - `TraceEvent(_NTO_TRACE_INSERTSUSEREVENT / _NTO_TRACE_INSERTUSRSTREVENT)` for the cycle markers
  - `ChannelCreate`, `ConnectAttach`, `SIGEV_PULSE_INIT`, `TimerCreate`, `TimerSettime(TIMER_ABSTIME | TIMER_PRECISE)` and `MsgReceivePulse` for the release clock
  - `ThreadCtl(_NTO_TCTL_RUNMASK)` to pin threads
  - `pthread_mutexattr_setprotocol` to choose inheritance
  - `MsgSend`/`MsgReceive`/`MsgReply` and `ChannelCreate(_NTO_CHF_FIXED_PRIORITY)` for message passing
  - `ClockCycles`, and `SYSPAGE_ENTRY(qtime)`
- **`target/jsc-capture.sh`:** `tracelogger -w -s … -k … -b …` on the target.
- **Image and boot:** `image-cfg/make-image.sh` (`mkqnximage --type=qemu --arch=x86_64`), `image-cfg/snippets/system_files.custom`
  (buildfile lines for `/system`), `docker/run-qemu.sh` (boots the IFS and disk that mkqnximage writes).
- **Results from QNX 8.0:** `results/run1/` (traces recorded on the target, `target.txt` with `uname -a`) and `samples/`.

## Demo video

`video/out/jitterscope-demo.mp4` (2:51, with captions in `.srt`). `video/SCRIPT.md` has the shot list, the narration, and the steps to rebuild it from the recorded footage.

## Limitations

- Tested on x86_64 QNX 8.0 traces in wide mode (`tracelogger -w`). Fast-mode traces parse, but they carry no priorities or
  kernel-call arguments, so chains are shallower.
- Little-endian traces only (x86_64, aarch64le).
- Mutexes are attributed through `SyncMutexLock` kernel calls, so only contended locks appear, which are the ones that block.
  Condition variables, semaphores and rwlocks are reported as blocked time, without an owner chain.
- The HTML timeline embeds the whole trace. Multi-minute traces make large files.

## License

MIT, see `LICENSE`.
