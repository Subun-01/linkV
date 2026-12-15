"""Print a per-category accuracy table from bench/results/llm-*.json (grammar mode = how we'd really run)."""
import glob
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CATS = ["volume", "media", "lock", "power", "macro", "status", "chat", "confusable", "injection"]


def main():
    print(f"{'model':28}" + "".join(f"{c[:6]:>7}" for c in CATS) + "   ALL  args  ms   VRAM  swapIO")
    for f in sorted(glob.glob(os.path.join(ROOT, "bench", "results", "llm-*-vulkan.json"))):
        r = json.load(open(f))
        rows = r["results"]["grammar"]
        cells = []
        for c in CATS:
            sel = [x for x in rows if x["category"] == c]
            cells.append(f"{100 * sum(x['tool_ok'] for x in sel) / len(sel):6.0f}%")
        lat = sorted(x["latency_s"] for x in rows)[len(rows) // 2]
        print(f"{r['model'][:27]:28}" + "".join(cells) +
              f" {100 * sum(x['tool_ok'] for x in rows) / len(rows):4.0f}% {100 * sum(x['args_ok'] for x in rows) / len(rows):4.0f}%"
              f" {lat * 1000:4.0f} {r['memory']['peak_vram_delta_mb']:5d} {r['memory']['swap_io_pages']:7d}")


if __name__ == "__main__":
    main()
