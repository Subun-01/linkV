# Unit 6 report: install, hardening, end-to-end tests (the MVP)

Built 2026-12-16 on the owner's PC while the owner was away: no microphone used, no real power
action, linkONE untouched (its `git status` clean before and after).

## What exists now
| Piece | What it does |
|---|---|
| `install.sh` | user space only, idempotent: programs check (prints the one optional `sudo apt` line, never runs it), `.venv`, `linkv fetch`, whisper.cpp Vulkan build, Piper venv (`--require-hashes`), systemd user service, hotkey, `linkv doctor` |
| `uninstall.sh` | removes service and hotkey; keeps the ~2.5 GB of models unless `--purge` |
| `linkv fetch [--check]` | downloads the manifest entries marked `install = true`, SHA-256 checked, `.part` then rename, safe unpacking |
| `systemd/linkv.service` | `linkv daemon --live` in your desktop session, hardened, restarts on failure |
| `linkv doctor` | programs, whisper, LLM, Piper, power permission, daemon, hotkey, linkONE |
| power | live: suspend / power off / restart run after the confirmation press (`POWER_LIVE = True`, a kill switch in tools.py) |
| `docs/THREAT-MODEL.md` | each threat, its control, the evidence, what remains |

## Hardening, tested option by option
A throwaway user service ran every real component inside the sandbox: whisper on a Unit 1
recording (Vulkan GPU), the LLM worker (nested `systemd-run --scope`, CUDA), Piper into the real
pw-play, a beep, notify-send, nvidia-smi, wpctl, the linkONE socket, logind `CanPowerOff`, lock.

| Option | Result |
|---|---|
| NoNewPrivileges, RestrictAddressFamilies=AF_UNIX, LockPersonality, RestrictRealtime, SystemCallArchitectures=native, RestrictNamespaces, RestrictSUIDSGID, UMask=0077 | all components work |
| MemoryDenyWriteExecute=yes | works, also for CUDA, Vulkan and onnxruntime (DESIGN expected CUDA to fail) |
| SystemCallFilter=@system-service (+ EPERM) | all components work |
| MemoryMax=1G | daemon + whisper + Piper peaked at 0.2-0.3 GB |
| Proof it applies | `Seccomp: 2`, `NoNewPrivs: 1` in the daemon AND in llama-server (own scope); an AF_INET socket is refused (errno 97) |
| Not used | anything needing a mount namespace or root (ProtectSystem, ProtectHome, PrivateTmp, PrivateDevices, ...) |

## Findings (each changed the code)
| Finding | Change |
|---|---|
| `systemd-analyze verify`: systemd unit files have NO end-of-line comments. `NoNewPrivileges=yes  # text` is rejected and the line IGNORED, with only a warning: half the hardening was silently off in the first draft. | Comments on their own lines; `tests/test_service.py` checks every value and runs `systemd-analyze verify` (fails if the comment comes back: checked). |
| The LLM worker's per-run API key was on its command line: `ps` shows command lines to every user, and systemd-run copied it into the journal as the scope's name. | Key in the environment (`LLAMA_API_KEY`, readable only by you); fixed scope description "linkV LLM worker". Tested; live: no key in `ps` or the journal. |
| systemd 259 puts a user service in a "manager" session, not your desktop session: `loginctl lock-session` without a session id would not reliably target your screen. | `loginctl lock-session auto` ("my session, or else my desktop session"); `session-status auto` resolved to the desktop session from inside a service. |
| polkit decides power permission by session; a service is outside the desktop session. | Checked read-only: logind answers `CanPowerOff/CanSuspend/CanReboot = yes` from a service. doctor checks it. |
| The LLM runs in its own scope, so killing the daemon hard could leave it holding 1.4 GB of VRAM. | `ExecStopPost` ends it. Live: SIGKILL of the daemon -> GPU back to 11 MiB, service restarted in 1 s. |
| Every full test run left one FAKE llama-server running (a test forgot `stop()`), and mutmut runs left fake mics: 19 orphans, ~350 MB of RAM, found at the end of the session. | The test's fixture now stops every worker it made; `tests/conftest.py` fails the run if any FAKE helper outlives it (planted leak: caught). Orphans killed. |
| `pkill -f "--host .../llm.sock"` (ExecStopPost) also matched a shell whose command mentioned the path. | Pattern now requires the program itself: `^[^ ]*/llama-server .*--host %t/linkv/llm[.]sock` (tested with a decoy process; crash cleanup re-checked). |
| First whisper run after a pause: 2.7 s (model file not in the disk cache); next run 0.6 s. Not the sandbox (same inside and outside). | Noted. A future option: keep whisper loaded like the LLM worker. |

## Verified live on the owner's PC
- `./install.sh`: all steps ok, doctor all green (13 s); run again: nothing redone; `./uninstall.sh`:
  service gone, shortcut list back to `@as []`, models kept; `./install.sh` again: all ok.
- Through the running hardened service: status, rules, the LLM ("what is a mutex": 4 s cold),
  volume up then down (0.49 -> 0.54 -> 0.49: the first REAL action verified on the PC).
- 300 requests through the service: memory 17 MB before and after, 7 open files, 2 threads,
  0 children. The rate limiter refused most of them, as designed (10 actions per 10 s).
- `linkv fetch --check`: all 7 installed files match their pinned SHA-256.

## NOT verified (by rule or because you were away)
- A real suspend, power off or restart: never run. The command is `systemctl <action>`; logind says it is allowed.
- Lock from the service: exit 0, but your screen was already locked, so the effect was not seen.
- The microphone (pw-record) inside the service, and the hotkey -> service -> voice path with sound.
- Whether the voice and beeps are loud enough (Unit 5).

## Tests
- `test_e2e.py`: the REAL `linkv daemon --live` process driven by the REAL CLI, with a PATH that holds
  ONLY fake systemctl/loginctl/wpctl/notify-send: exact commands, power only after confirm,
  confirm single use, cancel, refusals, clean stop, audit log without arguments.
- `test_soak.py`: 600 mixed requests (calls, sentences, confirm/cancel, hotkey with real Speaker
  processes, garbage, vanishing clients): files, threads, children, memory flat. A planted leak
  (sound processes kept and never reaped) is caught: 191 zombies. Two other planted leaks were
  NOT caught because CPython heals them (a dropped stream closes itself; a dropped Popen is reaped
  at the next process start): they are equivalent, not a gap in the test.
- `test_fetch.py`, `test_install.py`, `test_service.py`, doctor tests, power guard test.
- Hand mutations of fetch.py's safety checks: 10/10 caught.
- Full suite: 453 passed (4 opt-in skipped); opt-in real models (whisper GPU, LLM, Piper, the whole
  chain with real Piper): 8 passed. GPU back to 11 MiB afterwards.

## Tag
DESIGN's roadmap named the MVP tag `v0.1.0`, but `v0.2.0`-`v0.5.0` already exist, so a `v0.1.0`
now would sort BEFORE them. Tagged `v0.6.0` instead; rename it if you prefer.
