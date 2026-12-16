# linkV

A local, free, lightweight voice assistant for an Ubuntu PC. It sits next to
[linkONE](../linkONE) (the phone remote control) and depends on it in one direction only:
linkV may read linkONE's status; linkONE never knows linkV exists and is never modified.

**Status: Unit 4** (tools, policy gate, daemon, router with rules + local LLM, microphone +
whisper speech recognition, Ctrl+Alt+Space hotkey). Feedback is a desktop notification; speech
output comes in Unit 5.
Plan: `docs/DESIGN.md`. Benchmarks: `docs/UNIT1-REPORT.md`.
Link to linkONE: `docs/LINKONE-INTEGRATION.md`.

## Try it

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
linkv doctor            # checks Python, runtime dir, and the linkONE link
linkv doctor --json
pytest                  # all tests (fake linkONE, fake runner: nothing real happens)
# mutation tests (gate, router); then: mutmut results
# ALWAYS in a memory-capped scope: some mutants loop forever and eat RAM (this OOM-killed VS Code once)
systemd-run --user --scope -p MemoryMax=800M -p MemorySwapMax=0 -p OOMPolicy=continue nice mutmut run --max-children 2 "linkv.policy*"
```

Daemon and tools (Unit 2):

```bash
linkv daemon                         # in its own terminal; DRY-RUN: prints what it would do
linkv daemon --live                  # really acts (power tools stay dry-run until Unit 6)
linkv call volume action=down        # or: up | set value=30 | mute
linkv call media action=play_pause   # next | previous
linkv call lock
linkv call system_status what=ram    # cpu | temp | gpu | disk | battery
linkv call linkone_status            # linkone_devices
linkv call macro name=terminal       # from ~/.config/linkv/macros.toml
linkv call poweroff                  # waits: run `linkv confirm` within 8 s, or `linkv cancel`
linkv say "turn the volume down"     # plain English: rules first, then the local LLM (Qwen on the GPU)
linkv say --why "what is a mutex"    # also shows which tier understood it and how long it took
```

`linkv say` starts the LLM worker on first use (a few seconds), and the daemon stops it after 90 s
without questions, which frees the GPU memory. Results: `docs/UNIT3-REPORT.md`.

Voice (Unit 4):

```bash
linkv hotkey install                 # GNOME shortcut Ctrl+Alt+Space -> `linkv ask` (remove: linkv hotkey remove)
linkv ask --why                      # same as the hotkey, from a terminal; --why shows what was heard
```

Press the hotkey, wait for "Listening...", speak, press again when you finish (it often stops by
itself after 0.8 s of silence; 8 s at most). A risky action such as power off asks a question:
press again 1 to 8 s later to CONFIRM it. Presses while it is busy are ignored, and it says so.
Audio is never written to a file and the transcript is never logged (`docs/UNIT4-REPORT.md`).

Every call passes the policy gate (`linkv/policy.py`): whitelist, argument schema, rate limit,
and the risk rule (power and risky macros wait for `linkv confirm`). Macro file example
(mode 0600; any bad entry disables the whole file):

```toml
[macro.terminal]
argv = ["gnome-terminal"]      # a list, never a shell string
risk = "safe"                  # default "confirm"
```

`linkv doctor` exits 0 when linkONE is missing or old (linkV works without it); 1 only for real
problems (old Python, no login session).

## Files

```
linkv/__init__.py    version + which linkONE contract we assume
linkv/linkone.py     the ONLY code that talks to linkONE (control socket client + check)
linkv/tools.py       the whitelist: each tool's args, risk, and the exact command it runs
linkv/policy.py      the gate: decides whether a proposed action may run
linkv/daemon.py      `linkv daemon`: Unix socket server that owns the gate
linkv/router.py      sentence -> tool call: rules first, then the LLM with a JSON grammar
linkv/worker.py      starts/stops llama-server (Qwen) on a Unix socket, memory-capped, idle exit
linkv/audio.py       microphone (pw-record) -> end of speech -> whisper-cli, all through pipes
linkv/hotkey.py      adds/removes ONLY our GNOME custom shortcut (gsettings, fixed argv)
linkv/cli.py         doctor | version | daemon | call | say | ask | confirm | cancel | hotkey
tests/               test_linkv, test_policy, test_tools, test_daemon, test_router, test_worker,
                     test_audio, test_hotkey, test_bench
                     FAKES: fake_llama.py, fake_pwrecord.py, fake_whisper.py (no model, no mic)
bench/               Unit 1 benchmark harness
docs/                DESIGN.md (plan), LINKONE-INTEGRATION.md (the contract)
```

New files get added unit by unit, only when a unit needs them.

Licence: not chosen yet (decide before publishing).
