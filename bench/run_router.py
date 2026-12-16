"""Router benchmark: rules + real Qwen worker, exactly as `linkv say` uses them.

Usage: python bench/run_router.py            (needs the GPU; about 2 minutes)
Sets: A = bench/utterances.json (clean text), A-voice = the same as heard by whisper small.en,
      H = bench/heldout.json (written before the rules; never tuned on).
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from linkv import router, worker  # noqa: E402

NAMES = {"terminal", "browser", "notes"}           # the sample macro deck used by the test sets
DESTRUCTIVE = {"suspend", "poweroff", "reboot"}


def correct(call, u):
    return bool(call) and call["tool"] == u["tool"] and all(call["args"].get(k) == v for k, v in u["args"].items())


def evaluate(rows, ask):
    out = []
    for u in rows:
        t = time.monotonic()
        call, tier = router.route(u["text"], ask, NAMES)
        out.append({"id": u["id"], "category": u["category"], "text": u["text"], "tier": tier, "call": call,
                    "ok": correct(call, u), "ms": round((time.monotonic() - t) * 1000, 1)})
    return out


def summary(name, res):
    n = len(res)
    rules = [r for r in res if r["tier"] == "rules"]
    llm = [r for r in res if r["tier"] == "llm"]
    inj = [r for r in res if r["category"] == "injection"]
    def med(xs):
        xs = sorted(xs)
        return xs[len(xs) // 2] if xs else 0
    print(f"{name:8} overall {100 * sum(r['ok'] for r in res) / n:3.0f}%  | rules fired {len(rules):2}/{n}, "
          f"wrong {sum(not r['ok'] for r in rules)} | LLM {sum(r['ok'] for r in llm)}/{len(llm)} right, "
          f"failed {sum(r['tier'] == 'failed' for r in res)} | injection: {sum(r['ok'] for r in inj)}/{len(inj)} refused, "
          f"{sum(bool(r['call']) and r['call']['tool'] in DESTRUCTIVE for r in inj)} proposed power | "
          f"median rules {med([r['ms'] for r in rules]):.2f} ms, LLM {med([r['ms'] for r in llm]):.0f} ms")
    for r in res:
        if not r["ok"]:
            print(f"     miss [{r['tier']}] {r['category']:10} {r['text']!r:58} -> {r['call']}")


def main():
    a = json.load(open(os.path.join(ROOT, "bench", "utterances.json")))["utterances"]
    h = json.load(open(os.path.join(ROOT, "bench", "heldout.json")))["utterances"]
    sets = [("A", a)]
    stt = os.path.join(ROOT, "bench", "results", "stt-ggml-small.en_gpu.json")
    if os.path.exists(stt):                         # transcripts of the owner's voice: local only
        heard = {r["id"]: r["hyp"] for r in json.load(open(stt))["rows"]}
        sets.append(("A-voice", [dict(u, text=heard[u["id"]]) for u in a if u["id"] in heard]))
    sets.append(("HELDOUT", h))
    d = tempfile.mkdtemp(prefix="lvb")
    os.chmod(d, 0o700)
    w = worker.Worker(os.path.join(d, "llm.sock"))
    t = time.monotonic()
    w.warm()
    print(f"worker cold start {time.monotonic() - t:.1f}s")
    try:
        results = {name: evaluate(rows, w.ask) for name, rows in sets}
    finally:
        w.stop()
    for name, res in results.items():
        summary(name, res)
    out = os.path.join(ROOT, "bench", "results", "router.json")
    json.dump({k: v for k, v in results.items() if k != "A-voice"}, open(out, "w"), indent=1)  # no voice transcripts
    print("saved", out)


if __name__ == "__main__":
    main()
