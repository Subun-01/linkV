"""Honest memory numbers for the benchmarks (RAM, swap, VRAM). Linux only, stdlib only.

Why these numbers (see the Unit 1 plan):
  * PSS (proportional set size) counts shared pages fairly, RSS over-counts them. mmap'd model
    weights show up in both, so we ALSO record how much MemAvailable dropped.
  * VRAM comes from nvidia-smi: total used now minus total used before we started.
  * The PC is already under memory pressure (browsers, VS Code), so every run records a
    `load` snapshot and flags runs that happened while the system was swapping.
"""
import os
import subprocess
import threading
import time


def meminfo_mb():
    """/proc/meminfo as {name: MB}."""
    out = {}
    with open("/proc/meminfo") as f:
        for line in f:
            name, rest = line.split(":")
            out[name] = int(rest.split()[0]) / 1024
    return out


def vram_used_mb():
    """Total VRAM in use on GPU 0 (all processes, incl. the desktop). None if nvidia-smi fails."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=5)
        return float(r.stdout.split()[0])
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def children(pid):
    """pid plus all its descendants (read from /proc/<pid>/task/*/children)."""
    found, todo = [], [pid]
    while todo:
        p = todo.pop()
        found.append(p)
        try:
            for tid in os.listdir(f"/proc/{p}/task"):
                with open(f"/proc/{p}/task/{tid}/children") as f:
                    todo += [int(x) for x in f.read().split()]
        except OSError:
            pass                      # process already gone
    return found


def pss_mb(pid):
    """Proportional set size of pid and its children, in MB."""
    total = 0
    for p in children(pid):
        try:
            with open(f"/proc/{p}/smaps_rollup") as f:
                for line in f:
                    if line.startswith("Pss:"):
                        total += int(line.split()[1])
        except OSError:
            pass
    return total / 1024


def swap_io_pages():
    """Pages swapped in + out since boot. The DIFFERENCE during a run = real swap pressure.
    (Old pages sitting in swap are harmless; they just show as 'swap used'.)"""
    n = 0
    with open("/proc/vmstat") as f:
        for line in f:
            if line.startswith(("pswpin ", "pswpout ")):
                n += int(line.split()[1])
    return n


def load_snapshot():
    """How busy the PC is right now. `swapping` = RAM nearly gone (< 800 MB available)."""
    m = meminfo_mb()
    swap_used = m["SwapTotal"] - m["SwapFree"]
    return {"mem_available_mb": round(m["MemAvailable"]), "swap_used_mb": round(swap_used),
            "vram_used_mb": vram_used_mb(), "load1": os.getloadavg()[0],
            "swapping": m["MemAvailable"] < 800}


class Sampler:
    """Watches a process (and children) every 100 ms in a thread; keeps the peaks.

        with Sampler(pid) as s:  ... work ...
        s.peak_pss_mb, s.peak_vram_delta_mb, s.min_available_mb
    """

    def __init__(self, pid, every=0.1):
        self.pid, self.every = pid, every
        self.peak_pss_mb = 0.0
        self.peak_vram_delta_mb = 0.0
        self.min_available_mb = None
        self._vram0 = vram_used_mb()
        self._avail0 = meminfo_mb()["MemAvailable"]
        self._swap0 = swap_io_pages()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.is_set():
            self.sample()
            self._stop.wait(self.every)

    def sample(self):
        self.peak_pss_mb = max(self.peak_pss_mb, pss_mb(self.pid))
        v = vram_used_mb()
        if v is not None and self._vram0 is not None:
            self.peak_vram_delta_mb = max(self.peak_vram_delta_mb, v - self._vram0)
        a = meminfo_mb()["MemAvailable"]
        self.min_available_mb = a if self.min_available_mb is None else min(self.min_available_mb, a)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()
        self.sample()                 # one last look

    def result(self):
        """Numbers for the results JSON. ram_drop_mb = how much MemAvailable fell (includes page cache)."""
        return {"peak_pss_mb": round(self.peak_pss_mb), "peak_vram_delta_mb": round(self.peak_vram_delta_mb),
                "ram_drop_mb": round(self._avail0 - (self.min_available_mb or self._avail0)),
                "swap_io_pages": swap_io_pages() - self._swap0}   # > 0 means the system swapped during the run


def top_processes(n=8):
    """Biggest memory users right now: [(MB, name)]. Context for 'why was available RAM low'."""
    out = subprocess.run(["ps", "-eo", "rss,comm", "--sort=-rss"], capture_output=True, text=True).stdout
    rows = []
    for line in out.splitlines()[1 : n + 1]:
        rss, name = line.split(None, 1)
        rows.append((round(int(rss) / 1024), name.strip()))
    return rows


def median_spread(values):
    """(median, min, max). We report all three: a single run proves nothing."""
    v = sorted(values)
    mid = len(v) // 2
    med = v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2
    return med, v[0], v[-1]


if __name__ == "__main__":     # quick look: python bench/measure.py
    print(load_snapshot())
    print(top_processes())
