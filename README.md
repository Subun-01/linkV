# linkV

A local, free, lightweight voice assistant for an Ubuntu PC. It sits next to
[linkONE](../linkONE) (the phone remote control) and depends on it in one direction only:
linkV may read linkONE's status; linkONE never knows linkV exists and is never modified.

**Status: Unit 6, the MVP** (v0.6.0): press Ctrl+Alt+Space, speak, press again; it acts and
answers out loud. Rules + a local LLM understand you; a policy gate decides; power actions need a
second key press. Runs as a hardened systemd user service, installed without root.
Plan: `docs/DESIGN.md`. Threat model: `docs/THREAT-MODEL.md`. Reports: `docs/UNITn-REPORT.md`.
Link to linkONE: `docs/LINKONE-INTEGRATION.md`.

## Install (Ubuntu, GNOME on Wayland, NVIDIA GPU)

```bash
./install.sh            # user space, safe to run again; ends with `linkv doctor`
./uninstall.sh          # service + hotkey out; add --purge to delete the ~2.5 GB of models
```

It never runs sudo. If something is missing it prints the one `sudo apt install ...` line and
stops. Then: Ctrl+Alt+Space, wait for the rising beep, speak, press again (or pause). Power off,
suspend and restart ask out loud; press again 1-8 s later to confirm.

```bash
systemctl --user status linkv        # the service (starts with your desktop session)
journalctl --user -u linkv -f        # its log: times, tools, results; never what you said
linkv doctor                         # what is installed and working
linkv fetch --check                  # verify every download against its SHA-256
```

To run a development daemon in a terminal instead: `systemctl --user stop linkv`, then `linkv daemon`.

## Develop

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
linkv doctor --json
pytest                  # all tests: fakes everywhere, a guard refuses real power/lock commands
LINKV_GPU_TESTS=1 pytest -k real    # opt-in: the real whisper, LLM and Piper (no mic, no sound)
# mutation tests (gate, router); then: mutmut results
# ALWAYS in a memory-capped scope: some mutants loop forever and eat RAM (this OOM-killed VS Code once)
systemd-run --user --scope --unit=linkv-mutmut -p MemoryMax=800M -p MemorySwapMax=0 -p OOMPolicy=continue nice mutmut run --max-children 2 "linkv.policy*"
systemctl --user stop linkv-mutmut.scope    # afterwards: ends helpers that a broken mutant left running
```

Daemon and tools (Unit 2):

```bash
linkv daemon                         # in its own terminal; DRY-RUN: prints what it would do
linkv daemon --live                  # really acts (power too, after the confirmation)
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

Speech output (Unit 5): a rising beep means "speak now", a falling beep "got it", then the answer
is spoken. A risky action is asked out loud ("Power off? Press the key again to confirm.") and
says "Cancelled." if you do not press within 8 s. Press while it talks to cut it short.

```bash
python3 -m venv ~/.local/share/linkv/piper-venv     # Piper: separate program, own venv (GPL-3.0)
~/.local/share/linkv/piper-venv/bin/pip install --require-hashes --only-binary=:all: -r models/piper-requirements.txt
# voice files (en_US-joe-medium .onnx + .onnx.json) -> ~/.local/share/linkv/models/, sha256 in models/MANIFEST.toml
linkv speak "hello"                  # checks the voice and the speakers, no daemon needed
linkv daemon --quiet                 # no speech, no beeps (notifications only)
```
Details: `docs/UNIT5-REPORT.md`.

Every call passes the policy gate (`linkv/policy.py`): whitelist, argument schema, rate limit,
and the risk rule (power and risky macros wait for `linkv confirm`). Macro file example
(mode 0600; any bad entry disables the whole file):

```toml
[macro.terminal]
argv = ["gnome-terminal"]      # a list, never a shell string
risk = "safe"                  # default "confirm"
```

`linkv doctor` exits 0 when linkONE is missing or old (linkV works without it); 1 only when
linkV cannot work (old Python, no login session, no PipeWire tools, no speech recognition).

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
linkv/tts.py         speech out: text -> Piper -> pw-play through pipes; beeps made in code
linkv/fetch.py       downloads from models/MANIFEST.toml, SHA-256 checked, safe unpacking
linkv/cli.py         doctor | version | daemon | call | say | ask | confirm | cancel | hotkey | speak | fetch
tests/               test_linkv, test_policy, test_tools, test_daemon, test_router, test_worker,
                     test_audio, test_hotkey, test_tts, test_fetch, test_service, test_install,
                     test_e2e (real daemon process, fake programs), test_soak, test_bench
                     FAKES: fake_llama.py, fake_pwrecord.py, fake_whisper.py, fake_piper.py,
                     fake_pwplay.py, fakebin/ (no model, no mic, no sound, no power)
                     conftest.py: refuses real power/lock commands; mutmut OOM safety
systemd/linkv.service  the user service (hardening; install.sh fills in the path)
install.sh, uninstall.sh
bench/               Unit 1 benchmark harness
docs/                DESIGN.md (plan), LINKONE-INTEGRATION.md (the contract), UNITn-REPORT.md
models/              MANIFEST.toml (every download pinned by sha256), piper-requirements.txt
```

New files get added unit by unit, only when a unit needs them.

Licence: not chosen yet (decide before publishing).
