"""Speech benchmark: your recorded WAVs -> whisper.cpp -> word error rate, speed, memory.

Usage: python bench/run_stt.py MODEL_FILE [--runs 3] [--threads 8]
Expects bench/wavs/NNN.wav (NNN = utterance id, e.g. 001.wav, 105.wav; see bench/record.sh).
Results: bench/results/stt-<model>.json.  CPU only for now (the whisper-cli we built).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import measure  # noqa: E402

HOME = os.path.expanduser("~/.local/share/linkv")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Two builds of the same whisper.cpp: plain CPU, and Vulkan (GPU). Picked with --build.
BUILDS = {"cpu": os.path.join(HOME, "src/whisper/tree/build/bin/whisper-cli"),
          "vulkan": os.path.join(HOME, "src/whisper/tree/build-vulkan/bin/whisper-cli")}
CLI = BUILDS["cpu"]
ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def number_words(n):
    """0..999 -> English words, so '30' from whisper matches 'thirty' in our reference."""
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("" if n % 10 == 0 else " " + ONES[n % 10])
    if n < 1000:
        return ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + number_words(n % 100))
    return str(n)


def normalise(text):
    """lowercase, '%'->percent, digits->words, drop punctuation. Both sides go through this."""
    t = text.lower().replace("%", " percent ")
    t = re.sub(r"\d+", lambda m: " " + number_words(int(m.group())) + " ", t)
    return re.sub(r"[^a-z ]", " ", t.replace("-", " ")).split()


def wer(reference, hypothesis):
    """Word error rate = (substitutions + deletions + insertions) / reference words (edit distance)."""
    r, h = normalise(reference), normalise(hypothesis)
    if not r:
        return 0.0 if not h else 1.0
    prev = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        cur = [i]
        for j, hw in enumerate(h, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rw != hw)))
        prev = cur
    return prev[-1] / len(r)


def wav_seconds(path):
    with wave.open(path) as w:
        return w.getnframes() / w.getframerate()


def transcribe(model, wav, threads, extra=()):
    """Run whisper-cli once. Returns (text, seconds, memory dict)."""
    import time
    t = time.monotonic()
    p = subprocess.Popen([CLI, "-m", model, "-f", wav, "-nt", "-np", "-t", str(threads), "-l", "en", *extra],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                         env=dict(os.environ, LD_LIBRARY_PATH=os.path.dirname(CLI)))
    with measure.Sampler(p.pid) as s:
        out, _ = p.communicate(timeout=120)
    return out.strip(), time.monotonic() - t, s.result()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--extra", default="", help="more whisper-cli flags, e.g. '-ac 512 -bs 1 -bo 1'")
    ap.add_argument("--tag", default="", help="suffix for the results file name")
    ap.add_argument("--build", default="cpu", choices=list(BUILDS))
    a = ap.parse_args()
    global CLI
    CLI = BUILDS[a.build]
    model = a.model if os.path.isabs(a.model) else os.path.join(HOME, "models", a.model)
    data = json.load(open(os.path.join(ROOT, "bench", "utterances.json")))
    refs = {u["id"]: u["text"] for u in data["utterances"] + data["stt_only"]}
    before, rows = measure.load_snapshot(), []
    for uid, ref in refs.items():
        wav = os.path.join(ROOT, "bench", "wavs", f"{uid:03d}.wav")
        if not os.path.exists(wav):
            continue
        if wav_seconds(wav) < 0.5:               # empty/cut-off recording: report it, do not score it
            print(f"skipping {uid:03d}.wav (under 0.5 s): record it again")
            continue
        secs, mems, text = [], [], ""
        for _ in range(a.runs):
            text, s, mem = transcribe(model, wav, a.threads, a.extra.split())
            secs.append(s)
            mems.append(mem)
        dur = wav_seconds(wav)
        med = measure.median_spread(secs)[0]
        rows.append({"id": uid, "ref": ref, "hyp": text, "wer": wer(ref, text), "audio_s": round(dur, 2),
                     "median_s": round(med, 2), "rtf": round(med / dur, 2), "peak_pss_mb": max(m["peak_pss_mb"] for m in mems),
                     "peak_vram_mb": max(m["peak_vram_delta_mb"] for m in mems)})
    if not rows:
        sys.exit("no WAV files found in bench/wavs/ (record them first: bench/record.sh)")
    avg_wer = 100 * sum(r["wer"] for r in rows) / len(rows)
    lat = measure.median_spread([r["median_s"] for r in rows])
    res = {"model": os.path.basename(model), "build": a.build, "extra": a.extra, "threads": a.threads, "n": len(rows), "avg_wer_pct": round(avg_wer, 1), "latency_s": lat,
           "peak_pss_mb": max(r["peak_pss_mb"] for r in rows),
           "peak_vram_mb": max(r["peak_vram_mb"] for r in rows), "load_before": before, "rows": rows}
    out = os.path.join(ROOT, "bench", "results", f"stt-{os.path.splitext(res['model'])[0]}{a.tag}.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump(res, open(out, "w"), indent=1)
    print(f"{res['model']}: {len(rows)} clips, WER {avg_wer:.1f}%, latency median {lat[0]:.2f}s "
          f"(min {lat[1]:.2f}, max {lat[2]:.2f}), peak PSS {res['peak_pss_mb']} MB, VRAM {res['peak_vram_mb']} MB, swapping-before={before['swapping']}")
    for r in sorted(rows, key=lambda r: -r["wer"])[:5]:
        print(f"  worst: wer {r['wer']:.2f}  ref={r['ref']!r}  heard={r['hyp']!r}")
    print("saved", out)


if __name__ == "__main__":
    main()
