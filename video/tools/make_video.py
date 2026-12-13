# /// script
# requires-python = ">=3.11"
# dependencies = ["pyte", "pillow"]
# ///
"""make_video.py - assemble the Jitterscope demo video from real recordings, generated cards and a synthetic
narration track (adapted from the first entry's pipeline).

usage: uv run video/tools/make_video.py --piper PIPER_BIN --voice en_US-joe-medium.onnx [--out video/out]

Inputs (see video/SCRIPT.md "Producing the cut"):
  video/footage/qnx_{inversion,fix}.cast     recorded in the QNX 8.0 guest over ssh (termcast.py)
  video/footage/host_{analyze,compare}.cast  jitterscope on the host, on the traces just recorded
  video/footage/{inv,mfx}.webm               the HTML report, screen-recorded with Playwright (record_html.py)
  docs/img/misses.png                        results/run1 chart (scripts/plot_misses.py)
Outputs: OUT/jitterscope-demo.mp4 (1920x1080, H.264 + AAC), OUT/jitterscope-demo.srt, OUT/build/*.
Without --piper the video is built with captions only (silent).
"""
from __future__ import annotations

import argparse
import re
import subprocess
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
W, H, FPS = 1920, 1080, 30
BG, FG, DIM = (13, 17, 23), (230, 237, 243), (139, 148, 158)
BLUE, ORANGE, GREEN, RED, MAG = (88, 166, 255), (240, 136, 62), (63, 185, 80), (248, 81, 73), (219, 97, 162)
DEJAVU = "/usr/share/fonts/truetype/dejavu/"
SUB_BAND = 130          # px kept free above the footer for burned-in captions
LEAD, TAIL = 0.5, 0.6   # silence before / after each section's narration (s)


def font(size: int, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont:
    name = ("DejaVuSansMono" if mono else "DejaVuSans") + ("-Bold" if bold else "")
    return ImageFont.truetype(DEJAVU + name + ".ttf", size)


# Captions are what the viewer reads; "say" is what the TTS voice is given.
def say(text: str) -> str:
    for a, b in [("QNX", "Q N X"), ("tracelogger", "trace logger"), (".kev", " dot K E V"), ("µs", " microseconds"),
                 ("MsgSend", "message send"), ("MsgReceive", "message receive"), ("SDP", "S D P"),
                 ("traceprinter", "trace printer"), ("10→50", "ten to fifty"), ("HTML", "H T M L"),
                 ("_NTO_CHF_FIXED_PRIORITY", "fixed priority"), ("PTHREAD_PRIO_INHERIT", "priority inherit"),
                 ("1,185", "eleven eighty-five"), ("1 kHz", "one kilohertz"), ("CPU", "C P U"), ("VM", "V M"),
                 ("jsc-demo", "J S C demo")]:
        text = text.replace(a, b)
    return text


SECTIONS = [
    dict(id="title", visual=[("card", "title", 3.0)], text=""),
    dict(id="record", visual=[("cast", "qnx_inversion", "QNX 8.0 GUEST · LIVE", "jsc-demo + tracelogger")],
         text="This is QNX 8.0. A 1 kHz control task at priority fifty, a priority-ten logger that shares its mutex, "
              "and a priority-thirty hog. tracelogger records a kernel trace while it runs. Sixty-three cycles missed "
              "the five-hundred microsecond deadline, some by six milliseconds. But why?"),
    dict(id="problem", visual=[("card", "problem", 0)],
         text="The answer is in the trace, somewhere among seventy-seven thousand events from four seconds. "
              "Finding it by hand means scrolling a timeline and keeping the chain of causes in your head. "
              "Jitterscope does that reasoning for you."),
    dict(id="analyze", visual=[("cast", "host_analyze", "HOST · JITTERSCOPE", "the trace just recorded on QNX")],
         text="It reads the .kev file directly on the host and explains each miss. The control task was blocked "
              "on a mutex for six milliseconds. The owner, the logger, stayed at priority ten, never boosted, and sat "
              "ready while the hog ran. That is unbounded priority inversion, and Jitterscope names the culprit and "
              "the fix."),
    dict(id="html", visual=[("webm", "inv", 1.2)],
         text="The HTML report puts every CPU and every thread in the chain on one zoomable timeline. Pink: the "
              "control task waiting on the mutex. Yellow: the logger, stuck ready. Red: the hog. Every miss is one "
              "click away, with its blame chain."),
    dict(id="fix", visual=[("cast", "qnx_fix", "QNX 8.0 GUEST · LIVE", "the fix, and a second bug")],
         text="Back on QNX, the fix: the same threads, with the mutex created with PTHREAD_PRIO_INHERIT. Zero misses. "
              "Then a second bug: the task calls a server with MsgSend, but the server's channel was created with "
              "_NTO_CHF_FIXED_PRIORITY."),
    dict(id="compare", visual=[("cast", "host_compare", "HOST · JITTERSCOPE", "before / after"), ("webm", "mfx", 1.2)],
         text="Jitterscope compares the runs, and shows why the fix works: the lock owner was boosted 10→50 in all "
              "1,185 waits, and no wait was longer than two hundred microseconds. For the server it finds the missing "
              "inheritance: it handled the message at priority ten while the hog ran."),
    dict(id="how", visual=[("card", "how", 0)],
         text="Under the hood: a from-scratch reader for the QNX trace format, checked event for event against the "
              "SDP's traceprinter. A model of every thread's state and priority on every CPU. And rules that know QNX: "
              "mutex protocols, priority inheritance through message passing, and interrupt threads."),
    dict(id="results", visual=[("card", "chart", 0)],
         text="Six scenarios recorded on QNX 8.0. Every miss the application caused was blamed on the right thread, "
              "and the trace's miss count matched the program's own count every time. The few misses left in the "
              "fixed runs it traces to late clock interrupts from the host VM, not to the code."),
    dict(id="close", visual=[("card", "close", 0)],
         text="It needs nothing but Python, ships with real QNX traces, and even works on binaries with no markers. "
              "Jitterscope. Built for the QNX Global Hackathon. Thanks for watching."),
]


# ---------- cards ----------------------------------------------------------

def canvas(title: str | None = None) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    if title:
        d.text((96, 80), title, font=font(54, True), fill=FG)
        d.line([(96, 158), (W - 96, 158)], fill=(48, 54, 61), width=2)
    return img, d


def wrap(text: str, f: ImageFont.FreeTypeFont, width: int) -> list[str]:
    out, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if f.getlength(t) <= width:
            cur = t
        else:
            out.append(cur)
            cur = w
    return out + ([cur] if cur else [])


def card_title() -> Image.Image:
    img, d = canvas()
    f = font(150, True)
    w1 = f.getlength("JITTER")
    x0 = (W - f.getlength("JITTERSCOPE")) // 2
    d.text((x0, 330), "JITTER", font=f, fill=FG)
    d.text((x0 + w1, 330), "SCOPE", font=f, fill=GREEN)
    d.text((W // 2, 590), "why did my QNX real-time task miss its deadline?", font=font(54), fill=FG, anchor="mm")
    d.text((W // 2, 690), "a host tool that reads QNX 8.0 kernel event traces and explains every miss",
           font=font(32), fill=DIM, anchor="mm")
    d.text((W // 2, 950), "QNX Global Hackathon 2026 · Developer Tooling & Host Tools", font=font(28), fill=DIM, anchor="mm")
    return img


def card_problem() -> Image.Image:
    img, d = canvas("4 seconds of trace: 77,624 events")
    fm = font(27, mono=True)
    lines = [  # verbatim from traceprinter on the trace recorded in this video (video/work/take/inv.kev)
        ("t:0x2dcc84c5b6 CPU:00 KER_CALL :SYNC_MUTEX_LOCK/80  sync_p:0x0000005aa4de7280", FG),
        ("t:0x2dcc84d5be CPU:00 THREAD   :THMUTEX    pid:831511 tid:1 priority:50", MAG),
        ("t:0x2dcc84d714 CPU:00 THREAD   :THRUNNING  pid:831511 tid:3 priority:30", FG),
        ("t:0x2dccbb2d28 CPU:00 INTERRUPT:INT_DELIVER intr_id:0x80010000", DIM),
        ("t:0x2dccbb2e0c CPU:00 THREAD   :THREADY    pid:1 tid:5 priority:254", DIM),
        ("t:0x2dccbb3020 CPU:00 THREAD   :THREADY    pid:831511 tid:3 priority:30", FG),
        ("      … 77,618 more … (traceprinter output, columns trimmed)", DIM),
    ]
    y = 220
    for t, c in lines:
        d.text((110, y), t, font=fm, fill=c)
        y += 46
    d.rounded_rectangle([96, 600, W - 96, 860], radius=16, outline=GREEN, width=4)
    q = font(44, True)
    d.text((140, 640), "Which of these made a cycle late by 5.96 ms?", font=q, fill=FG)
    d.text((140, 720), "Blocked on what? Owned by whom? Why didn't the owner run? What is the fix?",
           font=font(34), fill=DIM)
    d.text((140, 785), "Jitterscope answers that, for every miss.", font=font(34, True), fill=GREEN)
    return img


def card_how() -> Image.Image:
    img, d = canvas("How it works")
    fb, f, fm = font(38, True), font(30), font(26, mono=True)
    cols = [
        (BLUE, "1  Read the .kev", ["header, syspage, 16-byte events", "combined events, per-CPU clock",
                                    "matches SDP traceprinter on", "all 41,053 thread/user events"]),
        (ORANGE, "2  Model the scheduler", ["who ran on each CPU", "every thread's state + priority",
                                           "SyncMutexLock owner word", "MsgSend → receive → reply"]),
        (RED, "3  Blame each miss", ["READY: who preempted it", "MUTEX: owner boosted or not?",
                                     "REPLY: server at client prio?", "late clock interrupt / VM"]),
    ]
    x = 96
    cw = (W - 2 * 96 - 2 * 40) // 3
    for col, head, items in cols:
        d.rounded_rectangle([x, 210, x + cw, 640], radius=18, outline=col, width=5)
        d.text((x + 30, 240), head, font=fb, fill=col)
        for k, it in enumerate(items):
            d.text((x + 30, 320 + k * 70), it, font=f, fill=FG)
        x += cw + 40
    d.text((96, 690), "QNX on the target (target/jsc-demo.c, built with qcc from SDP 8.0):", font=font(30, True), fill=FG)
    for k, ln in enumerate(["TraceEvent(_NTO_TRACE_INSERTSUSEREVENT)   TimerCreate + SIGEV_PULSE + MsgReceivePulse",
                            "pthread_mutexattr_setprotocol   ChannelCreate(_NTO_CHF_FIXED_PRIORITY)   ThreadCtl runmask",
                            "tracelogger -w    mkqnximage image    QEMU/KVM"]):
        d.text((96, 745 + k * 46), ln, font=fm, fill=DIM)
    return img


def card_chart() -> Image.Image:
    img, d = canvas("results/run1: six scenarios on QNX 8.0, 3 s each at 1 kHz")
    ch = Image.open(ROOT / "docs/img/misses.png").convert("RGB")
    avail_h = H - 190 - SUB_BAND - 30
    s = min((W - 160) / ch.width, avail_h / ch.height)
    ch = ch.resize((int(ch.width * s), int(ch.height * s)), Image.LANCZOS)
    img.paste(ch, ((W - ch.width) // 2, 180))
    return img


def card_close() -> Image.Image:
    img, d = canvas()
    lines = [("JITTERSCOPE", font(80, True), GREEN),
             ("python3 -m jitterscope trace.kev --html report.html", font(36, mono=True), FG),
             ("Standard-library Python on the host · real QNX 8.0 traces in samples/ · works on unmodified binaries",
              font(32), DIM),
             ("Recorded in a QNX 8.0 guest under QEMU/KVM on a shared Linux host, not bare metal.", font(30), DIM),
             ("Open source (MIT): code, image scripts, traces and reports. Link in the description.", font(30), DIM),
             ("Built for the QNX Global Hackathon 2026", font(32), FG)]
    y = 240
    for text, f, col in lines:
        for ln in wrap(text, f, W - 260):
            d.text((W // 2, y), ln, font=f, fill=col, anchor="mm")
            y += 66
        y += 30
    return img


CARDS = {"title": card_title, "problem": card_problem, "how": card_how, "chart": card_chart, "close": card_close}


# ---------- media helpers ---------------------------------------------------

def run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True)


def duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         check=True, capture_output=True, text=True).stdout
    return float(out.strip())


def tts(piper: str, voice: str, text: str, out: Path) -> float:
    if not out.exists():
        subprocess.run([piper, "-m", voice, "--length-scale", "0.9", "-f", str(out)], input=say(text), text=True, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return duration(out)


def still(png: Path, secs: float, out: Path) -> None:
    run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-framerate", str(FPS), "-i", str(png), "-t", f"{secs:.3f}",
         "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS), str(out)])


def fit(clip: Path, secs: float, out: Path) -> None:
    """Freeze the last frame so the clip lasts `secs`."""
    extra = max(0.0, secs - duration(clip))
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(clip), "-vf", f"tpad=stop_mode=clone:stop_duration={extra:.3f}",
         "-t", f"{secs:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
         "-r", str(FPS), str(out)])


def chunks(text: str) -> list[str]:
    """Caption chunks of at most ~2 lines."""
    out = []
    for sent in re.split(r"(?<=[.:;?!])\s+", text):
        while len(sent) > 110:
            cut = max(sent.rfind(", ", 0, 100), sent.rfind(" ", 0, 90))
            out.append(sent[:cut + 1].strip())
            sent = sent[cut + 1:].strip()
        if sent:
            out.append(sent)
    return out


def ts(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--piper", default="")
    ap.add_argument("--voice", default="")
    ap.add_argument("--out", default=str(ROOT / "video/out"))
    a = ap.parse_args()
    out = Path(a.out)
    b = out / "build"
    b.mkdir(parents=True, exist_ok=True)
    rate = 22050
    audio = bytearray()
    srt, n_sub, t = [], 0, 0.0
    parts: list[Path] = []
    for sec in SECTIONS:
        narr = 0.0
        wav = b / f"{sec['id']}.wav"
        if sec["text"] and a.piper:
            narr = tts(a.piper, a.voice, sec["text"], wav)
        elif sec["text"]:
            narr = len(sec["text"].split()) / 2.6   # ~156 words/min reading pace for captions
        # visuals: render casts first to learn their length
        vis = []
        for v in sec["visual"]:
            if v[0] == "cast":
                mp4 = b / f"{v[1]}.mp4"
                if not mp4.exists():
                    qnx = v[1].startswith("qnx_")
                    run(["uv", "run", str(ROOT / "video/tools/render_cast.py"), str(ROOT / f"video/footage/{v[1]}.cast"),
                         str(mp4), "--qnx" if qnx else "--host", "--banner", v[2], "--banner-sub", v[3],
                         "--subtitle-band", str(SUB_BAND), "--caption",
                         "Real output from the QNX 8.0 guest (QEMU/KVM, 2 vCPUs), recorded over ssh on Dec 13, 2026" if qnx
                         else "Jitterscope on the Linux host, analyzing the trace just recorded on QNX 8.0 (Dec 13, 2026)"])
                vis.append(("clip", mp4, duration(mp4)))
            elif v[0] == "webm":
                mp4 = b / f"{v[1]}.mp4"
                if not mp4.exists():
                    run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(v[2]), "-i", str(ROOT / f"video/footage/{v[1]}.webm"),
                         "-vf", f"scale={W}:{H},fps={FPS}", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
                         "-pix_fmt", "yuv420p", str(mp4)])
                vis.append(("clip", mp4, duration(mp4)))
            else:
                png = b / f"{v[1]}.png"
                CARDS[v[1]]().save(png)
                vis.append(("png", png, v[2]))
        fixed = sum(x[2] for x in vis if x[0] == "clip")
        total = max(LEAD + narr + TAIL, fixed + 1.5 * sum(1 for x in vis if x[0] == "png"),
                    max([x[2] for x in vis if x[0] == "png"] + [0]))
        free = total - fixed
        n_png = sum(1 for x in vis if x[0] == "png")
        for i, (kind, path, ln) in enumerate(vis):
            seg = b / f"{sec['id']}_{i}.mp4"
            if kind == "png":
                still(path, ln if ln and n_png == 1 and not sec["text"] else free / n_png, seg)
            else:
                last = i == len(vis) - 1
                fit(path, ln + (free if last and n_png == 0 else 0.0), seg)
            parts.append(seg)
        # narration audio, placed at t + LEAD
        start = int(round((t + LEAD) * rate)) * 2
        if a.piper and sec["text"]:
            with wave.open(str(wav)) as w:
                assert w.getframerate() == rate and w.getsampwidth() == 2 and w.getnchannels() == 1
                pcm = w.readframes(w.getnframes())
            end = start + len(pcm)
            if len(audio) < end:
                audio.extend(b"\0" * (end - len(audio)))
            audio[start:end] = pcm
        # captions spread over the narration by length
        if sec["text"]:
            cs = chunks(sec["text"])
            tot = sum(len(c) for c in cs)
            c0 = t + LEAD
            for c in cs:
                d = narr * len(c) / tot
                n_sub += 1
                srt.append(f"{n_sub}\n{ts(c0)} --> {ts(c0 + d - 0.05)}\n{c}\n")
                c0 += d
        t += total
    target = int(round(t * rate)) * 2
    audio.extend(b"\0" * max(0, target - len(audio)))
    with wave.open(str(b / "narration.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(bytes(audio[:target]))
    (b / "parts.txt").write_text("".join(f"file '{p.name}'\n" for p in parts))
    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(b / "parts.txt"), "-c", "copy",
         str(b / "silent.mp4")])
    srt_path = out / "jitterscope-demo.srt"
    srt_path.write_text("\n".join(srt))
    style = ("FontName=DejaVu Sans,FontSize=13,PrimaryColour=&H00FFFFFF,OutlineColour=&H80000000,"
             "BackColour=&H99000000,BorderStyle=4,Outline=0,Shadow=0,MarginV=14,MarginL=60,MarginR=60")
    final = out / "jitterscope-demo.mp4"
    aud = ["-i", str(b / "narration.wav")] if a.piper else []
    acodec = ["-c:a", "aac", "-b:a", "160k", "-shortest"] if a.piper else ["-an"]
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(b / "silent.mp4"), *aud,
         "-vf", f"subtitles={srt_path}:force_style='{style}'", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
         "-pix_fmt", "yuv420p", *acodec, "-movflags", "+faststart", str(final)])
    print(f"{final}: {duration(final):.1f} s, {n_sub} captions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
