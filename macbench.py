#!/usr/bin/env python3
"""Step 0 of the macOS port: is CPU transcription fast enough to bother?

See PORTING-MACOS.md section 4. ctranslate2 has no Metal backend, so on Apple
Silicon the model runs on the CPU via the cpu/int8 fallback that puck.py
already ladders down to. This measures whether that is quick enough to be worth
porting the other 39 call sites.

It also records from the default microphone first, which incidentally proves
the sounddevice capture path works on macOS - the other thing that can fail
silently before any dictation is possible.

Standalone on purpose: imports nothing from Puck, so it runs on a bare Mac
with only faster-whisper and sounddevice installed.

    python macbench.py              record 5s from the default mic, then time it
    python macbench.py clip.wav     time an existing clip instead
    python macbench.py --seconds 8  record for longer

The gate: under ~1.5s of wait per 30s window and the port is worth doing as
specified. Above it, plan on swapping the backend to mlx-whisper as a second
workstream.
"""
import argparse
import math
import os
import platform
import statistics
import sys
import threading
import time

SAMPLE_RATE = 16000
RUNS = 3
# What a user feels is the wait after they let go of the hotkey, and Whisper
# pads every clip to a fixed 30s window - so that wait barely tracks how long
# they spoke. Measured on an M1: mlx-whisper took 1.38s for 4.3s of audio and
# 1.69s for 12.3s, three times the speech for 23% more wait. Gating on
# transcribe/duration therefore scores one backend differently depending only
# on clip length (that same run reads 0.32x then 0.14x - MARGINAL then PASS).
# So gate on the wait. Ratio stays on screen, as information, not a verdict.
GATE_SECONDS = 1.5       # per window, matching PORTING-MACOS.md section 4
WINDOW_SECONDS = 30.0    # Whisper's input window; past one, work really does scale
MIC_PROBE_SECONDS = 4.0
MODEL = "turbo"


def hr(title=""):
    print("\n" + (f"-- {title} " + "-" * (58 - len(title)) if title else "-" * 60))


def describe_machine():
    hr("machine")
    print(f"  {platform.platform()}")
    print(f"  {platform.machine()}  |  Python {platform.python_version()}")
    if platform.system() == "Darwin":
        try:
            import subprocess
            chip = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                                  capture_output=True, text=True, timeout=5)
            if chip.returncode == 0:
                print(f"  {chip.stdout.strip()}")
        except Exception:
            pass


DENIED = """
  The microphone did not open within {probe:.0f}s.

  On macOS this is how a denied microphone looks: access is granted per
  process, and a process without it blocks inside CoreAudio instead of
  raising - so there is no error to catch, only a hang.

  Grant it under System Settings > Privacy & Security > Microphone, to
  whichever program is running this (Terminal, iTerm, your editor). A
  program launched before you granted it must be restarted to pick it up.
  The prompt only ever appears for a foreground app, so this check cannot
  succeed over ssh or from a headless shell.

  To benchmark anyway, skip the recording and time a clip instead:

      say -o take.aiff "run npm install and start the dev server"
      afconvert -f WAVE -d LEI16@16000 -c 1 take.aiff take.wav
      python macbench.py take.wav
"""


def _mic_opens(sd, timeout):
    """True if an input stream opens within `timeout`, without hanging.

    Probes on a daemon thread: a stream blocked on the permission gate cannot
    be cancelled, so the only way not to hang is to stop waiting on it and
    leave it behind.
    """
    ok = []

    def probe():
        try:
            with sd.InputStream(samplerate=SAMPLE_RATE, channels=1,
                                dtype="float32", blocksize=1024):
                ok.append(True)
        except Exception:
            pass

    t = threading.Thread(target=probe, daemon=True)
    t.start()
    t.join(timeout)
    return bool(ok)


def record(seconds):
    """Capture from the default input device. Doubles as a mic-access check."""
    try:
        import sounddevice as sd
    except ImportError:
        sys.exit("sounddevice is not installed.  pip install sounddevice")

    import numpy as np

    hr("recording")
    try:
        dev = sd.query_devices(kind="input")
        print(f"  device: {dev['name']}")
    except Exception as exc:
        sys.exit(f"no input device available: {exc}\n"
                 "On macOS, grant the terminal microphone access under\n"
                 "System Settings > Privacy & Security > Microphone.")

    print("  checking microphone access...", end="", flush=True)
    if not _mic_opens(sd, MIC_PROBE_SECONDS):
        print(" BLOCKED")
        print(DENIED.format(probe=MIC_PROBE_SECONDS))
        # The probe thread is still parked inside CoreAudio and will never
        # return, so a clean interpreter shutdown would join it and hang on
        # the very thing this check exists to avoid.
        sys.stdout.flush()
        os._exit(2)
    print(" ok")

    print(f"  speak for {seconds}s - say a full sentence, normal pace")
    for n in (3, 2, 1):
        print(f"  {n}...", end="", flush=True)
        time.sleep(1)
    print("  GO")

    audio = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE,
                   channels=1, dtype="float32")
    sd.wait()
    audio = audio.flatten()

    peak = float(np.abs(audio).max()) if len(audio) else 0.0
    rms = float(np.sqrt(np.mean(np.square(audio, dtype="float64")))) if len(audio) else 0.0
    print(f"  captured {len(audio) / SAMPLE_RATE:.1f}s  peak {peak:.3f}  rms {rms:.4f}")

    if peak < 0.01:
        print("\n  WARNING: that is near silence. The mic is muted, the wrong")
        print("  device is selected, or macOS is blocking access. Transcription")
        print("  timings below will still be valid, but the text will not be.")
    return audio, seconds


def load_model():
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        sys.exit("faster-whisper is not installed.  pip install faster-whisper")

    hr("model")
    print(f"  loading {MODEL!r} on cpu/int8")
    print("  (first run downloads ~1.6GB from HuggingFace - this is not the timing)")
    t = time.time()
    model = WhisperModel(MODEL, device="cpu", compute_type="int8")
    load = time.time() - t
    print(f"  loaded in {load:.1f}s")
    return model


def benchmark(model, source, duration):
    hr("transcribing")
    times, text, info = [], "", None

    for i in range(1, RUNS + 1):
        t = time.time()
        segments, info = model.transcribe(source, language="en", beam_size=5)
        segments = list(segments)
        elapsed = time.time() - t
        times.append(elapsed)
        if i == 1:
            text = " ".join(s.text for s in segments).strip()
        label = "cold" if i == 1 else "warm"
        print(f"  run {i} ({label}): {elapsed:.2f}s")

    if duration is None and info is not None:
        duration = info.duration

    print(f"\n  transcript: {text!r}" if text else "\n  transcript: (empty)")
    return times, duration


def verdict(times, duration):
    warm = times[1:] or times
    best = min(warm)
    median = statistics.median(warm)
    rtf = median / duration if duration else float("nan")
    # One window is one encoder pass. Under 30s the wait is nearly fixed, so a
    # flat budget is the fair test; past 30s Whisper really does chunk and do
    # more work, and the budget has to grow with it or long clips always fail.
    windows = max(1, math.ceil(duration / WINDOW_SECONDS)) if duration else 1
    budget = GATE_SECONDS * windows

    hr("verdict")
    print(f"  audio duration   {duration:.1f}s  ({windows} x {WINDOW_SECONDS:.0f}s window)")
    print(f"  best (warm)      {best:.2f}s")
    print(f"  median (warm)    {median:.2f}s")
    print(f"  budget           {budget:.2f}s   <- the gate")
    print(f"  realtime factor  {rtf:.2f}x  (informational: falls as the clip")
    print( "                            lengthens, so it is not the gate)")
    print()

    # The README promises text "in about half a second" - a wait, not a ratio,
    # and the wait is what the gate has to be about.
    if median <= budget:
        print(f"  PASS - {median:.2f}s wait, inside the {budget:.2f}s budget.")
        print("  Port as specified in PORTING-MACOS.md. faster-whisper stays.")
    elif median <= budget * 2:
        print(f"  MARGINAL - {median:.2f}s wait against a {budget:.2f}s budget:")
        print("  usable, but noticeably slower than the Windows build. Port is")
        print("  still worth doing; budget for an mlx-whisper backend swap")
        print("  (PORTING-MACOS.md section 4) if it feels sluggish in use.")
    else:
        print(f"  FAIL - {median:.2f}s wait against a {budget:.2f}s budget.")
        print("  Do the mlx-whisper backend swap FIRST, before any of the")
        print("  platform work. Steps 1-2 in PORTING-MACOS.md are still safe")
        print("  refactors that improve the Windows build either way.")

    try:
        import mlx_whisper  # noqa: F401
        print("\n  (mlx-whisper is installed here - worth timing as a comparison)")
    except ImportError:
        if median > budget:
            print("\n  Next:  pip install mlx-whisper   and compare.")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clip", nargs="?", help="an existing audio file to time instead")
    ap.add_argument("--seconds", type=float, default=5.0,
                    help="how long to record (default 5)")
    args = ap.parse_args()

    describe_machine()

    if args.clip:
        source, duration = args.clip, None
        hr("clip")
        print(f"  {args.clip}")
    else:
        source, duration = record(args.seconds)

    model = load_model()
    times, duration = benchmark(model, source, duration)
    verdict(times, duration)
    print()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\ncancelled")
