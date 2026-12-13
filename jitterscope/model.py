"""Scheduling model rebuilt from a QNX kernel event trace.

From the raw events this builds:
  * per-thread state timelines (state, priority, CPU) from the THREAD class,
  * per-CPU "who was running" timelines from THRUNNING events,
  * mutex kernel calls (SyncMutexLock/Unlock with the mutex address and owner),
  * message passing (MsgSend -> SND_MESSAGE -> REC_MESSAGE -> REPLY_MESSAGE),
  * interrupt deliveries, and the user events emitted with TraceEvent().
"""
from __future__ import annotations

import bisect
from collections import defaultdict
from dataclasses import dataclass, field

from . import kev
from .kev import (C_COMM, C_INT, C_KERCALL, C_PR_TH, C_SYSTEM, C_USER, SYS_TIMER, COMM_REPLY, COMM_RMSG, COMM_SMSG,
                  INT_DELIVER, KC_EXIT, KER_MSG_SENDV, KER_MSG_SENDVNC, KER_SYNC_MUTEX_LOCK,
                  KER_SYNC_MUTEX_UNLOCK, PR_CREATE_P_NAME, PR_NAME_T, ST_RUNNING, STATES)

POLICIES = {1: "FIFO", 2: "RR", 3: "OTHER", 4: "SPORADIC", 8: "INTR"}


@dataclass
class Thread:
    pid: int
    tid: int
    name: str = ""
    # state changes: parallel lists, state holds until the next change
    t: list = field(default_factory=list)
    state: list = field(default_factory=list)
    prio: list = field(default_factory=list)
    cpu: list = field(default_factory=list)   # CPU the thread ran on (RUNNING) or last ran on

    @property
    def key(self):
        return (self.pid, self.tid)

    def at(self, ts: int) -> int:
        """Index of the state in force at time ts (-1 if before the first event)."""
        return bisect.bisect_right(self.t, ts) - 1

    def segments(self, t0: int, t1: int):
        """Yield (start, end, state, prio, cpu) clipped to [t0, t1)."""
        i = max(self.at(t0), 0)
        n = len(self.t)
        while i < n and self.t[i] < t1:
            s = max(self.t[i], t0)
            e = min(self.t[i + 1] if i + 1 < n else t1, t1)
            if e > s:
                yield s, e, self.state[i], self.prio[i], self.cpu[i]
            i += 1


@dataclass
class MutexOp:
    t: int
    thread: tuple
    sync: int
    owner_raw: int
    lock: bool


@dataclass
class MsgSend:
    t: int            # SND_MESSAGE time
    client: tuple
    server_pid: int
    rcvid: int
    received: int = 0       # REC_MESSAGE time
    server: tuple = None    # receiving thread
    replied: int = 0        # REPLY_MESSAGE time
    coid: int = -1


class Model:
    def __init__(self, tr: kev.Trace):
        self.tr = tr
        self.threads: dict[tuple, Thread] = {}
        self.pnames: dict[int, str] = {}
        self.cpu_t = defaultdict(list)     # cpu -> start times of running segments
        self.cpu_who = defaultdict(list)   # cpu -> thread key
        self.cpu_prio = defaultdict(list)  # cpu -> prio it ran at
        self.mutex_ops: list[MutexOp] = []
        self.sends: list[MsgSend] = []
        self.ints = defaultdict(list)      # cpu -> [t]
        self.user = []                     # (t, cpu, thread key, code, words, text or None)
        self.timer_fires = defaultdict(list)  # pid -> [t] timer expiries (SYSTEM/TIMER)
        self.t_start = tr.events[0].t if tr.events else 0
        self.t_end = tr.events[-1].t if tr.events else 0
        self._build()

    # ------------------------------------------------------------------
    def thread(self, pid, tid) -> Thread:
        k = (pid, tid)
        th = self.threads.get(k)
        if th is None:
            th = self.threads[k] = Thread(pid, tid)
        return th

    def label(self, key) -> str:
        th = self.threads.get(key)
        pname = self.pnames.get(key[0], "").rsplit("/", 1)[-1]
        tname = th.name if th and th.name else ""
        if key[0] == 1 and tname:
            return tname
        if tname and tname != str(key[1]):
            return f"{tname}" if pname in ("", tname) else f"{pname}/{tname}"
        return f"{pname or 'pid ' + str(key[0])} tid {key[1]}"

    def base_prio(self, key) -> int:
        """The thread's own priority: the one it most often had (boosts are temporary)."""
        th = self.threads.get(key)
        if not th or not th.prio:
            return 0
        if not hasattr(th, "_base"):
            from collections import Counter
            th._base = Counter(th.prio).most_common(1)[0][0]
        return th._base

    def is_idle(self, key) -> bool:
        th = self.threads.get(key)
        return key[0] == 1 and th is not None and th.name.startswith("idle")

    def is_kernel_irq(self, key, prio) -> bool:
        """procnto's clock/IPI threads and interrupt service threads run at 254/255."""
        return prio >= 254

    # ------------------------------------------------------------------
    def _build(self):
        running = {}        # cpu -> thread key
        last_send = {}      # client key -> pending MsgSend coid
        by_rcvid = {}       # (server pid, rcvid) -> MsgSend awaiting receive
        by_client = {}      # client key -> MsgSend awaiting reply
        for e in self.tr.events:
            c = e.cls
            if c == C_PR_TH:
                w = e.words
                if e.ev < 64:
                    if len(w) < 2:
                        continue
                    th = self.thread(w[0], w[1])
                    prio = w[2] if len(w) >= 4 else (th.prio[-1] if th.prio else 0)
                    if e.ev == ST_RUNNING:
                        cpu = e.cpu
                        running[cpu] = th.key
                        self.cpu_t[cpu].append(e.t)
                        self.cpu_who[cpu].append(th.key)
                        self.cpu_prio[cpu].append(prio)
                    else:
                        cpu = th.cpu[-1] if th.cpu else e.cpu
                    th.t.append(e.t)
                    th.state.append(e.ev)
                    th.prio.append(prio)
                    th.cpu.append(cpu)
                elif e.ev == PR_NAME_T and len(w) >= 2:
                    self.thread(w[0], w[1]).name = e.text(2)
                elif e.ev == PR_CREATE_P_NAME and len(w) >= 2:
                    self.pnames[w[1]] = e.text(2)
            elif c == C_KERCALL:
                n = e.ev & 0x7F
                if e.ev & KC_EXIT:
                    continue
                who = running.get(e.cpu)
                if who is None:
                    continue
                if n in (KER_SYNC_MUTEX_LOCK, KER_SYNC_MUTEX_UNLOCK) and len(e.words) >= 4:
                    self.mutex_ops.append(MutexOp(e.t, who, e.u64(0), e.words[3], n == KER_SYNC_MUTEX_LOCK))
                elif n in (KER_MSG_SENDV, KER_MSG_SENDVNC) and e.words:
                    last_send[who] = e.words[0]
            elif c == C_COMM:
                who = running.get(e.cpu)
                if e.ev == COMM_SMSG and who is not None:
                    s = MsgSend(e.t, who, e.words[1], e.words[0], coid=last_send.pop(who, -1))
                    self.sends.append(s)
                    by_rcvid[(s.server_pid, s.rcvid)] = s
                    by_client[who] = s
                elif e.ev == COMM_RMSG and who is not None:
                    s = by_rcvid.pop((e.words[1], e.words[0]), None)
                    if s is not None:
                        s.received, s.server = e.t, who
                elif e.ev == COMM_REPLY:
                    s = by_client.pop((e.words[1], e.words[0]), None)
                    if s is not None:
                        s.replied = e.t
            elif c == C_SYSTEM and e.ev == SYS_TIMER and len(e.words) >= 2:
                self.timer_fires[e.words[0]].append(e.t)
            elif c == C_INT and e.ev == INT_DELIVER:
                self.ints[e.cpu].append(e.t)
            elif c == C_USER:
                who = running.get(e.cpu)
                txt = e.text() if e.combined else None
                self.user.append((e.t, e.cpu, who, e.ev, e.words, txt))
        self._mutex_t = [m.t for m in self.mutex_ops]
        self._send_t = [s.t for s in self.sends]

    # ------------------------------------------------------------------
    def running_on(self, cpu: int, t0: int, t1: int):
        """Yield (start, end, key, prio) of what ran on `cpu` within [t0, t1)."""
        ts = self.cpu_t.get(cpu, [])
        i = max(bisect.bisect_right(ts, t0) - 1, 0)
        n = len(ts)
        while i < n and ts[i] < t1:
            s = max(ts[i], t0)
            e = min(ts[i + 1] if i + 1 < n else t1, t1)
            if e > s:
                yield s, e, self.cpu_who[cpu][i], self.cpu_prio[cpu][i]
            i += 1

    def timer_fire(self, pid: int, t0: int, t1: int):
        """First timer expiry for process `pid` in [t0, t1], or None."""
        ts = self.timer_fires.get(pid, [])
        i = bisect.bisect_left(ts, t0)
        return ts[i] if i < len(ts) and ts[i] <= t1 else None

    def timer_fire_before(self, pid: int, t0: int, t1: int):
        """Last timer expiry for process `pid` in [t0, t1], or None."""
        ts = self.timer_fires.get(pid, [])
        i = bisect.bisect_right(ts, t1) - 1
        return ts[i] if i >= 0 and ts[i] >= t0 else None

    def int_gap(self, cpu: int, t: int):
        """Cycles between the last interrupt at/before t on cpu and the one before it."""
        ts = self.ints.get(cpu, [])
        i = bisect.bisect_right(ts, t) - 1
        return ts[i] - ts[i - 1] if i >= 1 else None

    def int_period(self, cpu: int):
        """Median interval between interrupts on cpu (the clock tick on an idle CPU)."""
        ts = self.ints.get(cpu, [])
        if len(ts) < 3:
            return None
        if not hasattr(self, "_intp"):
            self._intp = {}
        if cpu not in self._intp:
            d = sorted(b - a for a, b in zip(ts, ts[1:]))
            self._intp[cpu] = d[len(d) // 2]
        return self._intp[cpu]

    def interrupts(self, cpu: int, t0: int, t1: int) -> int:
        ts = self.ints.get(cpu, [])
        return bisect.bisect_left(ts, t1) - bisect.bisect_left(ts, t0)

    def owner_from_raw(self, raw: int):
        """Decode a mutex owner word: ((pid & 0x7fff) << 16) | tid (bit 31 = waiters).
        Verified against SyncMutexUnlock callers in QNX 8.0 traces."""
        raw &= 0x7FFFFFFF
        plo, tid = raw >> 16, raw & 0xFFFF
        for k in self.threads:
            if k[1] == tid and (k[0] & 0x7FFF) == plo:
                return k
        return None

    def mutex_wait(self, key, t_block: int):
        """The mutex `key` blocked on at t_block: (sync address, owner key)."""
        i = bisect.bisect_right(self._mutex_t, t_block) - 1
        while i >= 0 and t_block - self.mutex_ops[i].t < self.tr.cyc(2e6):
            m = self.mutex_ops[i]
            if m.thread == key and m.lock:
                owner = self.owner_from_raw(m.owner_raw)
                if owner is None:  # fall back: whoever unlocks it next
                    for m2 in self.mutex_ops[i + 1:]:
                        if m2.sync == m.sync and not m2.lock and m2.thread != key:
                            owner = m2.thread
                            break
                return m.sync, owner
            i -= 1
        return None, None

    def send_wait(self, key, t_block: int):
        """The MsgSend that `key` is SEND/REPLY-blocked in at t_block."""
        i = bisect.bisect_right(self._send_t, t_block + self.tr.cyc(5e3)) - 1
        while i >= 0 and t_block - self.sends[i].t < self.tr.cyc(5e6):
            s = self.sends[i]
            if s.client == key:
                return s
            i -= 1
        return None

    def state_name(self, st: int) -> str:
        return STATES.get(st, str(st))
