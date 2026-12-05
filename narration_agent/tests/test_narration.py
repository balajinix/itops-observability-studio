"""Tests for the narration agent with a fake voice (no model needed).

    cd narration_agent && .venv/bin/python -m pytest -q tests
"""
import base64
import io
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.agent import NarrationAgentExecutor, prepare  # noqa: E402
from app.story import check_story, extract, read_key, summarize  # noqa: E402
from app.speakable import check, sentences, speakable, strip_markdown  # noqa: E402
from app.voice import PAUSE_S, SAMPLE_RATE, narrate  # noqa: E402

STORY = """## Trace sampling at 30%

| method | errors kept |
|---|---|
| random | 6 of 24 |

- **Errors and slow first** kept all 24 traces with errors and saved 66% of the data.
- Random sampling kept only 6 of the 24, so most failures would be lost.

Query used:
```
query { itbench_traces(first: 2000) { id } }
```
"""


class FakeVoice:
    name, voice = "fake", "test"

    def synth(self, sentence):  # 0.01 s of sound per character
        return np.full(int(len(sentence) * 0.01 * SAMPLE_RATE), 0.1, np.float32)


def test_markdown_tables_and_code_are_not_read_out():
    text = strip_markdown(STORY)
    assert "|" not in text and "query" not in text.lower() and "**" not in text
    assert text.startswith("Trace sampling at 30%.")


def test_units_ids_and_abbreviations_are_said_in_words():
    s = speakable("CVE-2024-3094 is open; p95 is 1,240 ms, 66% of SLOs hold, vs 3 GB on k8s.")
    assert "C V E 2024 3094" in s
    assert "95th percentile" in s and "1,240 milliseconds" in s
    assert "66 percent" in s and "S L Os" in s and "versus" in s and "3 gigabytes" in s
    assert "Kubernetes" in s


def as_is(answer):  # a summariser that keeps the whole prose, to test the later steps
    from app.speakable import strip_markdown
    return {"story": strip_markdown(answer), "source": "answer", "check": {"ok": True}}


def test_every_number_in_the_prose_survives():
    plan = prepare(STORY, as_is)
    assert plan["check"]["ok"], plan["check"]
    assert plan["check"]["numbers"] == 5  # 30, 24, 66, 6, 24: the table's numbers are not read out


def test_check_reports_a_dropped_number():
    c = check("Kept 24 of 24 errors and saved 66%.", "Kept all errors and saved 66 percent.")
    assert not c["ok"] and c["missing"] == ["24", "24"]


def test_digits_inside_words_are_not_counted_as_numbers():
    story = "Two CVEs, including CVE-2024-3094, are open on k8s nodes; p95 is 1,240 ms."
    c = check(story, speakable(story))
    assert c["ok"], c
    assert c["numbers"] == 3  # 2024, 3094, 1240


def test_a_line_ending_in_a_colon_ends_a_sentence():
    text = speakable("Here are the results:\n\n## Sampling comparison\n\nRecommendation:\n- use errors first")
    assert text == "Here are the results. Sampling comparison. Recommendation. use errors first."


def test_sentences_keep_decimals_whole():
    assert sentences("The score was 0.99 at best. Random scored 0.71.") == [
        "The score was 0.99 at best.", "Random scored 0.71."]


def test_narrate_times_each_sentence_and_joins_with_pauses():
    out = narrate(FakeVoice(), ["One two.", "Three four five."])
    first, second = out["sentences"]
    assert first["start"] == 0 and first["end"] == pytest.approx(0.08, abs=1e-3)
    assert second["start"] == pytest.approx(first["end"] + PAUSE_S, abs=1e-3)
    audio, rate = sf.read(io.BytesIO(out["wav"]))
    assert rate == SAMPLE_RATE
    assert len(audio) / rate == pytest.approx(second["end"], abs=1e-3)
    assert out["timing"]["audio_s"] == pytest.approx(second["end"], abs=0.01)


# ---- the A2A executor ------------------------------------------------------------------------

class FakeQueue:
    def __init__(self):
        self.events = []

    async def enqueue_event(self, e):
        self.events.append(e)


def _context(text):
    from a2a.server.agent_execution import RequestContext
    from a2a.types import Message, MessageSendParams, Part, Role, TextPart
    msg = Message(role=Role.user, parts=[Part(root=TextPart(text=text))], messageId="m1")
    return RequestContext(request=MessageSendParams(message=msg))


@pytest.mark.asyncio
async def test_executor_returns_script_audio_and_timeline():
    q = FakeQueue()
    await NarrationAgentExecutor(FakeVoice(), as_is).execute(_context(STORY), q)
    art = next(e for e in q.events if type(e).__name__ == "TaskArtifactUpdateEvent").artifact
    text, audio, data = (p.root for p in art.parts)
    assert "66 percent" in text.text and "|" not in text.text
    assert audio.file.mimeType == "audio/wav"
    assert base64.b64decode(audio.file.bytes)[:4] == b"RIFF"
    assert data.data["check"]["ok"] and len(data.data["sentences"]) == len(sentences(text.text))
    assert q.events[-1].status.state.value == "completed"


@pytest.mark.asyncio
async def test_story_with_only_a_table_fails_clearly():
    q = FakeQueue()
    await NarrationAgentExecutor(FakeVoice(), as_is).execute(_context("| a | b |\n|---|---|\n| 1 | 2 |"), q)
    last = q.events[-1]
    assert last.status.state.value == "failed"
    assert "no prose" in last.status.message.parts[0].root.text


# ---- the short spoken story ------------------------------------------------------------------

LONG = (STORY + "\n" + " ".join(
    f"Service {i} kept {i} of its traces and its endpoints were all covered." for i in range(1, 12)))


def test_a_short_answer_is_read_as_it_is():
    out = summarize("Errors first kept 24 of 24 traces with errors.", model=lambda a: 1 / 0)
    assert out["source"] == "answer" and out["story"] == "Errors first kept 24 of 24 traces with errors."


def test_a_long_answer_is_summarised_by_the_model():
    story = "Errors and slow first kept all 24 traces with errors and saved 66% of the data. Use it."
    out = summarize(LONG, model=lambda a: story)
    assert out["source"] == "model" and out["story"] == story and out["check"]["ok"]


def test_a_story_with_an_invented_number_falls_back_to_an_extract():
    out = summarize(LONG, model=lambda a: "Sampling saved 91% of the data.")
    assert out["source"] == "extract" and "91" not in out["story"]
    assert check_story(LONG, "Sampling saved 91% of the data.")["invented"] == ["91"]


def test_a_cut_off_story_falls_back_to_an_extract():
    out = summarize(LONG, model=lambda a: "Sampling errors and slow traces first")
    assert out["source"] == "extract"


def test_a_failing_model_falls_back_to_an_extract():
    def down(a):
        raise TimeoutError
    out = summarize(LONG, model=down)
    assert out["source"] == "extract" and out["check"]["ok"]
    assert len(out["story"].split()) <= 60


def test_the_extract_skips_headings_and_lead_ins():
    text = "Here is the comparison you asked for:\n\n## Results\n\nErrors first kept every error and saved most of the data. " * 1
    assert extract(text).startswith("Errors first kept every error")


def test_the_extract_skips_ids_and_stays_short():
    text = ("Container pods are grouped by cluster, namespace and owner workload across the estate.\n"
            "Clusters.\n- cluster-7dtq20.k8s.local\n- cluster-8mkn0q.k8s.local\n" + "Pods run on many hosts. " * 20)
    out = extract(text)
    assert "cluster-7dtq20" not in out and len(out.split()) <= 35
    assert out.startswith("Container pods are grouped")


def test_the_key_file_may_hold_old_and_new_keys(tmp_path):
    f = tmp_path / "k.txt"
    f.write_text("old\nkey-one\nnew\nkey-two\n")
    assert read_key(str(f)) == "key-two"
    f.write_text("key-only\n")
    assert read_key(str(f)) == "key-only"


# ---- explaining a view -------------------------------------------------------------------------

from app.story import explain  # noqa: E402


def test_explain_keeps_only_numbers_the_facts_state():
    facts = "Question: open CVE findings by priority. Answer: 8 open findings, 3 have priority 2."
    out = explain("chart", "Open CVE findings by priority", facts, "aGk=",
                  model=lambda p, img: "The chart shows 8 open findings by priority. About 40 percent are priority 1.")
    assert out["story"] == "The chart shows 8 open findings by priority." and out["source"] == "model"


def test_explain_drops_a_sentence_naming_a_problem_the_facts_do_not():
    facts = "69 nodes.\n68 event records.\nevent problem: RequestErrorRate (11), RequestLatency (8)."
    reply = ("The graph shows 68 open events, most reporting request errors. "
             "The largest group is a cluster of high memory usage alerts.")
    out = explain("graph", "Which application events are open", facts, None, model=lambda p, img: reply)
    assert "memory" not in out["story"] and "68 open events" in out["story"]


def test_explain_falls_back_to_a_plain_description():
    out = explain("graph", "Which services are monitored", "6 services", None, model=lambda p, img: None)
    assert out["source"] == "plain" and "Which services are monitored" in out["story"]


def test_the_chart_image_is_passed_only_for_charts():
    seen = []
    explain("graph", "t", "f", "aGk=", model=lambda p, img: seen.append(img) or "A graph of six services and their endpoints.")
    explain("chart", "t", "f", "aGk=", model=lambda p, img: seen.append(img) or "A chart of six services and their endpoints.")
    assert seen == [None, "aGk="]


@pytest.mark.asyncio
async def test_executor_explains_a_view_from_a_data_part():
    from a2a.server.agent_execution import RequestContext
    from a2a.types import DataPart, Message, MessageSendParams, Part, Role, TextPart
    msg = Message(role=Role.user, messageId="m2", parts=[
        Part(root=TextPart(text="Open CVE findings by priority")),
        Part(root=DataPart(data={"mode": "explain", "kind": "chart", "title": "Open CVE findings", "facts": "8 open"}))])
    q = FakeQueue()
    ex = NarrationAgentExecutor(FakeVoice(), as_is, explainer=lambda k, t, f, i: {"story": "The chart shows 8 open findings.", "source": "model", "check": {"ok": True}})
    await ex.execute(RequestContext(request=MessageSendParams(message=msg)), q)
    art = next(e for e in q.events if type(e).__name__ == "TaskArtifactUpdateEvent").artifact
    assert art.parts[2].root.data["story"] == "The chart shows 8 open findings."
