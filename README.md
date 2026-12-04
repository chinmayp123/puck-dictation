# Puck

Local, free dictation for Windows and macOS. Hold a hotkey, speak, let go — the
text is pasted into the window you started in. Built for dictating prompts into
Claude Code, but it works anywhere.

Runs entirely offline: `faster-whisper` on the GPU on Windows
(`large-v3-turbo`, fp16), `mlx-whisper` on Metal on Apple Silicon. No API keys,
no per-minute cost, no audio leaves the machine.

A graphics card is optional. Without an NVIDIA card Puck runs the same model on
the CPU: a short dictation comes back in a few seconds instead of half a one,
and a long one takes about as long as you spoke. Setup picks the path and says
which; see the table below.

## Install

Python 3.10 or newer, either platform. Setup detects the machine and installs
what suits it.

**Get the code** first. Clone it, or press the green **Code** button above,
choose **Download ZIP**, and unzip it anywhere you like; Git is not required.

    git clone https://github.com/chinmayp123/puck-dictation.git
    cd puck-dictation

**Windows** — double-click `setup.cmd`, or run it from a terminal:

    setup.cmd

**macOS**:

    ./setup.sh

Either one creates the virtual environment, installs the dependency set that
matches your machine, registers the `puck-*` commands, and runs the regression
tests to prove the install is sound. Safe to re-run.

Then start it. On Windows, **search the Start Menu for Puck** — setup puts it
there, with the mark as its icon. Or from a **new** terminal (PATH changes never
reach terminals that are already open):

    puck-start

First launch downloads the model weights, then opens a three-step wizard: pick a
microphone, read four sentences, choose a hotkey.

After that you can forget it exists: **Settings → Start Puck at login** puts a
shortcut in your Startup folder, and Puck comes back on every login. It is the
same daemon either way — the Start Menu entry is for the first launch and for
the times you have stopped it by hand.

Both shortcuts run `pythonw.exe`, which gives the process no stdout or stderr at
all. `puck.py` opens its own before anything writes to one; without that the
daemon dies on `faulthandler.enable()` with nothing in the log, and a shortcut
cannot redirect the way `puckctl` does.

### What setup picks for you

Both platforms have a fast path and a slow one, and the slow one is never an
error — it just quietly costs you seconds per dictation. Setup chooses, and says
which it chose.

| Machine | Backend | A 4s dictation comes back in |
|---|---|---|
| NVIDIA GPU | `faster-whisper`, cuda/float16 | ~0.5s |
| Apple Silicon | `mlx-whisper`, Metal | ~1.4s |
| Anything else | `faster-whisper`, cpu/int8 | ~3.5s |

Neither extra is declared by `faster-whisper`, which is why each lives in its
own requirements file. A plain `pip install faster-whisper` gives you an install
that runs fine and lands on the slow path without ever saying why.

**Flags.** Windows: `-Cpu`, `-NoPath`, `-Force`. macOS: `--no-mlx`, `--no-link`,
`--force`.

### macOS permissions

Puck needs **Accessibility** and **Input Monitoring**, both granted to whichever
program runs it — Terminal, iTerm, your editor — not to Python. Setup checks
both and prints what to do if they are missing.

A running process never picks up a new grant, so quit and relaunch afterwards.
This is also why a denied microphone looks like a hang rather than an error:
CoreAudio blocks instead of raising.

## Everyday use

1. Click where you want the text.
2. Trigger the hotkey (default `` Ctrl+` ``) — either way works:
   - **Hold it** while you speak and let go. Recording stops on release.
   - **Tap it** to start, tap again to stop. Better for long dictation where
     holding a key would be tiring.
3. Text appears at your cursor in about half a second.

A small puck appears at the corner of whichever window you're focused on. Its
ring tracks your voice level, closing to amber if you're clipping, and it shows
what was pasted before fading out.

The moment you press, the puck opens into a card, and the transcript streams
into it, wrapped, from about a second and a half in. Words appear a beat
after you say them, because only what two passes agree on is shown, so the
text never rewrites itself under you. Read it back as you go; a dictation
that is being misheard is visible before you let go.

**Drag the puck away while talking** to throw the recording away — past a short
travel it turns amber and says *Release to discard*.

**Click the puck** while it is reporting a paste to undo that paste. The text
stays on the clipboard either way.

**Right-click → Paste recent** holds your last five dictations. They go into
whatever has focus now, which is why it says paste rather than restore. The
buffer is memory-only and never written to disk.

Two things it deliberately does **not** do: it never presses Enter, so you
always review before sending; and it pastes into the window that was focused
when you *started* talking, so clicking into another app mid-sentence doesn't
deliver your text there.

## Managing it

**Tray icon** (bottom-right of the taskbar) or **right-click the puck**:

- Settings — mic, hotkey, model, input boost, sensitivity, autostart
- Recalibrate voice / Microphone test
- Always show puck, Position (which corner), Reset position
- Restart, Quit

The tray glyph carries the state: grey idle, red recording, blue transcribing,
green when a paste lands.

**Commands** (any new terminal — the folder is on PATH):

| Command | Does |
|---|---|
| `puck-status` | Running? Current settings? |
| `puck-start` / `puck-stop` / `puck-restart` | Control the daemon |
| `puck-log` | Recent transcriptions with timing, the raw text when cleanup changed it, and the spoken text when a model pass changed it |
| `puck-test` | Self-test: mic, GPU, and the full pipeline. No input needed |
| `puck-check` | Regression tests for cleanup, hotkeys, geometry and tokens |
| `mictest` | Records from every input device so you can find the live one |
| `calibrate` | Reads four sentences, tunes gain + sensitivity to your voice |
| `puck` | Run in the foreground with a visible console (debugging) |

Nothing above is needed day to day. The Start Menu entry starts it, autostart
keeps it started, and the tray icon has the same menu as the puck.

First run shows a three-step setup — pick a microphone, read four sentences,
choose a hotkey — so none of the above is required to get started.

## Instruct mode (off by default)

Hold **Shift** with the hotkey, select some text first, and what you say is
treated as an instruction applied to that selection rather than dictated:

> *select a rambling paragraph* → Shift+hotkey → "make this a single terse
> sentence" → the selection is replaced.

This is the one feature that is **not local**. Rewriting needs a language model
and Puck ships none, so it shells out to the `claude` CLI — which sends the
selected text to Anthropic and uses your plan. That is why it is off unless you
turn it on in `config.json`:

    "instruct_mode": true

The backend sits behind one function in `vfinstruct.py`, so a local model can
replace it without touching the engine.

## Teach it your names

Whisper has never heard of your company, your cousins or the players you
talk about. A muffled "Kovalt" with nothing to go on comes out "Covault",
"Covolt" or "Cobalt", "Jahmyr" comes out "Jamir", and no amount of
enunciating fixes a word the model does not know exists. Three things do.

**A list of names.** Put them in `names.txt` next to `config.json`, one per
line, `#` for a comment, the ones that matter most first. Paste a column out
of a spreadsheet if that is where they live. The file is re-read when it
changes, so no restart. A few can also go in the config:

```json
"vocabulary": ["Kovalt", "Jahmyr", "Wavelane"]
```

Both lists do two jobs. Whisper is primed with the names on every clip over
1.5s, and a name it has been primed with usually comes out right - but its
prompt has room for about ten after the developer vocabulary, taken from
the top of the list, so put family and colleagues above the roster.
The start-up log says how many fit. The polish model (below) gets the whole
list, with leave to write a listed name where it hears one misheard: "Jamir
Gibbs" becomes "Jahmyr Gibbs", "does Gupta" becomes "Dasgupta", while a name
that is not on the list is still never invented, and a listed one is only
written where something that sounds like it was said. That one needs
`polish_always` on and Ollama answering; the fix arrives with the polish. The
pull is by sound, so if you know a Jamir as well as a Jahmyr, list both and
each stays itself. A long roster rides in the polish prompt on every
dictation: nothing to a cloud model, but a small local one at Ollama's
default 2048-token context will start forgetting the top of its instructions
somewhere past a few hundred names.

**Replacements** are for the mishearing that survives anyway, and for short
clips, which get no prompt and no polish:

```json
"replacements": {"Covault": "Kovalt", "Cobalt": "Kovalt"}
```

Each key is swapped for its value after transcription, whole words only. A
key with a capital letter matches case-sensitively, so `"Cobalt":
"Kovalt"` rewrites the name Whisper capitalised mid-sentence and leaves
"the cobalt list" alone; a lowercase key matches any case. Replacements
run before any model pass, so the polish sees the right names too.

## Cleanup with a model (off by default)

Say "use the red one, no wait, the blue one" and Puck pastes exactly that,
because the regex cleanup can delete filler but has no idea what *no wait*
cancels. Two opt-in tiers fix that. One of them runs per dictation, never
both, and neither touches a clip under 1.5s — on one word a model has nothing
to fix and room to invent.

### Every dictation, locally

    "polish_always": true

Every dictation goes through a small language model running on your own GPU
via [Ollama](https://ollama.com): fillers out, false starts out, spoken
corrections applied, abandoned thoughts dropped, and nothing else touched.
This is what Wispr Flow does in the cloud, done on the machine. Install
Ollama, pull the model, and Puck finds it:

    ollama pull qwen2.5:3b-instruct

Measured on an RTX 4070 laptop: 0.1–0.3s for a sentence, 0.8s for a
forty-second ramble, on top of Whisper's half second. The model is loaded when
Puck starts and pinned resident, so the first dictation after a quiet hour is
not the one that pays for a reload. It takes about 2 GB of video memory beside
Whisper's.

**It is local or it does not run.** When Ollama is not answering, this tier
is skipped — Puck never falls back to the network on its own — and the tier
below applies if it is on. `polish_model` and `ollama_url` are in config if
you want a different model; the URL is `127.0.0.1` rather than `localhost` on
purpose, because on Windows that name costs Python two seconds of IPv6 before
it tries the address that works.

The one way a dictation leaves the machine is if you name an Ollama cloud
model yourself, such as `"polish_model": "gemma4:cloud"` with an ollama.com
account signed in (`ollama signin`). Then Ollama forwards each polish request
to its servers and nothing runs on your GPU. Measured on the same ten
dictations the 3B model was scored on below, Gemma 4 got all ten right in
0.3–0.6s — better than the local model and faster than the CLI tier — at the
price of every dictation over 1.5s leaving the machine, and the free plan's
usage caps. The answer check below applies to it all the same, and a slow
round-trip (over 2s for a sentence, up to 6s for a long ramble, since the
model has to say all of it back) means that dictation is pasted as spoken.
When the credits run out Ollama answers 402; Puck then stops asking for ten
minutes at a time, so an unpaid account costs nothing per dictation, and
picks up again by itself once it is topped up.

A 3B model will, now and then, answer the question instead of cleaning it,
or tidy a product name it has never seen into a word it has. So its answer is
checked before pasting: it may not contain a capitalised word or a number you
did not say, its words must appear in the order you said them, and it must
keep at least half of them. Anything that fails is discarded and the
dictation is pasted as spoken. `puck-log` shows every change as `polished
from:` beside the original, and every rejection.

### Only spoken corrections, through the claude CLI

    "repair_corrections": true

A dictation that contains a retraction — *scratch that*, *never mind*, *no
wait*, *sorry, not X, Y*, *I meant* — is sent through the same backend as
instruct mode with one job: apply the correction and change nothing else.
Only dictations with one of those phrases make the trip; the rest keep the
half-second turnaround. A repaired one takes four to five seconds, almost all
of it the CLI starting up, and the puck says *Repairing* meanwhile. Same
caveat as instruct mode: it uses the `claude` CLI and your plan.

Both tiers leave a retraction that *opens* a dictation — "Actually never
mind, scrap that. I like..." — in place, because it is aimed at the message
before it. Undoing that earlier paste is deliberately not attempted; you may
have edited it since.

## Choosing a hotkey

This matters more than it looks. Avoid:

- **`Ctrl+<letter>`** — a control character. `Ctrl+J` is a newline and types
  into any terminal.
- **Anything with `Alt+Space`** — opens the Windows window menu, and its
  auto-repeat while held makes terminals flicker.

Safe: punctuation (`` Ctrl+` ``), function keys, or a single unused key like
`F13` or Scroll Lock. The settings and onboarding windows both warn you.

## Troubleshooting

**Nothing is transcribed / "no speech detected" / "No mic — <device>"**

The puck names the device when it carried no audio at all, as opposed to
carrying a silence you did not fill — a listed device that opens cleanly and
delivers nothing is what an unplugged jack or an idle virtual device looks
like. `puck-log` has the measured peak.

Run `puck-test`. If it reports the pipeline healthy but the ambient level is
near zero, the microphone is the problem, not Whisper. Then run `mictest` and
talk while it measures every device.

Common causes, in order:

1. The mic is muted in hardware (on an Arctis Nova Pro, retracting the boom mutes it).
2. The selected device is a virtual one (SteelSeries Sonar) with nothing routed into it.
3. Windows is blocking mic access — Settings → Privacy & security → Microphone →
   *Let desktop apps access your microphone*.

**The hotkey does nothing**

Check `puck-status` — the daemon may not be running. It also won't fire while
an elevated (admin) window has focus unless Puck is elevated too.

**The first word is missing**

Half a second of silence is put in front of every clip before Whisper hears
it: without a lead-in it tends to drop the first word, and the voice detector
needs a moment to notice that speech has started. If a word is still lost,
look in `puck-log` for `mic opened in 240ms`. Opening the microphone can take
that long when the device has gone idle; the start chime plays only once it
is open, and nothing said before the chime is heard. Wait for the chime.

**Quiet speech gets dropped, or words go missing**

Every clip is raised to a consistent level before Whisper hears it, capped at
12× so an open microphone with nobody talking is not amplified into the hiss
Whisper hallucinates from. A whisper arrives about ten times quieter than a
normal voice, which is exactly the case this exists for. `puck-log` prints
`level: raised 8.3x` when it engaged, and `vad kept 1.2s of 4.0s` when the
voice detector threw most of a clip away — whispered speech has little of the
pitch it listens for, and that line is how to tell which of the two happened.
`"normalize": false` turns the levelling off.

If normal speech is also unreliable, run `calibrate`. It measures your
speaking level, then scores 12 combinations of input boost and
voice-detection sensitivity against sentences you read, keeping whichever
transcribes most accurately.

**A word is consistently wrong**

Check `puck-log` first — it records the raw transcript alongside the cleaned
one, so you can tell whether Whisper misheard it or the filler-word cleanup
rewrote it. Note that homophones (`done` / `Dunn`) are a language-model guess,
not a tuning problem: no setting influences which one it picks.

## Files

| File | Role |
|---|---|
| `puck.py` | The daemon: hotkey, recording, transcription, paste |
| `vfcore.py` | Config, CUDA setup, text cleanup, WER scoring, focus + paste |
| `vfplatform.py` | Every OS-shaped call, behind one interface. Windows and macOS |
| `vfwhisper.py` | Transcription backends, so the engine does not name one |
| `vftheme.py` | Every colour and font. The only file with hex literals |
| `vfmark.py` | The logo drawing itself, at each size it survives. `python vfmark.py puck.ico` writes the shortcut icon; `python vfmark.py puck.png [size]` a square key image for a stream deck |
| `vfwidget.py` | The floating puck, on Windows — a Tk window |
| `vfpanel.py` | The floating puck, on macOS — a native NSPanel |
| `vftray.py` | Tray icon and the procedural logo |
| `vfsettings.py` | Settings window with a live input meter |
| `vfonboard.py` | First-run wizard |
| `vfhotkey.py` | Shared hotkey capture, and which combos misbehave |
| `vfinstruct.py` | The model passes: local polish via Ollama, and instruct-mode rewrite and correction repair via the claude CLI (opt-in) |
| `calibrate.py` | Voice calibration wizard |
| `mictest.py` | Per-device microphone level test |
| `selftest.py` | Automated end-to-end diagnostic |
| `tests.py` | Regression tests — one case per bug that shipped |
| `puckctl.ps1` | start / stop / restart / status / log / autostart |
| `setup.ps1` | Install: venv, dependencies, PATH, verification |
| `requirements.txt` | Runtime dependencies. CPU-capable everywhere |
| `requirements-cuda.txt` | The NVIDIA libraries, which nothing else declares |
| `macbench.py` | Times CPU transcription — step 0 of the macOS port |
| `PORTING-MACOS.md` | What binds this to Win32, and what a port would cost |
| `config.json` | All settings (not in git — machine specific) |
| `puck.log` | Every transcription, with timing |

`DESIGN.md` is the UI reference — tokens, geometry, threading rules and the
constraints that break things silently. Read it before changing anything visual.

## Notes

- Autostart is a shortcut in the Startup folder; toggle it in Settings.
- The puck is created with `WS_EX_NOACTIVATE` so it can never steal focus —
  otherwise the paste would land in the puck instead of your app.
The live transcript on the puck lags slightly on purpose. It shows only words
that two consecutive passes agreed on, because each pass re-transcribes the
whole clip and invents an ending for the sentence you have not finished — so
raw output rewrites itself while you are reading it. What you see never
changes once shown. Turn it off with `"live_preview": false`.

- Whisper gets an `initial_prompt` biased toward developer vocabulary, with
  as many of your names appended as fit, but only on clips over 1.5s. On a
  single word the prompt outweighs the audio and it starts inventing.
- The always-on filler-word and stutter cleanup is local regex only — no
  second model, no added latency. It can delete repetitions and filler but
  never substitutes one word for another. The model passes above are the
  opt-in exception.
- There are no image assets. The logo and tray icon are drawn procedurally.
