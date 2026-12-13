"""Reader for QNX 8.0 kernel event trace files (.kev) written by tracelogger.

The format, as laid down by <sys/trace.h> and <sys/traceparser.h> in SDP 8.0 and
checked against the SDP's own `traceprinter` (see tests/test_kev.py):

* A text header: ``TRACE_HEADER_BEGIN::`` then ``TRACE_<KEY>::<value>`` pairs
  (no separators; keys are the _TRACE_HEADER_KEYWORDS() list plus any
  ``tracelogger -A`` attributes) up to ``TRACE_HEADER_END::``.
* ``TRACE_SYSPAGE_LEN`` bytes of the target's system page.
* 16-byte ``struct traceevent`` records: ``header, data[0..2]``; data[0] is the
  low 32 bits of ClockCycles(). The header packs::

      bits 31-30  struct   S (single), CB (combined begin), CC (cont.), CE (end)
      bits 29-24  CPU
      bits 14-10  internal class (_TRACE_*_C >> 10)
      bits  9-0   event

  Combined events span several records with the same header class/event; their
  payload is the concatenation of data[1..2] of every record.
* Events arrive in per-CPU kernel buffers, each opening with CONTROL/TIME
  (data = msb, lsb of the 64-bit clock) and CONTROL/BUFFER, so the clock's high
  word is tracked per CPU and the stream is merged by time afterwards.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field

# internal classes (_TRACE_*_C >> 10)
C_EMPTY, C_CONTROL, C_KERCALL, C_INT, C_PR_TH, C_SYSTEM, C_USER, C_COMM, C_QUIP, C_SEC, C_QVM, C_PMU = range(12)
CLASS_NAMES = ["EMPTY", "CONTROL", "KER_CALL", "INT", "PR_TH", "SYSTEM", "USER", "COMM", "QUIP", "SEC", "QVM", "PMU"]

ST_S, ST_CB, ST_CC, ST_CE = 0, 1, 2, 3

# <sys/states.h>
STATES = {
    0: "DEAD", 1: "RUNNING", 2: "READY", 3: "STOPPED", 4: "SEND", 5: "RECEIVE", 6: "REPLY",
    7: "MQ_SEND", 8: "MQ_RECEIVE", 9: "WAITPAGE", 10: "SIGSUSPEND", 11: "SIGWAITINFO",
    12: "NANOSLEEP", 13: "MUTEX", 14: "CONDVAR", 15: "JOIN", 16: "INTR", 17: "SEM",
    18: "WAITCTX", 19: "RWLOCK_READ", 20: "RWLOCK_WRITE", 21: "BARRIER", 22: "PIPE",
    24: "CREATE", 25: "DESTROY", 26: "MUON_MUTEX", 27: "TRACEBUFFER", 28: "INTR_ATTACH_EV",
    29: "TIMER_DELEGATE", 30: "SEND_NOTIFY",
}
ST_RUNNING, ST_READY, ST_SEND, ST_RECEIVE, ST_REPLY, ST_MUTEX = 1, 2, 4, 5, 6, 13
ST_CREATE, ST_DESTROY = 24, 25
# process/thread class events >= 64 (<sys/trace.h> _TRACE_PR_TH_*)
PR_CREATE_P, PR_DESTROY_P, PR_CREATE_P_NAME, PR_DESTROY_P_NAME, PR_NAME_T = 64, 128, 192, 256, 320

# kernel call event: low 7 bits = __KER_* number, 0x80 = exit, 0x200 = 64-bit (wide) args
KC_EXIT = 0x80
KC_64 = 0x200
# <sys/kercalls.h> (only the ones the analyzer reads; others print as numbers)
KERCALLS = {
    1: "TRACE_EVENT", 11: "MSG_SENDV", 12: "MSG_SENDVNC", 13: "MSG_ERROR", 14: "MSG_RECEIVEV",
    15: "MSG_REPLYV", 16: "MSG_READV", 20: "MSG_SEND_PULSE", 24: "MSG_RECEIVEPULSEV",
    35: "CHANNEL_CREATE", 39: "CONNECT_ATTACH", 46: "THREAD_CREATE", 52: "THREAD_CTL",
    58: "INTERRUPT_WAIT", 70: "TIMER_CREATE", 72: "TIMER_SETTIME", 75: "TIMER_TIMEOUT",
    77: "SYNC_RWLOCK", 78: "SYNC_CREATE", 80: "SYNC_MUTEX_LOCK", 81: "SYNC_MUTEX_UNLOCK",
    82: "SYNC_CONDVAR_WAIT", 83: "SYNC_CONDVAR_SIGNAL", 84: "SYNC_SEM_POST", 85: "SYNC_SEM_WAIT",
    89: "SCHED_SET", 90: "SCHED_YIELD",
}
KER_MSG_SENDV, KER_MSG_SENDVNC, KER_SYNC_MUTEX_LOCK, KER_SYNC_MUTEX_UNLOCK = 11, 12, 80, 81

# communication class (_NTO_TRACE_COMM_*)
COMM_SMSG, COMM_SPULSE, COMM_RMSG, COMM_RPULSE, COMM_SPULSE_EXE = 0, 1, 2, 3, 4
COMM_SIGNAL, COMM_REPLY, COMM_ERROR = 9, 10, 11
COMM_NAMES = {0: "SND_MESSAGE", 1: "SND_PULSE", 2: "REC_MESSAGE", 3: "REC_PULSE", 4: "SND_PULSE_EXE",
              5: "SND_PULSE_DIS", 6: "SND_PULSE_DEA", 7: "SND_PULSE_UN", 8: "SND_PULSE_QUN",
              9: "SIGNAL", 10: "REPLY_MESSAGE", 11: "MSG_ERROR"}

# control class
CTL_TIME, CTL_BUFFER, CTL_BUFFER_END, CTL_DROPPED = 1, 2, 4, 8
# interrupt class: _TRACE_INT_DELIVER
INT_DELIVER = 7
# system class
SYS_TIMER, SYS_IPI, SYS_SEND_IPI = 0x12, 0x10, 0x20


@dataclass(slots=True)
class Event:
    t: int          # 64-bit ClockCycles timestamp
    cpu: int
    cls: int        # internal class C_*
    ev: int         # event code within the class
    words: tuple    # payload words (data[1..2] of each record)
    combined: bool  # True if the event spanned several records
    seq: int = 0    # position in file (stable sort key)

    def u64(self, i: int) -> int:
        """words[i] | words[i+1] << 32 (64-bit pointer arguments in wide mode)."""
        return self.words[i] | (self.words[i + 1] << 32)

    def text(self, start: int = 0) -> str:
        """Payload from words[start:] as a NUL-terminated string."""
        b = b"".join(struct.pack("<I", w) for w in self.words[start:])
        return b.split(b"\0", 1)[0].decode("utf-8", "replace")

    @property
    def name(self) -> str:
        if self.cls == C_PR_TH and self.ev < 64:
            return "TH" + STATES.get(self.ev, str(self.ev))
        if self.cls == C_KERCALL:
            n = self.ev & 0x7F
            return ("KER_EXIT:" if self.ev & KC_EXIT else "KER_CALL:") + KERCALLS.get(n, str(n))
        if self.cls == C_COMM:
            return COMM_NAMES.get(self.ev, str(self.ev))
        return f"{CLASS_NAMES[self.cls] if self.cls < len(CLASS_NAMES) else self.cls}:{self.ev}"


@dataclass
class Trace:
    header: dict
    syspage: bytes
    events: list = field(default_factory=list)
    cycles_per_sec: int = 1
    ncpu: int = 1
    dropped: int = 0

    def ns(self, cycles: int) -> float:
        return cycles * 1e9 / self.cycles_per_sec

    def cyc(self, ns: float) -> int:
        return int(round(ns * self.cycles_per_sec / 1e9))


_KEY_RE = re.compile(rb"TRACE_([A-Z0-9_]+)::")


def parse_header(data: bytes) -> tuple[dict, int]:
    if not data.startswith(b"TRACE_HEADER_BEGIN::"):
        raise ValueError("not a QNX .kev trace (no TRACE_HEADER_BEGIN::)")
    end = data.find(b"TRACE_HEADER_END::")
    if end < 0:
        raise ValueError("truncated .kev header")
    body = data[len(b"TRACE_HEADER_BEGIN::"):end]
    hdr = {}
    ms = list(_KEY_RE.finditer(body))
    for i, m in enumerate(ms):
        stop = ms[i + 1].start() if i + 1 < len(ms) else len(body)
        hdr[m.group(1).decode()] = body[m.end():stop].decode("utf-8", "replace")
    return hdr, end + len(b"TRACE_HEADER_END::")


def read_kev(path: str) -> Trace:
    if str(path).endswith(".gz"):
        import gzip
        with gzip.open(path, "rb") as f:
            data = f.read()
    else:
        with open(path, "rb") as f:
            data = f.read()
    hdr, off = parse_header(data)
    if hdr.get("LITTLE_ENDIAN") != "TRUE":
        raise ValueError("only little-endian traces are supported (x86_64, aarch64le)")
    if "16 byte" not in hdr.get("ENCODING", "16 byte"):
        raise ValueError(f"unsupported encoding {hdr.get('ENCODING')}")
    splen = int(hdr.get("SYSPAGE_LEN", "0"))
    syspage = data[off:off + splen]
    off += splen
    tr = Trace(header=hdr, syspage=syspage,
               cycles_per_sec=int(hdr.get("CYCLES_PER_SEC", "1")), ncpu=int(hdr.get("CPU_NUM", "1")))

    n = (len(data) - off) // 16
    recs = struct.iter_unpack("<4I", memoryview(data)[off:off + 16 * n])
    msb = {}       # cpu -> current high word of the clock
    last = {}      # cpu -> last low word
    pending = {}   # cpu -> (header, t, words) of an open combined event
    evs = []
    seq = 0
    for h, t, a, b in recs:
        st = h >> 30
        cpu = (h >> 24) & 0x3F
        cls = (h >> 10) & 0x1F
        ev = h & 0x3FF
        if cls == C_CONTROL and ev == CTL_TIME and st == ST_S:
            msb[cpu] = a
            last[cpu] = b
            continue
        if cls == C_CONTROL and ev in (CTL_BUFFER, CTL_BUFFER_END):
            continue
        if cls == C_CONTROL and ev == CTL_DROPPED:
            tr.dropped += 1
        # unwrap the 32-bit clock per CPU
        hi = msb.get(cpu, 0)
        lo = last.get(cpu)
        if lo is not None and t < lo and lo - t > 0x80000000:
            hi += 1
            msb[cpu] = hi
        last[cpu] = t
        ts = (hi << 32) | t
        if st == ST_S:
            evs.append(Event(ts, cpu, cls, ev, (a, b), False, seq))
            seq += 1
        elif st == ST_CB:
            pending[cpu] = [ts, cls, ev, [a, b]]
        else:
            p = pending.get(cpu)
            if p is None or p[1] != cls or p[2] != ev:
                continue  # orphan continuation (buffer boundary); skip
            p[3].extend((a, b))
            if st == ST_CE:
                evs.append(Event(p[0], cpu, cls, ev, tuple(p[3]), True, seq))
                seq += 1
                del pending[cpu]
    evs.sort(key=lambda e: (e.t, e.seq))
    tr.events = evs
    return tr
