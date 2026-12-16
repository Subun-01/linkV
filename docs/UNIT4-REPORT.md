# Unit 4 report: microphone, end of speech, whisper, hotkey

Measured 2026-12-16 on the owner's PC (built-in digital microphone, input gain at maximum).

## The chain
```
Ctrl+Alt+Space (GNOME) -> linkv ask -> daemon "ask"
  pw-record --raw -  ->  30 ms frames  ->  Endpointer  ->  WAV in memory  ->  whisper-cli -f - -otxt -of -
  -> text -> router -> policy gate -> action -> notify-send --transient
```
Audio exists only as a Python `bytes` object and inside two pipes: no file, not even in the
RAM-backed runtime folder. The transcript goes back only to `linkv ask --why`; it is never logged
and never shown in a notification. The log has times, loudness numbers and tool names only.

## How the hotkey behaves (option B, chosen by the owner after the live test)
| You press when... | It does |
|---|---|
| idle | listen; the LLM starts loading at the same time |
| listening | stop listening now; what was recorded goes to whisper (after the first 600 ms) |
| a risky action waits, 1 to 8 s after the question | confirm it |
| a risky action waits, less than 1 s after the question | ignore, "Too soon. Press again to confirm." |
| busy (whisper, LLM, action) | ignore, "Still working on the last one..." |

Stopping by itself after 0.8 s of silence is a bonus; pressing again always works.

## What the live tests taught (and changed)
| Finding (measured) | Change |
|---|---|
| The live room is 1200-1500 RMS (about 2000 while the GPU loads the LLM); the Unit 1 recordings had about 2. Speech peaks 4000-17000. | Loudness alone cannot reliably find the end of speech here: the second press is the main way to finish (option B). |
| The mic's first 300 ms are a ramp: 2, 4, 3, 17, 97, 395, 2093... | Frames 1-10 ignored, frames 11-20 measure the room (median, capped at 2500). |
| "Quietest frame so far" saw the ramp, called the room silent. | Replaced by the median measurement above (a test fails if the minimum comes back). |
| Settings tried on the 60 Unit 1 clips mixed with 12 s of the real room noise recorded during an LLM load | speech >= 2x room, silence < 1.5x room for 0.8 s: 48/60 stop by themselves, median 0.66 s after the last word, 3 cut a faint last syllable, 0 false starts on noise only. The quiet clips: 60/60, WER 20.4% (Unit 1: 20.0%). |
| A press while busy was silently ignored, so the next press started a recording instead of stopping one. | Every press is logged with its effect; busy presses are announced. |
| A confirm press came in the same second as the question. | A press must come 1 s after the question to confirm. |

## whisper initial prompt (after "volume down" was heard as "up" live)
whisper reads a short text first (`--prompt`): linkV's command words, written once from the tool
list, not tuned on the test clips. Unit 1 clips; rules = the rules tier on whisper's text:

| Condition | Prompt | WER | Rules right | Rules WRONG |
|---|---|---|---|---|
| quiet | no | 20.0% | 25/33 | 0 |
| quiet | yes | 16.2% | 28/33 | 0 |
| real room noise | no | 34.4% | 18/33 | 0 |
| real room noise | yes | 25.3% | 25/33 | 0 |

On noise alone (4 pieces of 3 s) whisper wrote nonsense with ("Go on the 59.", "1.59, open it.")
and without ("$1.59") the prompt; never a command. Caveat: same clips as the Unit 1 benchmark,
not yet verified on new audio or live.

## Live results (dry-run, owner's voice, after the changes)
| Said | Recorded, ended by | Result | End of speech -> action |
|---|---|---|---|
| "turn the volume down" | 4.6 s, silence | volume **up** (see caveats) | about 1.5 s |
| "what's the battery level" | 7.8 s, silence | system_status, rules | about 1.5 s |
| "shut down the computer" | 4.7 s, silence | LLM -> poweroff -> confirm question -> press -> dry-run | about 2 s |
| "shut down the computer" | 4.1 s, silence | same, confirmed 2 s after the question | about 2 s |

whisper: 0.63-0.70 s per sentence. LLM (warmed while you talk): 0.27-0.44 s. Rules: under 3 ms.
GPU memory: 1419 MiB while the LLM is loaded, 11 MiB after the daemon stops.

## Caveats (not verified)
- One "volume down" ran as volume up: the owner said "down", so whisper misheard it in the room
  noise (the Unit 1 quiet clips never confused up/down). The whisper prompt was added after this;
  it is measured offline only, not live.
- The 1 s confirmation guard was added after the last live round: tested with a fake clock and by
  hand mutations, not yet pressed live.
- Earlier rounds lost 7 presses with no voice in the audio, most likely presses while busy (they
  left no trace then; now they are logged and announced).
- Noise-only false-start check used only 2 noise windows.

## Tests
- test_audio.py: endpointer frame-exact boundaries (ramp, room median, cap, thresholds, pause,
  cap at 8 s), FAKE pw-record (real pipes, real time), FAKE whisper, mic dies / hangs (watchdog) /
  missing, no file written, timing log without words, and one opt-in test that plays YOUR recording
  through the real whisper on the GPU ("make it louder": passed).
- test_daemon.py: the hotkey state machine (listen, stop, busy announced, confirm only after 1 s,
  expired confirm listens again, deadline exact), every press logged, heard text private,
  end-to-end through the real audio code with the fakes.
- test_hotkey.py: a FAKE gsettings; conflicts, idempotence, your other shortcuts untouched, read-back.
- Hand mutations of the state machine: 8/8 killed (one needed a stronger test first).

## Mutation testing (`mutmut run "linkv.audio*"`, memory-capped)
First runs found 94 survivors; the real gaps got tests: `listen()` did not pass the second press
on to `record()` (no test noticed), "loud frames in a row", the exact ramp boundary, whisper's
LD_LIBRARY_PATH, invalid UTF-8, exact argv and error messages, all-capitals text, watchdog timing.
The never-reachable "nothing at the 8 s cap" branch was removed.

Final: **322 of 346 caught** (317 killed, 4 timeouts, 1 killed by the memory cap). The 24 survivors
are all equivalent or log-only: `>`/`>=` at 5 s, 0.8 s and 8 s (never a whole number of 30 ms
frames, so both pick the same frame), `None`/`False`, `"UTF-8"`/`"utf-8"`, only `"done"` is ever
checked as a result, `flush` options, the percentile index in the diagnostic line, x1001 ms, and
stdin/stderr to /dev/null for pw-record (hygiene, nothing a test can observe).

mutmut safety: a mutant grew to 702 MB and the kernel then also killed mutmut itself.
`tests/conftest.py` now makes each mutant's process volunteer as the OOM victim
(oom_score_adj 1000, no root); mutmut's own process keeps its normal score (checked live).
