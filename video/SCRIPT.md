# Jitterscope demo video: script and how it was made

Output: `video/out/jitterscope-demo.mp4` (1920x1080, H.264 + AAC, **2:51**). Captions are burned in, and the same text is in `video/out/jitterscope-demo.srt`, which can be uploaded to YouTube as a caption track.

Everything on screen is real: terminal output recorded in the QNX 8.0 guest over ssh, Jitterscope running on the Linux host against the traces recorded in those same takes, and the HTML report recorded in headless Chromium. The only generated frames are the title, problem, how-it-works, results-chart and closing cards. The trace lines on the problem card are verbatim `traceprinter` output from the take trace.

There is no music. The narration is synthetic (piper TTS, voice `en_US-joe-medium`, released CC0). The video contains no third-party logos or trademarks beyond naming QNX.

## Shot list and narration

### title

*Visual:* card `title`

> (no narration)

### record

*Visual:* cast `qnx_inversion`

> This is QNX 8.0. A 1 kHz control task at priority fifty, a priority-ten logger that shares its mutex, and a priority-thirty hog. tracelogger records a kernel trace while it runs. Sixty-three cycles missed the five-hundred microsecond deadline, some by six milliseconds. But why?

### problem

*Visual:* card `problem`

> The answer is in the trace, somewhere among seventy-seven thousand events from four seconds. Finding it by hand means scrolling a timeline and keeping the chain of causes in your head. Jitterscope does that reasoning for you.

### analyze

*Visual:* cast `host_analyze`

> It reads the .kev file directly on the host and explains each miss. The control task was blocked on a mutex for six milliseconds. The owner, the logger, stayed at priority ten, never boosted, and sat ready while the hog ran. That is unbounded priority inversion, and Jitterscope names the culprit and the fix.

### html

*Visual:* webm `inv`

> The HTML report puts every CPU and every thread in the chain on one zoomable timeline. Pink: the control task waiting on the mutex. Yellow: the logger, stuck ready. Red: the hog. Every miss is one click away, with its blame chain.

### fix

*Visual:* cast `qnx_fix`

> Back on QNX, the fix: the same threads, with the mutex created with PTHREAD_PRIO_INHERIT. Zero misses. Then a second bug: the task calls a server with MsgSend, but the server's channel was created with _NTO_CHF_FIXED_PRIORITY.

### compare

*Visual:* cast `host_compare`; webm `mfx`

> Jitterscope compares the runs, and shows why the fix works: the lock owner was boosted 10→50 in all 1,185 waits, and no wait was longer than two hundred microseconds. For the server it finds the missing inheritance: it handled the message at priority ten while the hog ran.

### how

*Visual:* card `how`

> Under the hood: a from-scratch reader for the QNX trace format, checked event for event against the SDP's traceprinter. A model of every thread's state and priority on every CPU. And rules that know QNX: mutex protocols, priority inheritance through message passing, and interrupt threads.

### results

*Visual:* card `chart`

> Six scenarios recorded on QNX 8.0. Every miss the application caused was blamed on the right thread, and the trace's miss count matched the program's own count every time. The few misses left in the fixed runs it traces to late clock interrupts from the host VM, not to the code.

### close

*Visual:* card `close`

> It needs nothing but Python, ships with real QNX traces, and even works on binaries with no markers. Jitterscope. Built for the QNX Global Hackathon. Thanks for watching.

## Producing the cut

The QNX VM is this repo's own container: `docker/run-qemu.sh` starts `jsc-qemu` with ssh on port 2223, using the image from `image-cfg/make-image.sh`. Run `docker rm -f jsc-qemu` afterwards.

```sh
# 1. QNX takes, recorded over ssh. Each scene produces /data/{inv,inh,mfx}.kev in the guest.
P='ssh -tt -q -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -p 2223 root@127.0.0.1'
uv run video/tools/termcast.py video/tools/scene_qnx_inversion.json video/footage/qnx_inversion.cast --prompt 'qnx# ' --exec-prefix "$P"
uv run video/tools/termcast.py video/tools/scene_qnx_fix.json       video/footage/qnx_fix.cast       --prompt 'qnx# ' --exec-prefix "$P"

# 2. Host takes. The scenes fetch the .kev files from the guest themselves, using `qssh`, then run `jitterscope`.
mkdir -p video/work/take video/work/bin
printf '#!/bin/sh\nexec %s/jsc "$@"\n' "$PWD" > video/work/bin/jitterscope
printf '#!/bin/sh\nexec %s/scripts/qssh "$@"\n' "$PWD" > video/work/bin/qssh
chmod +x video/work/bin/*; export PATH="$PWD/video/work/bin:$PATH"
uv run video/tools/termcast.py video/tools/scene_host_analyze.json video/footage/host_analyze.cast --prompt 'host$ ' --cwd video/work/take
uv run video/tools/termcast.py video/tools/scene_host_compare.json video/footage/host_compare.cast --prompt 'host$ ' --cwd video/work/take

# 3. HTML report recordings (Playwright, 1920x1080)
./jsc video/work/take/inv.kev --html video/work/take/inv.html
./jsc video/work/take/mfx.kev --html video/work/take/mfx.html
uv run video/tools/record_html.py video/work/take/inv.html video/footage inv
uv run video/tools/record_html.py video/work/take/mfx.html video/footage mfx

# 4. Cut: cards + casts rendered via pyte + webm clips + piper narration + captions
uv run video/tools/make_video.py --piper /path/to/piper --voice /path/to/en_US-joe-medium.onnx --out video/out
```

The voice model is at https://huggingface.co/rhasspy/piper-voices, under `en/en_US/joe/medium`; its MODEL_CARD gives the licence as CC0. Without `--piper`, the build produces a silent cut with captions only.
