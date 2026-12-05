"""The voice: turns sentences into one audio clip, with each sentence's start and end time.

The engine sits behind `synth(sentence) -> samples`, so Kokoro can be swapped for another
engine (Piper, Watson Text to Speech) without touching the rest. Kokoro runs on the machine
itself: the story never leaves it.
"""
from __future__ import annotations

import io
import os
import threading
import time
from typing import Dict, List, Protocol

import numpy as np

SAMPLE_RATE = 24000
PAUSE_S = 0.25  # silence between sentences
VOICE = os.getenv("NARRATION_VOICE", "af_heart")


class Engine(Protocol):
    name: str
    voice: str

    def synth(self, sentence: str) -> np.ndarray: ...


class KokoroEngine:
    """Kokoro-82M (Apache 2.0) through its own Python package. Loaded once; about five
    seconds the first time, then each sentence takes a fraction of its spoken length."""

    name = "kokoro-82m"

    def __init__(self, voice: str = VOICE):
        from kokoro import KPipeline  # imported here so the tests need no model

        self.voice = voice
        self._pipe = KPipeline(lang_code=voice[0], repo_id="hexgrad/Kokoro-82M")
        self._lock = threading.Lock()  # one synthesis at a time on the shared model

    def synth(self, sentence: str) -> np.ndarray:
        with self._lock:
            chunks = [a for _, _, a in self._pipe(sentence, voice=self.voice)]
        chunks = [c.numpy() if hasattr(c, "numpy") else np.asarray(c) for c in chunks]
        return np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, np.float32)


def narrate(engine: Engine, parts: List[str]) -> Dict[str, object]:
    """Speak each sentence in turn and join them with short pauses."""
    t0 = time.perf_counter()
    gap = np.zeros(int(PAUSE_S * SAMPLE_RATE), np.float32)
    clips, timeline, at, first = [], [], 0.0, None
    for i, text in enumerate(parts):
        audio = engine.synth(text)
        if first is None:
            first = time.perf_counter() - t0
        if i:
            clips.append(gap)
            at += PAUSE_S
        clips.append(audio)
        length = len(audio) / SAMPLE_RATE
        timeline.append({"text": text, "start": round(at, 3), "end": round(at + length, 3)})
        at += length
    audio = np.concatenate(clips) if clips else np.zeros(0, np.float32)
    took = time.perf_counter() - t0
    return {
        "wav": to_wav(audio),
        "sentences": timeline,
        "timing": {"audio_s": round(at, 2), "synth_s": round(took, 2),
                   "first_sentence_s": round(first or 0.0, 2),
                   "real_time_factor": round(took / at, 3) if at else None},
    }


def to_wav(audio: np.ndarray) -> bytes:
    import soundfile as sf

    buf = io.BytesIO()
    sf.write(buf, audio, SAMPLE_RATE, format="WAV", subtype="PCM_16")
    return buf.getvalue()
