#!/usr/bin/env python
"""Record a short clip from every input device and report the signal level.

Talk continuously while this runs. Devices showing a level near zero are not
carrying your voice; the winner is the one to put in config.json.
"""
import sys

import vfcore
import numpy as np
import sounddevice as sd

SR = vfcore.SAMPLE_RATE
SECONDS = 2.2


def main():
    devices = sd.query_devices()
    inputs = [(i, d) for i, d in enumerate(devices) if d["max_input_channels"] > 0]
    try:
        default_idx = sd.default.device[0]
    except Exception:
        default_idx = None

    print("\n" + "=" * 68)
    print("   Microphone test")
    print("=" * 68)
    print(f"\n   Testing {len(inputs)} input devices, {SECONDS} seconds each.")
    print("   KEEP TALKING the whole time - count out loud, say anything.\n")
    input("   Press Enter to begin, then start talking... ")
    print()

    results = []
    for idx, dev in inputs:
        name = dev["name"].strip()[:44]
        print(f"   [{idx:>2}] {name:<46}", end="", flush=True)
        try:
            audio = sd.rec(int(SECONDS * SR), samplerate=SR, channels=1,
                           dtype="float32", device=idx)
            sd.wait()
            audio = audio.flatten()
            level = vfcore.rms(audio)
            peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        except Exception as exc:
            print(f"  unavailable ({exc.__class__.__name__})")
            continue

        if level < 0.0005:
            verdict = "silent"
        elif level < 0.005:
            verdict = "very quiet"
        elif level < 0.02:
            verdict = "quiet but usable"
        else:
            verdict = "GOOD"
        bar = "#" * min(24, int(level * 400))
        print(f"  {level:.5f} peak {peak:.3f}  {bar:<24} {verdict}")
        results.append((level, idx, name))

    if not results:
        print("\n   No device produced any audio at all.\n")
        return

    results.sort(reverse=True)
    best_level, best_idx, best_name = results[0]
    print("\n" + "-" * 68)
    if best_level < 0.0005:
        print("\n   Every device was silent. The microphone is muted, unplugged, or")
        print("   Windows is denying microphone access to Python.")
        print("   Check: Settings > Privacy & security > Microphone.\n")
        return

    print(f"\n   Best device: [{best_idx}]  {best_name}")
    print(f"   Level {best_level:.5f}" +
          ("  (quiet - calibration will boost this)" if best_level < 0.02 else ""))

    if default_idx is not None and best_idx != default_idx:
        cur = devices[default_idx]["name"].strip()
        print(f"\n   Your current default is [{default_idx}] {cur}, which is NOT the best.")

    ans = input(f"\n   Save device {best_idx} as the Puck microphone? [Y/n] ").strip().lower()
    if ans in ("", "y", "yes"):
        cfg = vfcore.load_config()
        cfg["mic"] = best_idx
        cfg["mic_name"] = best_name
        if best_level > 0:
            cfg["gain"] = round(max(1.0, min(12.0, 0.075 / best_level)), 2)
        cfg["vad_threshold"] = 0.3 if best_level < 0.02 else cfg["vad_threshold"]
        vfcore.save_config(cfg)
        print(f"\n   Saved. mic={best_idx}  gain={cfg['gain']}x  vad={cfg['vad_threshold']}")
        print("   Now run:  puck-restart\n")
    else:
        print("\n   Nothing saved.\n")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n   Cancelled.\n")
