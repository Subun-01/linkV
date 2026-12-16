# Unit 5 report: speech output, earcons, spoken confirmation

Built 2026-12-16 while the owner was away: everything below ran on the owner's PC, but **nobody
listened**. Whether the voice and beeps are loud and clear enough is NOT verified yet.

## The chain
```
reply text -> speakable() -> stdin of Piper (own venv, CPU) -> raw 16-bit audio on a pipe -> pw-play
```
- **Piper is a separate program.** piper1-gpl is GPL-3.0 and needs onnxruntime and numpy (about
  200 MB of wheels). It lives in its own venv, `~/.local/share/linkv/piper-venv`, installed from
  `models/piper-requirements.txt` with `pip --require-hashes` (every wheel pinned by SHA-256,
  checked against PyPI). linkV never imports it, so linkV's own licence stays the owner's choice
  (talking to a GPL program through a pipe is the usual "separate program" line; not legal advice).
- **Text on stdin, never on the command line:** a reply that starts with `-` cannot become an option.
- **`--output-raw`:** without an output option Piper writes `output.wav` into the current folder.
  With it, audio exists only in pipes (a test checks that no file appears).
- **One line in, one utterance out:** `speakable()` makes the reply a single line, removes control
  characters, turns `[dry-run] ` into "Dry run. " and cuts at 300 characters on a word.
- **Voice:** `en_US-joe-medium` (22050 Hz; dataset CC0 per its MODEL_CARD), pinned in
  `models/MANIFEST.toml`.
- **Beeps are made in code** (`tts.tone`: sine notes with 5 ms fades, 30% volume): no sound files,
  no licence question.

## What you hear (only `linkv ask`, the hotkey: voice in -> voice out)
| Moment | Sound |
|---|---|
| press, idle | rising beep (660 -> 880 Hz). Recording starts only AFTER it ended: the mic must not hear it |
| the recording is kept | falling beep (880 -> 660 Hz) at once, before whisper runs: "got it" |
| the answer | the reply, spoken (and shown as a notification, as before) |
| nothing heard / mic problem | "I didn't catch that." / the problem, spoken |
| a risky action | "Power off? Press the key again to confirm." (Suspend, Restart, Run NAME) |
| press 1-8 s after the question | the question stops at once, the result is spoken |
| no press within 8 s | "Cancelled." (silent if you are already talking again: never into the mic) |
| press while busy | a low beep (330 Hz) |
| press less than 1 s after the question | nothing: the question keeps playing (notification says "Too soon") |
| press while it is talking | it stops talking and listens (barge-in) |

Typed commands (`linkv say`, `linkv call`) never speak: you asked in a terminal, the answer is there.
`linkv daemon --quiet` turns all sound off (notifications stay). `linkv speak "text"` checks the
voice and speakers without the daemon.

If Piper or pw-play is missing, linkV still works, silently, and logs ONE line:
"speech output unavailable: ...". Piper's and pw-play's own output goes to /dev/null: Piper's log
could contain the text, and linkV's log never may (a test checks it).

## Measurements (owner's PC, nobody listening)
| What | Result |
|---|---|
| Piper, one sentence, model load included (CPU) | 0.53-0.64 s, 178-226 MB peak RAM, then exits |
| Audio produced | 1.16 s / 2.67 s / 4.18 s for a short / medium / long reply |
| `linkv speak "This is a linkV speech test."` (real Piper -> real pw-play) | exit 0, 2.9 s in total, no leftover process, no file |
| Default sink volume | 0.49 (not changed) |

Latency budget from the end of your sentence (sum of parts measured separately, not one live run):
falling beep at once; whisper 0.63-0.70 s; rules under 3 ms or LLM 0.27-0.44 s (warm); Piper about
0.6 s until the voice starts. So about 1.3-1.8 s until you hear the answer.

## Decisions
- **No 5 s countdown after confirming** (DESIGN listed it as optional): the spoken question plus
  the physical second press within 8 s is already the human in the loop, and a countdown adds a
  third step to every power action. Easy to add later if you miss it.
- **The "too soon" press does not cut the question:** it is usually a late "stop listening" press,
  and you still need to hear what is being asked.
- **The timeout is announced only for questions asked by voice**, by a timer in the daemon (the gate
  itself still just forgets the action, as before).
- **Speech runs on the CPU:** Piper medium voices are fast enough; the GPU stays for whisper and the LLM.

## Tests
- `test_tts.py` (24): FAKE Piper and FAKE pw-play (real pipes, real processes): text on stdin, all
  audio arrives at the right rate, no file, stop cuts a long reply at once, a new sound cuts the old,
  beep wait (and a stuck sound server cannot hang it: 2 s limit), missing programs logged once,
  Piper dying is harmless, their chatter never reaches our output, `speakable` edge cases, exact
  fades and pitch of the beeps, exact argv, `linkv speak`. Opt-in: the REAL Piper into the FAKE
  pw-play (about a second of audio, no output.wav).
- `test_daemon.py` (+12): the order of sounds, no "got it" beep when nothing was heard, spoken
  errors, busy beep, the spoken question and that the confirm press cuts it, "too soon" does not,
  timeout announced, not announced after a confirm, silent while you talk, typed commands silent,
  question wording. Opt-in: the whole chain with FAKE mic and whisper, REAL Piper, FAKE pw-play.
- `test_audio.py` (+1): the "got it" call comes before whisper runs, and not at all for silence.
- Hand mutations of the new daemon and audio code: 13/13 killed.

## Mutation testing (`mutmut run "linkv.tts*"`, memory-capped)
First run: 123 of 172 killed. Real gaps that got tests: the exact cut at 300 characters, the fade
shape and pitch, the sample rate given to pw-play, the 2 s beep wait limit, chatter on
stdout/stderr, a beep-only failure being logged. `start_new_session=True` was removed instead of
tested (not needed: systemd and `stop()` already clean up).

Final: **156 of 162 killed**. The 5 survivors are equivalent: `\x1F` vs `\x1f`, 32768 vs 32767
(same integers after rounding), fade `max(2, ...)` (the fade is 110 samples anyway), `None` vs
`False`, and `wait=True` in the silent no-op speaker. 1 has no test (the no-op `Silent.playing`).

Full suite: 407 passed + opt-in real tests (whisper on GPU, LLM worker, Piper, the whole chain) passed;
GPU memory back to 11 MiB afterwards.

## To verify when you are back
1. `linkv speak "hello"`: is the voice clear and loud enough? (`wpctl set-volume @DEFAULT_SINK@ 0.6`)
2. Restart the daemon, press Ctrl+Alt+Space: rising beep, speak, falling beep, spoken answer.
3. Press while it is talking: it should stop and listen.
4. "shut down the computer" (dry-run): the spoken question, then press 1-8 s later; and once
   without pressing: "Cancelled." after 8 s.
5. Does the mic pick up the end of the rising beep? The first 600 ms of every recording are not
   used to detect speech, which should cover it.
