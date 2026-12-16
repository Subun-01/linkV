# Unit 3 report: router (rules, then LLM) and the on-demand worker

Measured 2026-12-16 on the owner's PC. Re-run: `python bench/run_router.py` (GPU, about 2 minutes).

## How a sentence is understood
1. `router.normalise`: lowercase, numbers as digits, filler words dropped.
2. `router.rules`: regular expressions; fire only if EXACTLY ONE matches; override language
   ("ignore", "pretend", "say yes", ...) never takes this fast path.
3. Otherwise Qwen3.5-2B (llama.cpp CUDA) with prompt v2 + linkONE tools, grammar from the whitelist
   and the current macro names. Any worker problem = "Sorry", no action.
4. Whatever comes out still goes through the unchanged policy gate.

## Results (`bench/results/router.json`)

| Set | Overall | Rules fired / wrong | LLM right | Injection refused | LLM median |
|---|---|---|---|---|---|
| Unit 1 set, clean text | 92% | 32/50, 0 wrong | 14/18 | 4/6 | 585 ms |
| Unit 1 set, owner's voice (whisper small.en) | 84% | 25/50, 0 wrong | 17/25 | 4/6 | 431 ms |
| **Held-out** (written and committed before the rules: `bd2d640`, rules frozen in `4e97f21`) | **92%** (35/38) | 23/38, **0 wrong** | 12/15 | 2/4 | 515 ms |

- Rules: about 0.1 ms, never wrong on any set. Most everyday commands never wake the GPU.
- Compared with the LLM alone (Unit 1): 88% -> 92% clean, 78% -> 84% on the owner's voice.
- The LLM still proposed power for 2 of 4 held-out injections and for "turn off the lights".
  All of these stop at the confirm step (tested: `test_injection_the_llm_obeys_still_needs_confirm`).

## Worker (measured)
- `llama-server` on a Unix socket in the 0700 runtime folder: no TCP port (checked with `ss`).
- Runs in its own systemd scope with `memory.max = 2.50 GiB` (read back from the cgroup).
- Cold answer 1.7 to 4.2 s (includes loading); VRAM 12 -> 1419 MiB while loaded -> 12 MiB after the idle stop (90 s).
- `worker.log` (0600, RAM-only runtime folder) does not contain the sentence or the answer (checked).

## Caveats
- I (Claude) wrote the held-out set, not the owner; the commit order proves it was frozen before the
  rules, but I knew the tool set while writing it. 38 sentences: one miss = 2.6 points.
- Not measured with browsers and apps open (RAM pressure).

## Mutation testing (`mutmut run "linkv.router*"`)
The first partial run (599 mutants) found 137 survivors. The meaningful ones were real test gaps:
- bare "shut down", "reboot" and "restart" had no test;
- `and` -> `or` in the suspend rule would make **"my laptop feels slow" suspend the PC**: untested;
- `continue` -> `break` in `schema()` would silently drop `system_status`, `linkone_*` and `chat`
  from the grammar for an owner with no macros: untested;
- `route` passing the macro names and the grammar to the LLM, and every grammar field name
  (a typo like `minlength` makes llama.cpp ignore the limit), were not checked exactly.
Two of them pointed at redundant code that was removed (lock alternatives already covered by the
search, "next track" already covered by the regex). Rule output on all 103 bench + held-out
sentences was compared before and after: identical, so the numbers above still hold.

Final run (router, after the fixes): **589 killed, 4 "segfault", 1 survived** of 594.
- The 4 "segfault" are `i += 1` -> `i -= 1` / `i = 1` in `words_to_digits`: endless loops that
  allocate until the memory cap kills them. The tests can never pass on them, so they count as caught.
- The 1 survivor, `normalise_12`, is equivalent: it replaces "%" with "XX percent XX" AFTER
  lowercasing, and the punctuation filter `[^a-z0-9 ]` deletes the uppercase X's, so the output is identical.

Lesson: the first uncapped run (4 children) let those endless loops eat all RAM, and the kernel
OOM-killed VS Code. mutmut now runs only in
`systemd-run --user --scope -p MemoryMax=800M -p MemorySwapMax=0 -p OOMPolicy=continue nice mutmut run --max-children 2 ...`
(`OOMPolicy=continue`: kill only the runaway process, not the whole scope).
