"""Turn a long answer into a short spoken data story.

Nobody wants to listen to a three-minute answer. A language model condenses it into two or
three sentences that lead with the finding, and code checks the result: every number in the
story must appear in the answer (the model may drop figures, never invent them), and the story
must be short. If the model is unavailable or fails a check, a plain extract of the answer's
first key sentences is used instead, so Listen always works.

The model is reached through the same OpenAI-compatible LiteLLM gateway as the orchestrator:
LITELLM_BASE names it and LITELLM_KEY_FILE names the file that holds the key.
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Dict, List, Optional

import httpx

from app.speakable import STATED, sentences, strip_markdown

logger = logging.getLogger(__name__)

MODEL = os.getenv("NARRATION_MODEL", "gcp/gemini-3.6-flash")
MAX_WORDS = 35          # about 12 seconds of speech
MIN_WORDS = 10          # shorter than this, the model's reply was cut off
SHORT_ENOUGH = 20       # an answer this short (in plain words, no ids) is read as it is

PROMPT = """You turn an answer from an IT operations assistant into a short spoken summary
for a site reliability engineer who is listening, not reading.

Rules:
- One or two sentences, at most {max_words} words in all.
- Lead with the single most important finding, then the recommendation or next step if the
  answer has one.
- Use at most two numbers, written in digits and copied exactly as they appear in the answer.
  Never compute, round, count or invent a number.
- Plain spoken English. No markdown, lists, tables, code, URLs, ids, host names or field
  names. Name at most one or two items, by their plain names.
- Do not start with "Here is" or mention the assistant, the answer or the table.

Answer:
{answer}

Spoken summary:"""

BOILERPLATE = re.compile(r"^(here (is|are)|below (is|are)|the following|as requested|sure[,.])", re.I)


def read_key(path: str) -> str:
    """The gateway key. A file may hold one bare key, or labelled lines ("old", key, "new",
    key) during a rotation, in which case the key after "new" is used."""
    lines = [l.strip() for l in Path(path).expanduser().read_text().splitlines() if l.strip()]
    if "new" in lines and lines.index("new") + 1 < len(lines):
        return lines[lines.index("new") + 1]
    return lines[0]


def _numbers(text: str) -> List[str]:
    return [n.replace(",", "") for n in STATED.findall(text)]


def check_story(answer: str, story: str) -> Dict[str, object]:
    """The story may only state numbers the answer states, and must be short."""
    known = set(_numbers(answer))
    invented = [n for n in _numbers(story) if n not in known]
    words = len(story.split())
    return {"invented": invented, "words": words,
            "ok": not invented and MIN_WORDS <= words <= MAX_WORDS + 10}


ID_LIKE = re.compile(r"[A-Za-z]+[-_.]?\d|\d[-_.]?[A-Za-z]|[a-z]+[-_.][a-z]+[-_.]")


def extract(answer: str, max_words: int = MAX_WORDS) -> str:
    """The fallback: the answer's first sentences of plain content, never more than max_words.
    Sentences with ids or host names (spelled out letter by letter) and short labels are skipped."""
    parts = re.split(r"(?<=[.!?])\s+", strip_markdown(answer))
    picked, words = [], 0
    for s in parts:
        n = len(s.split())
        if BOILERPLATE.match(s) or s.endswith(":") or n < 5 or ID_LIKE.search(s):
            continue
        if words + n > max_words:
            if not picked:  # a long first sentence: keep its first max_words words
                picked.append(" ".join(s.split()[:max_words]).rstrip(",;") + ".")
            break
        picked.append(s)
        words += n
    return " ".join(picked) or "The answer is shown on screen."


def _clean(text: str) -> str:
    text = re.sub(r"[*_`#>|]", "", text).strip().strip('"').strip()
    return re.sub(r"\s+", " ", text)


def ask_model(answer: str, timeout: float = 20.0) -> Optional[str]:
    base, key_file = os.getenv("LITELLM_BASE"), os.getenv("LITELLM_KEY_FILE")
    if not base or not key_file:
        return None
    # Minimal reasoning keeps the call near two seconds. The budget leaves room for any hidden
    # reasoning, which otherwise cuts the reply short.
    body = {"model": MODEL, "temperature": 0, "max_tokens": 1000, "reasoning_effort": "minimal",
            "messages": [{"role": "user", "content": PROMPT.format(max_words=MAX_WORDS, answer=answer[:12000])}]}
    r = httpx.post(base.rstrip("/") + "/v1/chat/completions", json=body, timeout=timeout,
                   headers={"Authorization": f"Bearer {read_key(key_file)}"})
    r.raise_for_status()
    return _clean(r.json()["choices"][0]["message"]["content"] or "")


def summarize(answer: str, model=ask_model) -> Dict[str, object]:
    """The story to read aloud, where it came from, and the check it passed."""
    prose = strip_markdown(answer)
    # Ids and host names are spelled out letter by letter, so only a short answer of plain words
    # is read as it is.
    has_ids = re.search(r"[A-Za-z]+[-_.]?\d|\d[-_.]?[A-Za-z]|`", answer)
    if len(prose.split()) <= SHORT_ENOUGH and not has_ids:
        return {"story": prose, "source": "answer", "check": check_story(answer, prose)}
    try:
        story = model(answer)
    except Exception as e:  # the gateway is down or slow: fall back, never go silent
        logger.warning("summary model failed (%s), using an extract", type(e).__name__)
        story = None
    if story:
        c = check_story(answer, story)
        if c["ok"]:
            return {"story": story, "source": "model", "model": MODEL, "check": c}
        logger.warning("summary rejected %s, using an extract", c)
    story = extract(answer)
    return {"story": story, "source": "extract", "check": check_story(answer, story)}


# ---- explaining a view: chart to speech ------------------------------------------------------

EXPLAIN_PROMPT = """You explain a {what} on an IT operations dashboard to a site reliability
engineer who is listening, not looking closely.

Rules:
- One or two sentences, at most {max_words} words in all.
- Say what the view shows and the one pattern that matters most (the largest group, an outlier,
  something with errors).
- Name only things the title or the facts name. If the facts do not say what the records
  report, describe the view without guessing it.
- Use at most two numbers, written in digits, and only numbers that appear in the facts below.
  Never estimate a number from the picture.
- Plain spoken English. No markdown, ids, host names or field names.

Title: {title}
Facts:
{facts}

Spoken explanation:"""


# Kinds of IT problem a model tends to reach for when it guesses. A sentence that names one the
# facts and title never mention is dropped, as a sentence with an unstated number is.
PROBLEM_TERMS = ("memory", "cpu", "disk", "storage", "latency", "error", "crash", "outage", "network",
                 "timeout", "throttl", "restart", "oom", "vulnerab", "cve", "certificate", "expir",
                 "kafka", "database", "queue", "packet", "security", "breach", "saturat", "leak")


def _named_problems(text: str) -> set:
    low = text.lower()
    return {t for t in PROBLEM_TERMS if t in low}


def _drop_invented(text: str, known: set, source: str = "") -> str:
    """Keep only the sentences whose numbers and problem names all appear in the source."""
    allowed = _named_problems(source) if source else None
    keep = [s for s in re.split(r"(?<=[.!?])\s+", text)
            if not [n for n in _numbers(s) if n not in known]
            and (allowed is None or _named_problems(s) <= allowed)]
    return " ".join(keep)


def ask_vision_model(prompt: str, image_b64: Optional[str], timeout: float = 30.0) -> Optional[str]:
    base, key_file = os.getenv("LITELLM_BASE"), os.getenv("LITELLM_KEY_FILE")
    if not base or not key_file:
        return None
    content = [{"type": "text", "text": prompt}]
    if image_b64:
        content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}})
    body = {"model": MODEL, "temperature": 0, "max_tokens": 1000, "reasoning_effort": "minimal",
            "messages": [{"role": "user", "content": content}]}
    r = httpx.post(base.rstrip("/") + "/v1/chat/completions", json=body, timeout=timeout,
                   headers={"Authorization": f"Bearer {read_key(key_file)}"})
    r.raise_for_status()
    return _clean(r.json()["choices"][0]["message"]["content"] or "")


def explain(kind: str, title: str, facts: str, image_b64: Optional[str] = None, model=ask_vision_model) -> Dict[str, object]:
    """A spoken explanation of a chart (from its image and the facts) or of the data graph (from
    counts the page computed). Any sentence with a number the facts do not state is dropped."""
    what = "chart" if kind == "chart" else "graph of the records a query returned"
    known = set(_numbers(facts + " " + title))
    prompt = EXPLAIN_PROMPT.format(what=what, max_words=MAX_WORDS, title=title, facts=facts[:6000])
    try:
        text = model(prompt, image_b64 if kind == "chart" else None)
    except Exception as e:
        logger.warning("explain model failed (%s), using a plain description", type(e).__name__)
        text = None
    source = "model"
    if text:
        text = _drop_invented(text, known, facts + " " + title)
    if not text or len(text.split()) < 6:
        source = "plain"
        text = (f"The chart shows {title.rstrip('.')}." if kind == "chart" and title
                else f"The graph shows the records returned for {title.rstrip('.')}." if title
                else "The view shows the data returned for the last question.")
    return {"story": text, "source": source, "check": check_story(facts + " " + title, text)}
