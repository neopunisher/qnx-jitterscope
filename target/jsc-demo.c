/*
 * jsc-demo - a 1 kHz real-time task for QNX 8.0 that misses its deadline on
 * purpose, in several different ways, and marks every cycle in the QNX kernel
 * event trace so that jitterscope can explain each miss.
 *
 * QNX APIs used (see README "Where QNX is used"):
 *   ChannelCreate / ConnectAttach / SIGEV_PULSE_INIT / TimerCreate /
 *   TimerSettime(TIMER_ABSTIME|TIMER_PRECISE) / MsgReceivePulse  - the release clock
 *   TraceEvent(_NTO_TRACE_INSERTSUSEREVENT / _NTO_TRACE_INSERTUSRSTREVENT)
 *                                                  - cycle markers in the .kev trace
 *   ThreadCtl(_NTO_TCTL_RUNMASK)                   - pin threads to one CPU
 *   pthread_mutexattr_setprotocol(PTHREAD_PRIO_NONE / PTHREAD_PRIO_INHERIT)
 *   MsgSend / MsgReceive / MsgReply, ChannelCreate(_NTO_CHF_FIXED_PRIORITY)
 *                                                  - message-passing priority inheritance
 *   ClockCycles                                    - busy-work timing
 *
 * Scenarios (--scenario):
 *   clean      the RT task alone                                     -> baseline
 *   inversion  RT task shares a PTHREAD_PRIO_NONE mutex with a prio-10
 *              "logger"; a prio-30 "hog" preempts the logger while it holds
 *              the mutex                                            -> unbounded priority inversion
 *   inherit    same threads, mutex is PTHREAD_PRIO_INHERIT (QNX default) -> fixed
 *   msg        RT task MsgSend()s to a prio-10 server process each cycle; the
 *              hog runs too. The server inherits the client's priority  -> on time
 *   msgfixed   same, server channel created with _NTO_CHF_FIXED_PRIORITY
 *              (no inheritance)                                     -> misses
 *   preempt    a prio-60 "watchdog" thread above the RT task burns 1.5 ms
 *              bursts on the same CPU                                -> direct preemption
 *
 * User trace event codes (class _NTO_TRACE_USER), all 2 x 32-bit payloads:
 *   JSC_EV_START  (100)  cycle, wake latency in ns   (release -> running)
 *   JSC_EV_END    (101)  cycle, response time in ns  (release -> done)
 *   JSC_EV_MISS   (102)  cycle, ns past the deadline
 *   JSC_EV_CONFIG (110)  string "jsc-demo scenario=... period_ns=... deadline_ns=..."
 *
 * Copyright (c) 2026 Carter Cole. MIT License.
 */
#include <errno.h>
#include <getopt.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>
#include <sys/trace.h>
#include <sys/wait.h>

#define JSC_EV_START 100
#define JSC_EV_END 101
#define JSC_EV_MISS 102
#define JSC_EV_CONFIG 110

#define PULSE_RELEASE (_PULSE_CODE_MINAVAIL + 1)
#define TICK_LEAD_NS 50000ull

static struct {
    const char *scenario;
    uint64_t period_ns, deadline_ns, work_ns;
    double duration_s;
    int prio, cpu;
    int quiet;
} cfg = {"clean", 1000000, 500000, 100000, 5.0, 50, 0, 0};

static volatile int stop_flag;
static uint64_t cps; /* ClockCycles per second */

static uint64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

/* Burn CPU for `ns` nanoseconds of *running* time measured with ClockCycles.
 * Wall-clock spinning would finish early if we were preempted; this way a
 * preempted thread keeps its critical section exactly as long as it says. */
static void spin_ns(uint64_t ns)
{
    uint64_t need = ns * cps / 1000000000ull, done = 0;
    uint64_t last = ClockCycles();
    while (done < need) {
        uint64_t c = ClockCycles();
        uint64_t d = c - last;
        last = c;
        /* a gap > 20 us means we were not running: don't count it */
        if (d < cps / 50000)
            done += d;
    }
}

static void set_self(const char *name, int prio, int cpu)
{
    pthread_setname_np(pthread_self(), name);
    struct sched_param sp = {.sched_priority = prio};
    int err = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    if (err != EOK)
        fprintf(stderr, "[%s] SCHED_FIFO/%d: %s\n", name, prio, strerror(err));
    if (cpu >= 0 && ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)(1u << cpu)) == -1)
        fprintf(stderr, "[%s] runmask cpu%d: %s\n", name, cpu, strerror(errno));
}

/* ------------------------------------------------------------------ */
/* shared state for the mutex scenarios                                 */
static pthread_mutex_t shared_mtx;
static volatile uint64_t shared_log[64];

static void *logger_main(void *arg)
{
    (void)arg;
    set_self("logger", 10, cfg.cpu);
    unsigned n = 0;
    /* CPU-bound at the lowest priority: it holds the lock 2/3 of the time it
     * runs, so whenever the hog wakes up it is likely to catch the logger
     * inside its critical section. */
    while (!stop_flag) {
        pthread_mutex_lock(&shared_mtx);
        spin_ns(200000); /* "format and flush a log record": 200 us under the lock */
        shared_log[n++ & 63] = ClockCycles();
        pthread_mutex_unlock(&shared_mtx);
        spin_ns(100000);   /* 100 us of unlocked work */
        if (n % 50 == 0) { /* breathe every ~15 ms */
            struct timespec ts = {0, 1000000};
            nanosleep(&ts, NULL);
        }
    }
    return NULL;
}

static void *hog_main(void *arg)
{
    (void)arg;
    set_self("hog", 30, cfg.cpu);
    while (!stop_flag) {
        spin_ns(6000000); /* "telemetry compression": 6 ms bursts ... */
        struct timespec ts = {0, 14000000}; /* ... every 20 ms */
        nanosleep(&ts, NULL);
    }
    return NULL;
}

static void *watchdog_main(void *arg)
{
    (void)arg;
    set_self("watchdog", 60, cfg.cpu);
    while (!stop_flag) {
        spin_ns(1500000); /* 1.5 ms of work above the RT task's priority */
        struct timespec ts = {0, 48500000};
        nanosleep(&ts, NULL);
    }
    return NULL;
}

/* ------------------------------------------------------------------ */
/* message-passing server (separate process)                            */
static int server_main(int fixed, int wfd)
{
    /* The server runs at priority 10 on the same CPU. With a normal channel,
     * a MsgSend from a prio-50 client makes the receiving thread run at 50
     * until it replies; _NTO_CHF_FIXED_PRIORITY turns that inheritance off. */
    set_self("server", 10, cfg.cpu);
    int chid = ChannelCreate(fixed ? _NTO_CHF_FIXED_PRIORITY : 0);
    if (chid == -1) {
        perror("ChannelCreate");
        return 1;
    }
    if (write(wfd, &chid, sizeof chid) != sizeof chid)
        return 1;
    close(wfd);
    struct {
        uint32_t cycle;
    } msg;
    for (;;) {
        struct _msg_info info;
        int rcvid = MsgReceive(chid, &msg, sizeof msg, &info);
        if (rcvid == -1) {
            if (errno == EINTR)
                continue;
            break;
        }
        if (rcvid == 0) /* pulse: disconnect etc. */
            continue;
        spin_ns(150000); /* "read the sensor bus": 150 us per request */
        uint32_t reply = msg.cycle * 2u;
        MsgReply(rcvid, EOK, &reply, sizeof reply);
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* release timer: TimerCreate + pulse, absolute one-shot re-armed every cycle */
struct rtimer {
    int chid, coid, id;
    uint64_t next_ns;
    unsigned flags;
};

static int arm_at(struct rtimer *t, uint64_t when)
{
    struct _itimer it = {.nsec = when, .interval_nsec = 0};
    return TimerSettime(t->id, (int)t->flags, &it, NULL);
}

static int rtimer_init(struct rtimer *t, int prio)
{
    t->chid = ChannelCreate(_NTO_CHF_PRIVATE);
    if (t->chid == -1)
        return -1;
    t->coid = ConnectAttach(0, 0, t->chid, _NTO_SIDE_CHANNEL, 0);
    if (t->coid == -1)
        return -1;
    struct sigevent ev;
    SIGEV_PULSE_INIT(&ev, t->coid, prio, PULSE_RELEASE, 0);
    t->id = TimerCreate(CLOCK_MONOTONIC, &ev);
    if (t->id == -1)
        return -1;
    t->flags = TIMER_ABSTIME | TIMER_PRECISE;
    if (arm_at(t, now_ns() + cfg.period_ns) == -1) {
        t->flags = TIMER_ABSTIME;
        if (arm_at(t, now_ns() + cfg.period_ns) == -1)
            return -1;
    }
    /* align releases just before a kernel tick (see rt_servo, first entry) */
    struct _pulse p;
    while (MsgReceivePulse(t->chid, &p, sizeof p, NULL) == -1 && errno == EINTR) {
    }
    t->next_ns = now_ns() + 2 * cfg.period_ns - TICK_LEAD_NS;
    return arm_at(t, t->next_ns);
}

/* wait for the next release; returns its ideal time */
static uint64_t rtimer_wait(struct rtimer *t, unsigned *skipped)
{
    struct _pulse p;
    for (;;) {
        if (MsgReceivePulse(t->chid, &p, sizeof p, NULL) == -1) {
            if (errno == EINTR)
                continue;
            return 0;
        }
        if (p.code == PULSE_RELEASE)
            break;
    }
    uint64_t now = now_ns();
    *skipped = 0;
    while (t->next_ns + cfg.period_ns <= now) {
        t->next_ns += cfg.period_ns;
        (*skipped)++;
    }
    uint64_t rel = t->next_ns;
    t->next_ns += cfg.period_ns;
    arm_at(t, t->next_ns);
    return rel;
}

static void usage(void)
{
    fprintf(stderr,
            "usage: jsc-demo [--scenario clean|inversion|inherit|msg|msgfixed|preempt]\n"
            "                [--duration-s 5] [--period-us 1000] [--deadline-us 500]\n"
            "                [--work-us 100] [--prio 50] [--cpu 0] [--quiet]\n");
}

int main(int argc, char **argv)
{
    static const struct option lo[] = {
        {"scenario", 1, 0, 's'}, {"duration-s", 1, 0, 'd'}, {"period-us", 1, 0, 'p'},
        {"deadline-us", 1, 0, 'D'}, {"work-us", 1, 0, 'w'}, {"prio", 1, 0, 'P'},
        {"cpu", 1, 0, 'c'}, {"quiet", 0, 0, 'q'}, {"help", 0, 0, 'h'}, {0, 0, 0, 0}};
    int o;
    while ((o = getopt_long(argc, argv, "s:d:p:D:w:P:c:qh", lo, NULL)) != -1) {
        switch (o) {
        case 's': cfg.scenario = optarg; break;
        case 'd': cfg.duration_s = atof(optarg); break;
        case 'p': cfg.period_ns = strtoull(optarg, 0, 10) * 1000ull; break;
        case 'D': cfg.deadline_ns = strtoull(optarg, 0, 10) * 1000ull; break;
        case 'w': cfg.work_ns = strtoull(optarg, 0, 10) * 1000ull; break;
        case 'P': cfg.prio = atoi(optarg); break;
        case 'c': cfg.cpu = atoi(optarg); break;
        case 'q': cfg.quiet = 1; break;
        default: usage(); return o == 'h' ? 0 : 2;
        }
    }
    const char *s = cfg.scenario;
    int sc_mutex = !strcmp(s, "inversion") || !strcmp(s, "inherit");
    int sc_msg = !strcmp(s, "msg") || !strcmp(s, "msgfixed");
    int sc_preempt = !strcmp(s, "preempt");
    if (!sc_mutex && !sc_msg && !sc_preempt && strcmp(s, "clean")) {
        usage();
        return 2;
    }
    cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;

    /* message scenarios: fork the server before any threads exist */
    pid_t server = -1;
    int coid = -1;
    if (sc_msg) {
        int pfd[2];
        if (pipe(pfd) == -1) {
            perror("pipe");
            return 1;
        }
        server = fork();
        if (server == 0) {
            close(pfd[0]);
            _exit(server_main(!strcmp(s, "msgfixed"), pfd[1]));
        }
        close(pfd[1]);
        int chid;
        if (read(pfd[0], &chid, sizeof chid) != sizeof chid) {
            fprintf(stderr, "server did not start\n");
            return 1;
        }
        coid = ConnectAttach(0, server, chid, _NTO_SIDE_CHANNEL, 0);
        if (coid == -1) {
            perror("ConnectAttach");
            return 1;
        }
    }

    pthread_t th[3];
    int nth = 0;
    if (sc_mutex) {
        pthread_mutexattr_t ma;
        pthread_mutexattr_init(&ma);
        pthread_mutexattr_setprotocol(&ma, !strcmp(s, "inherit") ? PTHREAD_PRIO_INHERIT : PTHREAD_PRIO_NONE);
        pthread_mutex_init(&shared_mtx, &ma);
        pthread_create(&th[nth++], NULL, logger_main, NULL);
    }
    if (sc_mutex || sc_msg)
        pthread_create(&th[nth++], NULL, hog_main, NULL);
    if (sc_preempt)
        pthread_create(&th[nth++], NULL, watchdog_main, NULL);

    set_self("rt-control", cfg.prio, cfg.cpu);

    char banner[160];
    snprintf(banner, sizeof banner,
             "jsc-demo scenario=%s period_ns=%llu deadline_ns=%llu prio=%d cpu=%d", s,
             (unsigned long long)cfg.period_ns, (unsigned long long)cfg.deadline_ns, cfg.prio, cfg.cpu);
    TraceEvent(_NTO_TRACE_INSERTUSRSTREVENT, JSC_EV_CONFIG, banner);
    if (!cfg.quiet)
        printf("%s\n", banner);

    struct rtimer t;
    if (rtimer_init(&t, cfg.prio) == -1) {
        perror("timer");
        return 1;
    }
    uint64_t ncycles = (uint64_t)(cfg.duration_s * 1e9 / (double)cfg.period_ns);
    uint64_t misses = 0, worst = 0, skipped_total = 0;
    /* c is the release index (time = c periods after the first release), so the
     * run lasts --duration-s even when overruns make whole releases be skipped,
     * and cycle numbers in the trace map directly to time. */
    uint64_t jobs = 0;
    for (uint64_t c = 0; c < ncycles; c++) {
        unsigned skipped;
        uint64_t rel = rtimer_wait(&t, &skipped);
        if (!rel)
            break;
        skipped_total += skipped;
        c += skipped;
        if (c >= ncycles)
            break;
        jobs++;
        uint64_t wake = now_ns() - rel;
        TraceEvent(_NTO_TRACE_INSERTSUSEREVENT, JSC_EV_START, (int)c, (int)(uint32_t)wake);

        /* the control law: half before, half after touching shared state */
        spin_ns(cfg.work_ns / 2);
        if (sc_mutex) {
            pthread_mutex_lock(&shared_mtx);
            shared_log[c & 63] ^= c;
            pthread_mutex_unlock(&shared_mtx);
        } else if (sc_msg) {
            uint32_t m = (uint32_t)c, r;
            MsgSend(coid, &m, sizeof m, &r, sizeof r);
        }
        spin_ns(cfg.work_ns / 2);

        uint64_t resp = now_ns() - rel;
        TraceEvent(_NTO_TRACE_INSERTSUSEREVENT, JSC_EV_END, (int)c, (int)(uint32_t)resp);
        if (resp > cfg.deadline_ns) {
            misses++;
            TraceEvent(_NTO_TRACE_INSERTSUSEREVENT, JSC_EV_MISS, (int)c,
                       (int)(uint32_t)(resp - cfg.deadline_ns));
        }
        if (resp > worst)
            worst = resp;
    }
    stop_flag = 1;
    for (int i = 0; i < nth; i++)
        pthread_join(th[i], NULL);
    if (server > 0) {
        kill(server, SIGTERM);
        waitpid(server, NULL, 0);
    }
    printf("jsc-demo %s: %llu cycles run, %llu deadline misses (%.2f%%), worst response %.1f us, "
           "%llu releases skipped (overruns)\n",
           s, (unsigned long long)jobs, (unsigned long long)misses,
           jobs ? 100.0 * (double)misses / (double)jobs : 0.0, (double)worst / 1000.0,
           (unsigned long long)skipped_total);
    return 0;
}
