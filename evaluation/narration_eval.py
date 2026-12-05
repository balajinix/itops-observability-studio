"""Spoken summaries for the answers of an eval run, made by the narration agent through the studio's
/api/narrate, exactly as the Listen button does. Records where each story came from (model summary,
extract fallback, or the answer read as it is), the number check, length and audio duration.
    python3 narration_eval.py <comprehensive_evaluation.csv> <out.json>
"""
import csv, json, sys, time, urllib.request, statistics
src, out = sys.argv[1:3]
URL = "http://127.0.0.1:8090/api/narrate"
res = []
for r in csv.DictReader(open(src)):
    t = r["actual_response"]
    answer = "\n".join(l[5:] if l.startswith("TEXT ") else l for l in t.split("\nTEXT ", 1)[1:]).strip() if "\nTEXT " in t else ""
    if not answer:
        res.append({"task": r["task_type"], "answer_words": 0, "skipped": True}); continue
    t0 = time.time()
    try:
        req = urllib.request.Request(URL, data=json.dumps({"text": answer}).encode(), headers={"Content-Type": "application/json"})
        o = json.load(urllib.request.urlopen(req, timeout=180))
        res.append({"task": r["task_type"], "answer_words": len(answer.split()), "source": o.get("story_source"),
                    "invented": (o.get("story_check") or {}).get("invented"), "story_words": len((o.get("story") or "").split()),
                    "audio_s": (o.get("timing") or {}).get("audio_s"), "timing": o.get("timing"), "wall_s": time.time() - t0,
                    "story": o.get("story")})
    except Exception as e:
        res.append({"task": r["task_type"], "answer_words": len(answer.split()), "error": str(e)[:200], "wall_s": time.time() - t0})
    json.dump(res, open(out, "w"), indent=1)
    print(len(res), res[-1].get("source"), res[-1].get("story_words"), res[-1].get("audio_s"), flush=True)
print("done", flush=True)
