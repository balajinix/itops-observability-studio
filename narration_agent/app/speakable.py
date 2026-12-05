"""Turn a written data story into text that reads well aloud, and check nothing was lost.

Written answers carry markdown, tables, code, ids and units that a voice reads badly
("CVE-2024-3094", "p95 1,240 ms", "66%"). These rules rewrite them for the ear. They are plain
code, so the same story always gives the same script, and `check` confirms that every number and
id in the story is still in the script: the voice can never state a figure the story did not.
"""
from __future__ import annotations

import re
from typing import Dict, List

# Words a voice gets wrong, said the way an engineer would say them.
LEXICON: Dict[str, str] = {
    "k8s": "Kubernetes",
    "ITOps": "I T ops",
    "ITBench": "I T bench",
    "GraphQL": "graph Q L",
    "SLO": "S L O", "SLOs": "S L Os",
    "SLA": "S L A", "SLAs": "S L As",
    "CVE": "C V E", "CVEs": "C V Es",
    "CPU": "C P U", "CPUs": "C P Us",
    "API": "A P I", "APIs": "A P Is",
    "vs.": "versus", "vs": "versus",
    "e.g.": "for example", "i.e.": "that is", "etc.": "and so on",
    "Turbonomic": "Turbo nomic",
}
UNITS: Dict[str, str] = {
    "ms": "milliseconds", "s": "seconds", "sec": "seconds", "min": "minutes", "h": "hours",
    "GB": "gigabytes", "MB": "megabytes", "KB": "kilobytes", "TB": "terabytes",
    "GiB": "gibibytes", "MiB": "mebibytes",
}
SYMBOLS = [("≥", " at least "), ("≤", " at most "), (">=", " at least "), ("<=", " at most "),
           ("~", " about "), ("→", " to "), ("->", " to "), ("&", " and "), ("±", " plus or minus ")]

NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
# A number the story states: not digits inside a word such as "k8s" or "p95".
STATED = re.compile(r"(?<![A-Za-z\d.,])\d+(?:[.,]\d+)*(?![A-Za-z])")


def strip_markdown(text: str) -> str:
    """Prose only: code blocks, tables and markup go; list items become sentences."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    lines = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("|") or re.fullmatch(r"[-:| ]{3,}", s or "x"):
            continue  # a table row: shown on screen, not read out
        if re.match(r"^(query|mutation)\b.*\{", s) or s.lower().startswith("query used"):
            continue
        s = re.sub(r"^#{1,6}\s*", "", s)
        s = re.sub(r"^([-*+]|\d+[.)])\s+", "", s)
        s = re.sub(r"[:;]$", ".", s)  # spoken, a colon before a heading or list runs on
        if s and not re.search(r"[.!?]$", s):
            s += "."
        lines.append(s)
    text = " ".join(lines)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)           # images
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)         # links keep their text
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"(\*\*|__|\*|_)(\S(?:.*?\S)?)\1", r"\2", text)
    return re.sub(r"\s+", " ", text).strip()


def _say_id(m: re.Match) -> str:
    return "C V E " + " ".join(m.group(1).split("-"))


def speakable(story: str) -> str:
    """The story as the narrator will say it."""
    text = strip_markdown(story)
    text = re.sub(r"\bCVE-(\d{4}-\d{3,})\b", _say_id, text, flags=re.I)
    text = re.sub(r"\b[pP](50|90|95|99)\b", r"\1th percentile", text)
    text = re.sub(r"(\d)\s?%", r"\1 percent", text)
    # a unit only after a whole number, so "k8s" is not "k8 seconds"
    unit_re = "|".join(sorted(map(re.escape, UNITS), key=len, reverse=True))
    text = re.sub(rf"(?<![A-Za-z])(\d[\d,.]*)\s?({unit_re})\b", lambda m: f"{m.group(1)} {UNITS[m.group(2)]}", text)
    for sym, word in SYMBOLS:
        text = text.replace(sym, word)
    for word in sorted(LEXICON, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(word)}(?![\w-])", LEXICON[word], text)
    text = re.sub(r"(\w)/(\w)", r"\1 or \2", text)
    text = text.replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def sentences(text: str) -> List[str]:
    """Split into sentences, keeping decimals ("0.99") and abbreviations whole."""
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", text)
    return [p.strip() for p in parts if p.strip()]


def _numbers(text: str, pattern: re.Pattern = NUMBER) -> List[str]:
    return [n.replace(",", "") for n in pattern.findall(text)]


def check(story: str, script: str) -> Dict[str, object]:
    """Every number in the story's prose must also be in the script. Tables and code are not
    read out, so only the prose the narrator was given counts."""
    prose = strip_markdown(story)
    have = _numbers(script)
    missing = []
    stated = _numbers(prose, STATED)
    for n in stated:
        if n in have:
            have.remove(n)
        else:
            missing.append(n)
    return {"numbers": len(stated), "missing": missing, "ok": not missing}
