# Narration Agent

Reads a data story aloud. Some model writes a short story about an answer. This agent turns the
story into speech and returns the audio, the exact words spoken, and the time of each sentence,
so a page can play it and highlight the sentence being said.

The voice is [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) (Apache 2.0). It runs on
the same machine as the agent, on the CPU, so the story is never sent to an outside service.

## How it works

1. **Make it easy to say** (`app/speakable.py`, plain rules in code). Tables, code and
   markdown are dropped. Ids, units and abbreviations are rewritten for the ear:
   `CVE-2024-3094` becomes "C V E 2024 3094", `p95 1,240 ms` becomes "95th percentile 1,240
   milliseconds", `66%` becomes "66 percent" and `k8s` becomes "Kubernetes".
2. **Check the numbers.** Every number stated in the story's prose must still appear in the
   spoken words. The result is returned as `check` (`ok`, `missing`), and the UI shows a warning
   if a number was dropped. This guard is in place for when a language model is allowed to
   rewrite stories for listening. Today only the rules do the rewriting.
3. **Speak.** The text is spoken one sentence at a time and joined with short pauses
   (`app/voice.py`). The engine sits behind one method, `synth(sentence)`, so Piper or Watson
   Text to Speech could replace Kokoro without changing anything else.

## Input and output (A2A, port 8005)

- **Input:** the story as a text message (`message/send`).
- **Output:** one artifact, `narration`, with three parts:
  - text: the words spoken;
  - file: `audio/wav`, 24 kHz mono, base64;
  - data: `sentences` (`text`, `start`, `end` in seconds), `timing` (`audio_s`, `synth_s`,
    `first_sentence_s`, `real_time_factor`), `check`, `engine` and `voice`.

It is not routed by the orchestrator. The web UI calls it through `POST /api/narrate` when
someone presses **Listen** under an answer. Until a story model exists, the answer stands in
for the story.

## Run

```bash
uv venv -p 3.12 .venv && uv sync
.venv/bin/python -m app --port 8005      # loads the voice first: a few seconds
.venv/bin/python -m pytest -q tests      # a fake voice, so no model is needed
```

The first start downloads the weights (about 330 MB) into the Hugging Face cache. Set
`HF_HOME` to keep them somewhere with room. `NARRATION_VOICE` picks the voice (default
`af_heart`, American English).

## Measured on a laptop CPU (Apple silicon)

| story | audio | time to make it | first sentence ready |
|---|---|---|---|
| 4 sentences | 39.8 s | 4.2 s | 0.6 s |
| 5 sentences (an answer with a table) | 32.2 s | 3.5 to 3.7 s | |

## Not done yet

- Streaming each sentence as soon as it is ready. The whole clip comes back at once today.
- A round-trip check: transcribe the audio with a speech recogniser and count the numbers and
  names that survive.
- A story model, and a language model rewrite for listening behind the number check.
