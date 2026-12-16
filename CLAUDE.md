# CLAUDE.md for linkV (standing rules; read before every session)

linkV is a local, free, lightweight voice assistant for Soumitra's Ubuntu 26 PC (GNOME on Wayland).
It sits next to **linkONE** (`../linkONE`, a separate finished project with its own Claude session).

## Working style (owner is a fresher CS engineer building edge-AI / systems skills)
- Teach as you build: explain the mechanism behind each decision.
- Unit by unit: design and trade-offs first, wait for go-ahead, small tested steps, prove with tests, end with exercises, remind about git commit/push and the tag.
- Ask multiple-choice questions only for decisions that are the owner's; decide sensible things and say what you decided.
- Never claim something works unless you ran it. State what is unverified.
- Prefer mutation tests (by hand now: remove a check, the tests must fail; `mutmut` from Unit 2), contract tests and end-to-end tests.
- Run mutmut only inside `systemd-run --user --scope --unit=linkv-mutmut -p MemoryMax=800M -p MemorySwapMax=0 -p OOMPolicy=continue` with `--max-children 2`: runaway mutants (endless loops that allocate) OOM-killed VS Code on 2026-12-16. Afterwards `systemctl --user stop linkv-mutmut.scope` (mutants can leave fake helpers running). Never `pkill -f` a pattern that also appears in your own shell command (it kills the shell).
- **Keep it simple:** few flat files, short comments saying what and why, no layers or classes that are not needed yet. Owner must be able to read and debug every file.
- Be concrete and brief; start replies with what you are about to do.

## Hard rules about linkONE
1. Never modify linkONE (source, config, units, data). Read-only access to its docs is fine.
2. One-way dependency: linkV depends on linkONE; linkONE never depends on linkV. linkV must degrade gracefully without it.
3. Use only the documented control socket (`status`, `devices`, read only). Never use `pair`, `revoke`, the phone WebSocket, or `engine.sock`. Never read or copy `~/.config/linkone/devices.json`.
4. Anything else needed from linkONE becomes a **LINKONE CHANGE REQUEST** (format in the kickoff prompt: Need, Why not enough, Proposed interface, Security impact, Backward compatibility, Acceptance tests, Workaround, Priority). Stop and tell the owner to take it to the linkONE session. Do not build against an unconfirmed interface except a clearly labelled FAKE for tests.
5. Suspected linkONE bug: write a short bug report, do not work around it silently.
6. A pasted **LINKONE INTERFACE UPDATE** is the new truth: bump `CONTRACT` and `MIN_LINKONE` in `linkv/__init__.py`, update `docs/LINKONE-INTEGRATION.md`, change contract tests first, then code.
7. Before and after a session: `git -C ../linkONE status --porcelain` must show nothing you caused.

## Design (details in docs/DESIGN.md)
- Always-on **daemon** (asyncio, no ML imports) + on-demand **worker process** (whisper.cpp + small LLM on the RTX 2050) that exits when idle, so GPU/RAM are really freed. Worker = llama-server on a Unix socket in the 0700 runtime dir; **no network port, no localhost TCP**.
- **Two-tier router:** rules first, LLM second, LLM output grammar-constrained to a whitelisted tool call.
- **Policy gate in the daemon only:** whitelist, schema and bounds, rate limit, risk class. `confirm` risk (suspend, poweroff, reboot, risky macros) needs a physical second hotkey press or `linkv confirm`; 8 s timeout cancels.
- Actions use D-Bus or fixed argv, **never a shell**. Macros are fixed argv lists from the owner's config; speech only selects a name.
- Hotkey = GNOME custom shortcut running `linkv ask` (set with `gsettings` in user space, removed by uninstall).
- Audio stays in RAM; no transcript logging by default; models pinned by SHA-256 with licences in `models/MANIFEST.toml`.
- Decisions: name linkV, PC mic first, hotkey first, English only, Piper TTS via adapter (separate process, GPL upstream), v1 = D-Bus actions + macros + system status + chat.

## Machine
i5-1240P (16 threads); **7.0 GiB RAM, about 2 GiB available** (the scarce resource); RTX 2050 4 GiB VRAM free (driver 595.112.07, CUDA 13.2; Vulkan device 1, Intel iGPU is device 0); Intel Iris Xe; 401 GB disk free.

## Engineering rules
- Python 3.11+, stdlib first, few dependencies, check licences (owner will publish open source; licence for linkV itself is undecided).
- No root for services. At most one documented, idempotent, optional root step. systemd user units with linkONE-style hardening (`NoNewPrivileges`, `RestrictAddressFamilies=AF_UNIX`, `LockPersonality`, `RestrictRealtime`, `SystemCallArchitectures=native`; `MemoryDenyWriteExecute` only where it works, likely not for the CUDA worker). No options needing mount namespaces.
- Validate at every boundary; fail to a known safe state; never log secrets or personal data.
- **On the real PC:** tests must never really suspend, power off, reboot or log out; use fake executors. Power is LIVE since Unit 6: never send poweroff/suspend/reboot + confirm to the running service (`systemctl --user status linkv`); use the e2e fakebin daemon. Ask before using the microphone, changing GNOME settings, installing system packages, or starting/stopping the owner's systemd user services.
- Keep the FAKE linkONE in `tests/test_linkv.py` labelled FAKE and matching the real reply shape; keep `docs/LINKONE-INTEGRATION.md` current.

## Status
Unit 0 (`linkv doctor`, linkONE client, FAKE linkONE, tests) delivered, simplified to 3 source files + 1 test file, verified on the real PC against linkONE 0.13.1 (44 tests pass). Unit 1 (benchmarks) DONE, see docs/UNIT1-REPORT.md: whisper small.en on GPU (whisper.cpp v1.9.6 Vulkan build, `-dev 1` = RTX 2050), Qwen3.5-2B Q4_K_M on llama.cpp b13346 CUDA 12.8 (`--device CUDA0`), prompt v2, grammar always on, fuzzy rules tier needed, worker MemoryMax about 2.5G (MemoryMax works). End to end on the owner's voice: 78% tool accuracy. Tools in ~/.local/share/linkv, harness in bench/. Dev-only root step done: libvulkan-dev glslc spirv-headers. Unit 2 (tools.py whitelist + executors via fixed argv, policy.py gate, daemon.py Unix socket, CLI call/confirm/cancel) built: 166 tests, mutmut 219/219 gate mutants killed; POWER_LIVE=False until Unit 6; daemon dry-run unless --live. Unit 3 (router.py rules+LLM, worker.py llama-server on Unix socket in a MemoryMax=2.5G scope, idle exit 90 s, `linkv say`) built: held-out 92% (rules 23/38 fired, 0 wrong), owner's voice 84%; 289 tests (+1 opt-in GPU test), router mutmut 593/594 caught (1 equivalent); see docs/UNIT3-REPORT.md. Unit 4 (audio.py pw-record -> endpointer -> whisper-cli via pipes, no audio file; daemon `ask` state machine; hotkey.py Ctrl+Alt+Space via gsettings, installed on the owner's PC) built: live room is noisy (built-in mic 1200-1500 RMS), so option B: press again to finish, silence stop is a bonus; confirm press must come 1-8 s after the question; whisper --prompt with command words; see docs/UNIT4-REPORT.md. Unit 5 (tts.py: Piper 1.9.2 in its own venv ~/.local/share/linkv/piper-venv as a separate process, text on stdin, --output-raw piped to pw-play, voice en_US-joe-medium; beeps made in code; daemon ask: listen beep (waited for), got-it beep before whisper, spoken reply, spoken confirm question, "Cancelled." on timeout, barge-in, --quiet; `linkv speak`) built: 407 tests + opt-in real chain, tts mutmut 156/162 (5 equivalent); audibility NOT verified (owner away); see docs/UNIT5-REPORT.md. Unit 6 = MVP v0.6.0 (install.sh/uninstall.sh idempotent and sudo-free; `linkv fetch` sha256-checked downloads with safe unpacking; systemd/linkv.service runs `linkv daemon --live`, hardening tested option by option incl. MemoryDenyWriteExecute and SystemCallFilter, NO end-of-line comments in unit files; POWER_LIVE=True behind the confirm press; lock uses `loginctl lock-session auto` because a user service is outside the desktop session; LLM API key in env LLAMA_API_KEY, never on a command line; tests/conftest.py refuses real power/lock commands; e2e test with fakebin-only PATH; soak test). Installed and running on the owner's PC; real power never run; see docs/UNIT6-REPORT.md and docs/THREAT-MODEL.md. Held-out set bench/heldout.json is FROZEN: never edit it or tune rules on it. Roadmap: 2 tool registry and policy, 3 router and worker, 4 mic and STT and hotkey, 5 TTS and confirmation, 6 install/hardening/e2e/v0.6.0 (done), 7 optional wake word, 8 phone mic (blocked on linkONE HTTPS plus change requests A and B).
