#!/usr/bin/env python
"""
Puck setup wizard.

Measures your microphone and speaking level, then finds the settings that
actually transcribe your voice most accurately by scoring candidate configs
against sentences you read aloud. Also captures your preferred hotkey.

Run:  calibrate.cmd
"""
import sys
import threading
import time

import vfcore

vfcore.register_cuda_dlls()

import numpy as np
import sounddevice as sd
from pynput import keyboard
from faster_whisper import WhisperModel

SR = vfcore.SAMPLE_RATE
TARGET_RMS = 0.075          # a comfortable level for Whisper
SENTENCES = [
    "Can you check the git status and commit these changes to the main branch?",
    "Refactor the authentication middleware and add unit tests for the login flow.",
    "The build is failing with a TypeScript error in the components directory.",
    "Run npm install and then start the development server on port three thousand.",
]


def hr(title=""):
    print("\n" + "-" * 66)
    if title:
        print(f"  {title}")
        print("-" * 66)


def pick_mic():
    hr("STEP 1 of 5   Microphone")
    devices = sd.query_devices()
    try:
        default_idx = sd.default.device[0]
    except Exception:
        default_idx = None

    inputs = [(i, d) for i, d in enumerate(devices) if d["max_input_channels"] > 0]
    print()
    for i, d in inputs:
        mark = "  <- current default" if i == default_idx else ""
        print(f"   [{i:>2}]  {d['name'].strip()}{mark}")
    print()
    raw = input("   Enter a number, or press Enter to keep the default: ").strip()
    if not raw:
        return None
    try:
        idx = int(raw)
        if any(i == idx for i, _ in inputs):
            return idx
    except ValueError:
        pass
    print("   Not a valid input device, keeping the default.")
    return None


def record_seconds(seconds, mic):
    kwargs = dict(samplerate=SR, channels=1, dtype="float32")
    if mic is not None:
        kwargs["device"] = int(mic)
    audio = sd.rec(int(seconds * SR), **kwargs)
    sd.wait()
    return audio.flatten()


def record_until_enter(mic):
    chunks = []

    def cb(indata, frames, t, status):
        chunks.append(indata.copy())

    kwargs = dict(samplerate=SR, channels=1, dtype="float32", callback=cb, blocksize=1024)
    if mic is not None:
        kwargs["device"] = int(mic)
    with sd.InputStream(**kwargs):
        input()
    if not chunks:
        return np.zeros(1, dtype=np.float32)
    return np.concatenate(chunks, axis=0).flatten()


def measure_noise(mic):
    hr("STEP 2 of 5   Background noise")
    print("\n   Stay quiet for 3 seconds so I can measure your room.")
    input("   Press Enter when ready, then don't speak... ")
    print("   measuring...", end="", flush=True)
    audio = record_seconds(3.0, mic)
    floor = vfcore.rms(audio)
    print(f" done.  noise floor = {floor:.5f}")
    if floor > 0.02:
        print("   That is a noisy room - expect a few more errors.")
    return floor


def read_sentences(mic):
    hr("STEP 3 of 5   Read four sentences")
    print("\n   Speak normally - at the volume you would actually use.")
    print("   Do NOT project or over-enunciate, or the calibration will be wrong.\n")
    samples = []
    for n, sentence in enumerate(SENTENCES, 1):
        print(f"   [{n}/{len(SENTENCES)}]  \"{sentence}\"")
        input("        Press Enter, read it aloud, then press Enter again... ")
        audio = record_until_enter(mic)
        level = vfcore.rms(audio)
        dur = len(audio) / SR
        print(f"        captured {dur:.1f}s at level {level:.5f}\n")
        samples.append((sentence, audio, level))
    return samples


def grid_search(samples, noise_floor):
    hr("STEP 4 of 5   Finding your best settings")
    speech = float(np.median([lv for _, _, lv in samples]))
    print(f"\n   Your speaking level: {speech:.5f}")
    if speech <= 0.0005:
        print("\n   Almost no audio was captured. The microphone is probably wrong or muted.")
        print("   Re-run the wizard and pick a different device.")
        sys.exit(1)

    base_gain = max(1.0, min(12.0, TARGET_RMS / speech))
    snr = speech / noise_floor if noise_floor > 0 else 999
    print(f"   Signal-to-noise ratio: {snr:.1f}x")
    if base_gain > 1.5:
        print(f"   You speak quietly - boosting input by {base_gain:.1f}x")

    print("\n   Loading whisper...", flush=True)
    model = WhisperModel("turbo", device="cuda", compute_type="float16")
    cfg = vfcore.DEFAULTS

    gains = sorted({1.0, round(base_gain * 0.7, 2), round(base_gain, 2),
                    round(base_gain * 1.4, 2)})
    gains = [g for g in gains if 1.0 <= g <= 14.0]
    vads = [0.15, 0.3, 0.5]

    print(f"   Scoring {len(gains) * len(vads)} configurations against your recordings.\n")
    results = []
    for gain in gains:
        for vad in vads:
            errs = []
            for sentence, audio, _ in samples:
                boosted = vfcore.apply_gain(audio, gain)
                try:
                    segs, _ = model.transcribe(
                        boosted, language="en", beam_size=5, vad_filter=True,
                        vad_parameters=dict(threshold=vad, min_silence_duration_ms=500),
                        initial_prompt=cfg["initial_prompt"],
                        condition_on_previous_text=False,
                    )
                    hyp = " ".join(s.text.strip() for s in segs)
                except Exception:
                    hyp = ""
                errs.append(vfcore.word_error_rate(sentence, hyp))
            mean = float(np.mean(errs))
            results.append((mean, gain, vad))
            acc = (1 - mean) * 100
            print(f"     gain {gain:>5.2f}   vad {vad:<4}   accuracy {acc:5.1f}%")

    results.sort(key=lambda r: (r[0], r[1]))
    best_wer, best_gain, best_vad = results[0]
    print(f"\n   Best: gain {best_gain:.2f}, vad {best_vad} "
          f"-> {(1 - best_wer) * 100:.1f}% word accuracy")
    if best_wer > 0.25:
        print("   That is still shaky. Consider a closer or better microphone.")

    # Show what it actually heard at the winning settings, so the result is legible.
    print("\n   At those settings it heard:\n")
    for sentence, audio, _ in samples:
        boosted = vfcore.apply_gain(audio, best_gain)
        segs, _ = model.transcribe(
            boosted, language="en", beam_size=5, vad_filter=True,
            vad_parameters=dict(threshold=best_vad, min_silence_duration_ms=500),
            initial_prompt=cfg["initial_prompt"], condition_on_previous_text=False,
        )
        hyp = " ".join(s.text.strip() for s in segs).strip()
        print(f"     said:  {sentence}")
        print(f"     heard: {hyp or '(nothing)'}\n")

    return dict(gain=best_gain, vad_threshold=best_vad, noise_floor=noise_floor,
                speech_level=speech)


OEM_VK = {
    192: "`", 189: "-", 187: "=", 219: "[", 221: "]", 220: "\\",
    186: ";", 222: "'", 188: ",", 190: ".", 191: "/",
}

MOD_NAMES = {
    keyboard.Key.ctrl: "<ctrl>", keyboard.Key.ctrl_l: "<ctrl>", keyboard.Key.ctrl_r: "<ctrl>",
    keyboard.Key.alt: "<alt>", keyboard.Key.alt_l: "<alt>", keyboard.Key.alt_r: "<alt>",
    keyboard.Key.alt_gr: "<alt>",
    keyboard.Key.shift: "<shift>", keyboard.Key.shift_l: "<shift>",
    keyboard.Key.shift_r: "<shift>",
    keyboard.Key.cmd: "<cmd>", keyboard.Key.cmd_l: "<cmd>", keyboard.Key.cmd_r: "<cmd>",
}


def capture_hotkey(current):
    hr("STEP 5 of 5   Hotkey")
    print(f"\n   Current: {current}")
    print("   Press the key combination you want, or press Enter to keep it.")
    print("   Tip: a single unused key like F13 or Scroll Lock is the least likely")
    print("   to collide with anything. Combos like Ctrl+Alt+D work too.\n")

    result = {"combo": None}
    held = []

    def on_press(key):
        name = MOD_NAMES.get(key)
        if name:
            if name not in held:
                held.append(name)
            return
        if key == keyboard.Key.enter and not held:
            return False
        if isinstance(key, keyboard.KeyCode) and key.char and key.char.isprintable():
            token = key.char.lower()
        elif isinstance(key, keyboard.KeyCode) and key.vk in OEM_VK:
            # Punctuation reports char=None while a modifier is held.
            token = OEM_VK[key.vk]
        elif isinstance(key, keyboard.Key):
            token = f"<{key.name}>"
        else:
            return
        result["combo"] = "+".join(held + [token])
        return False

    def on_release(key):
        name = MOD_NAMES.get(key)
        if name and name in held:
            held.remove(name)

    with keyboard.Listener(on_press=on_press, on_release=on_release) as lis:
        lis.join()

    combo = result["combo"]
    if not combo:
        print(f"   Keeping {current}")
        return current

    # Validate that pynput can actually parse it back.
    try:
        keyboard.HotKey.parse(combo)
    except Exception:
        print(f"   {combo} is not a usable hotkey, keeping {current}")
        return current
    print(f"   Hotkey set to {combo}")
    return combo


def main():
    print("\n" + "=" * 66)
    print("   Puck calibration")
    print("=" * 66)
    print("\n   Five quick steps. Takes about two minutes.")

    cfg = vfcore.load_config()
    mic = pick_mic()
    cfg["mic"] = mic
    noise = measure_noise(mic)
    samples = read_sentences(mic)
    tuned = grid_search(samples, noise)
    cfg.update(tuned)
    cfg["hotkey"] = capture_hotkey(cfg["hotkey"])

    vfcore.save_config(cfg)
    hr("Saved")
    print(f"\n   Written to {vfcore.CONFIG_PATH}\n")
    print(f"     microphone   {mic if mic is not None else 'system default'}")
    print(f"     hotkey       {cfg['hotkey']}")
    print(f"     input gain   {cfg['gain']:.2f}x")
    print(f"     vad          {cfg['vad_threshold']}")
    print("\n   Restart Puck for these to take effect:  puck-restart\n")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n   Cancelled - nothing saved.\n")
