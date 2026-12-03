"""Whisper backends behind one interface.

`puck.py` used to call `faster_whisper.WhisperModel.transcribe` directly
and unpack its `(segments, info)` pair at three call sites. It now asks for a
backend and gets back plain text, so the engine that produces it can change per
platform without the engine that uses it noticing.

Two backends:

    faster-whisper   ctranslate2. cuda/float16 on Windows, cpu/int8 anywhere.
    mlx-whisper      Metal. Apple Silicon only, and ~2.6x the CPU fallback.

Why the second one exists: ctranslate2 has no Metal backend, so on an M-series
Mac `faster-whisper` silently lands on cpu/int8 and takes ~3.5s to turn a 4s
dictation into text. Measured on an M1, same clip, same model:

    faster-whisper cpu/int8    3.52s    0.83x realtime
    mlx-whisper    Metal       1.38s    0.32x realtime

See PORTING-MACOS.md section 4. The ladder below prefers MLX on macOS and keeps
cpu/int8 underneath it, so a Mac without `mlx-whisper` installed still works -
slowly, and saying so in the log.

Both backends take a float32 numpy array at 16kHz, never a file path. That is
not incidental: `mlx_whisper` shells out to `ffmpeg` to decode paths, and
Puck already holds the audio as an array from sounddevice.

One behavioural difference the caller cannot see: `beam_size` does nothing on
MLX, which has no beam decoder. See MlxWhisper.transcribe.
"""
import vfcore
import vfplatform

# faster-whisper's short names to the mlx-community conversions of the same
# weights. Anything containing "/" is passed through as an explicit repo.
MLX_REPOS = {
    "turbo": "mlx-community/whisper-large-v3-turbo",
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "large-v2": "mlx-community/whisper-large-v2-mlx",
    "medium": "mlx-community/whisper-medium-mlx",
    "small": "mlx-community/whisper-small-mlx",
    "base": "mlx-community/whisper-base-mlx",
    "tiny": "mlx-community/whisper-tiny-mlx",
}


def mlx_repo(model_name):
    if "/" in model_name:
        return model_name
    return MLX_REPOS.get(model_name, MLX_REPOS["turbo"])


def _speech_only(audio, vad):
    """Drop the silence, the way faster-whisper's vad_filter=True would.

    MLX has no VAD of its own. Rather than let it decode dead air - which is
    where Whisper invents "Thank you." and "Bye." - the same Silero model
    faster-whisper ships is run here and the speech is stitched back together.
    Returns None when there is no speech at all.
    """
    try:
        import numpy as np
        from faster_whisper.vad import (VadOptions, get_speech_timestamps,
                                        collect_chunks)
        opts = VadOptions(
            threshold=vad.get("threshold", 0.5),
            min_silence_duration_ms=vad.get("min_silence_duration_ms", 2000))
        stamps = get_speech_timestamps(audio, opts)
        if not stamps:
            return None
        chunks = collect_chunks(audio, stamps)
        if isinstance(chunks, tuple):        # 1.2 returns (chunks, metadata)
            chunks = chunks[0]
        if not len(chunks):
            return None
        return np.concatenate(chunks)
    except Exception as exc:
        # A broken VAD must not lose the dictation; decode the raw audio.
        vfcore.log(f"vad skipped: {exc.__class__.__name__}: {exc}")
        return audio


class FasterWhisper:
    """ctranslate2, via faster-whisper. Its own VAD is used as before."""

    def __init__(self, model_name, device, compute):
        from faster_whisper import WhisperModel
        self.label = f"faster-whisper {device}/{compute}"
        self.model = WhisperModel(model_name, device=device, compute_type=compute)

    def transcribe(self, audio, *, language=None, beam_size=5,
                   initial_prompt=None, vad=None,
                   condition_on_previous_text=False):
        segments, info = self.model.transcribe(
            audio,
            language=language,
            beam_size=beam_size,
            vad_filter=bool(vad),
            vad_parameters=dict(vad) if vad else None,
            initial_prompt=initial_prompt,
            condition_on_previous_text=condition_on_previous_text)
        text = " ".join(s.text.strip() for s in segments).strip()
        # How much of the clip the voice detector let through, for the log.
        # Whispered speech has no pitch, which is most of what Silero listens
        # for, so a whisper that "comes back confused" may simply have been
        # cut out before Whisper heard it - and this is the only way to tell.
        if vad:
            self.last_vad = (float(info.duration),
                             float(getattr(info, "duration_after_vad", info.duration)))
        else:
            self.last_vad = None
        return text


class MlxWhisper:
    """Metal, via mlx-whisper. VAD is done here because MLX has none."""

    def __init__(self, model_name):
        import mlx_whisper                                    # noqa: F401
        self.repo = mlx_repo(model_name)
        self.label = f"mlx-whisper metal ({self.repo.split('/')[-1]})"
        self._mlx = mlx_whisper
        self._warned_beam = False

    def transcribe(self, audio, *, language=None, beam_size=5,
                   initial_prompt=None, vad=None,
                   condition_on_previous_text=False):
        if vad:
            before = len(audio) / vfcore.SAMPLE_RATE
            audio = _speech_only(audio, vad)
            kept = 0.0 if audio is None else len(audio) / vfcore.SAMPLE_RATE
            self.last_vad = (before, kept)
            if audio is None or not len(audio):
                return ""
        else:
            self.last_vad = None
        # beam_size is dropped, not lowered. mlx-whisper's DecodingOptions
        # declares the field, but supplying it at all - even 1 - selects a
        # beam decoder it does not have and raises NotImplementedError. What
        # is left is greedy decoding with mlx-whisper's own temperature
        # fallback, which is the quality mechanism OpenAI's whisper uses.
        if beam_size and beam_size > 1 and not self._warned_beam:
            self._warned_beam = True
            vfcore.log(f"mlx: beam_size={beam_size} ignored "
                       "(no beam decoder); greedy + temperature fallback")
        result = self._mlx.transcribe(
            audio,
            path_or_hf_repo=self.repo,
            language=language,
            initial_prompt=initial_prompt,
            condition_on_previous_text=condition_on_previous_text)
        return (result.get("text") or "").strip()


def attempts(cfg):
    """(label, factory) pairs to try in order, best first.

    Kept as a ladder rather than a single choice for the reason it always was:
    a machine that cannot run the fast path should still dictate.
    """
    name = cfg.get("model", "turbo")
    device = cfg.get("device", "cuda")

    # "cuda" is the shipped default and means "the fast one here", not
    # literally CUDA - an untouched config.json on a Mac must still get Metal.
    if vfplatform.IS_MAC and device in ("cuda", "auto", "mlx", "metal"):
        return [("mlx", lambda: MlxWhisper(name)),
                ("cpu/int8", lambda: FasterWhisper(name, "cpu", "int8"))]
    if device == "cuda":
        return [("cuda/float16", lambda: FasterWhisper(name, "cuda", "float16")),
                ("cpu/int8", lambda: FasterWhisper(name, "cpu", "int8"))]
    compute = "float16" if device == "cuda" else "int8"
    return [(f"{device}/{compute}", lambda: FasterWhisper(name, device, compute))]


def load(cfg):
    """Walk the ladder. Returns a ready backend, or None if all of them failed."""
    import numpy as np
    last = None
    for label, factory in attempts(cfg):
        try:
            vfcore.log(f"loading {cfg.get('model', 'turbo')} on {label}")
            backend = factory()
            # Decode a second of silence so the first real dictation is not
            # paying for lazy weight loading and Metal kernel compilation.
            backend.transcribe(np.zeros(vfcore.SAMPLE_RATE, dtype=np.float32),
                               language="en", beam_size=1)
            # Warm the VAD too. Silero loads its ONNX graph on first use, which
            # costs about a second - and that second would otherwise land on
            # the user's first dictation rather than on startup.
            _speech_only(np.zeros(vfcore.SAMPLE_RATE, dtype=np.float32),
                         {"threshold": 0.5, "min_silence_duration_ms": 900})
            vfcore.log(f"ready on {backend.label}")
            return backend
        except Exception as exc:
            last = exc
            vfcore.log(f"{label} failed: {exc.__class__.__name__}: {exc}")
    vfcore.log(f"FATAL: could not load whisper: {last}")
    return None
