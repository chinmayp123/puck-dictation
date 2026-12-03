#!/usr/bin/env python
"""End-to-end self-test for Puck.

Checks the config, opens the configured microphone, and runs synthesized speech
through the real transcription pipeline. Needs no user input - useful for
answering "is it broken, or is it just my mic?"
"""
import subprocess
import sys
import tempfile
from pathlib import Path

import vfcore

vfcore.register_cuda_dlls()

import numpy as np
import sounddevice as sd

REF = "Can you check the git status and commit these changes to the main branch?"

TTS = """
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SetOutputToWaveFile('{path}')
$s.Speak('{text}')
$s.Dispose()
"""


def ok(msg):
    print(f"   [ok]    {msg}")


def bad(msg):
    print(f"   [FAIL]  {msg}")


def warn(msg):
    print(f"   [warn]  {msg}")


def main():
    print("\n" + "=" * 66)
    print("   Puck self-test")
    print("=" * 66 + "\n")
    cfg = vfcore.load_config()
    failures = 0

    # 1. config
    if vfcore.CONFIG_PATH.exists():
        ok(f"config found - hotkey {cfg['hotkey']}, model {cfg['model']}, "
           f"gain {cfg['gain']}x, vad {cfg['vad_threshold']}")
    else:
        warn("no config.json yet, using defaults (run calibrate)")

    # 2. microphone opens and produces samples
    mic = cfg["mic"]
    try:
        kwargs = dict(samplerate=vfcore.SAMPLE_RATE, channels=1, dtype="float32")
        if mic is not None:
            kwargs["device"] = int(mic)
        name = sd.query_devices(mic if mic is not None else sd.default.device[0])["name"]
        audio = sd.rec(int(1.5 * vfcore.SAMPLE_RATE), **kwargs)
        sd.wait()
        level = vfcore.rms(audio.flatten())
        ok(f"microphone opens - {name.strip()}")
        if level < 0.0002:
            warn(f"ambient level {level:.6f} - dead silent. If you were speaking "
                 f"just now, this device is not carrying audio (run mictest).")
        else:
            ok(f"ambient level {level:.5f} - device is producing samples")
    except Exception as exc:
        bad(f"microphone failed to open: {exc}")
        failures += 1

    # 3. GPU + model + full transcription path
    tmp = Path(tempfile.gettempdir()) / "puck_selftest.wav"
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        TTS.format(path=str(tmp).replace("\\", "\\\\"), text=REF)],
                       check=True, capture_output=True, timeout=60)
        ok("synthesized a test sentence")
    except Exception as exc:
        bad(f"could not synthesize test audio: {exc}")
        return 1

    try:
        from faster_whisper import WhisperModel
        print("           loading model...")
        model = WhisperModel(cfg["model"], device=cfg["device"], compute_type="float16")
        ok(f"model loaded on {cfg['device']}")
    except Exception as exc:
        bad(f"model failed to load: {exc}")
        return 1

    try:
        segs, _ = model.transcribe(
            str(tmp), language="en", beam_size=cfg["beam_size"], vad_filter=True,
            vad_parameters=dict(threshold=cfg["vad_threshold"],
                                min_silence_duration_ms=500),
            initial_prompt=cfg["initial_prompt"] or None,
            condition_on_previous_text=False)
        heard = vfcore.clean(" ".join(s.text.strip() for s in segs).strip(), cfg["cleanup"])
        wer = vfcore.word_error_rate(REF, heard)
        print()
        print(f"           said:  {REF}")
        print(f"           heard: {heard or '(nothing)'}")
        print()
        if wer < 0.15:
            ok(f"transcription pipeline healthy - {(1 - wer) * 100:.0f}% accurate")
        else:
            bad(f"transcription is poor - {(1 - wer) * 100:.0f}% accurate")
            failures += 1
    except Exception as exc:
        bad(f"transcription failed: {exc}")
        failures += 1
    finally:
        tmp.unlink(missing_ok=True)

    print("\n" + "-" * 66)
    if failures:
        print(f"\n   {failures} check(s) failed.\n")
    else:
        print("\n   Everything downstream of the microphone works.")
        print("   If dictation still produces nothing, the mic is the problem:")
        print("   run  mictest  and talk while it measures each device.\n")
    return failures


if __name__ == "__main__":
    sys.exit(main())
