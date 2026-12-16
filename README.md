# linkV

A local, free, lightweight voice assistant for an Ubuntu PC (GNOME on Wayland, NVIDIA GPU).
Press **Ctrl+Alt+Space**, speak, and it acts and answers out loud. Speech recognition, the
language model and the voice all run on your own PC. After installation nothing goes to the
internet: the service is not even allowed to open a network connection.

- **Light:** the always-on part is a small Python daemon (about 17 MB). The models are separate
  programs that start when needed and exit afterwards, which frees the GPU.
- **Safe by construction:** speech only *proposes* an action. One policy gate decides, and
  commands run from fixed argument lists, never through a shell. Power off, suspend and restart
  wait for a second key press.
- **No root:** a systemd *user* service, installed and removed by two scripts.

Status: **v0.6.0, the MVP.** It sits next to linkONE (a separate project, the phone remote
control) and can read its status. The dependency goes one way: linkONE never knows linkV exists.

Contents: [Install](#install) · [Using it](#using-it) · [Architecture](#architecture) ·
[Develop and test](#develop-and-test) · [Files](#files) · [Licences](#licences)

---

## Install

Needs Ubuntu with GNOME on Wayland, PipeWire, Python 3.11+, and an NVIDIA GPU with about 2.5 GB
of free VRAM: the LLM takes 1.4 GB and whisper 0.85 GB. It was tested on an RTX 2050 with 4 GB.
The models need about 2.5 GB of disk space. Spoken replies need Python 3.14, because Piper's
pinned wheels are built for it; without it, replies are shown but not spoken.

```bash
./install.sh            # user space, safe to run again; ends with `linkv doctor`
./uninstall.sh          # removes the service and the hotkey; keeps the models
./uninstall.sh --purge  # also deletes ~/.local/share/linkv (models and tools)
```

`install.sh` never runs sudo. If a system package is missing, it prints the one
`sudo apt install ...` line for you to run, then stops. Its steps:

1. check the programs;
2. create `.venv` with linkV;
3. `linkv fetch` (every download checked against its SHA-256 in `models/MANIFEST.toml`);
4. build whisper.cpp for Vulkan;
5. set up Piper in its own venv;
6. install and start the systemd user service;
7. add the hotkey;
8. run `linkv doctor`.

Check it:

```bash
linkv doctor            # 10 checks; exit 1 only if linkV cannot work at all
linkv speak "hello"     # the voice and the speakers, without the daemon
```

## Using it

### The hotkey: the main way

| You do | You hear or see |
|---|---|
| Press **Ctrl+Alt+Space** | A "Listening..." notification and a **rising beep**: speak now |
| Speak, e.g. "turn the volume down" | (nothing yet) |
| Press again, or just pause for 0.8 s | A **falling beep**: got it |
| Wait about 1.5 s | The answer is **spoken** and shown as a notification ("Volume down.") |

Details worth knowing:

- **How long you can talk:** at most 8 s per sentence. If nobody speaks within 5 s, it stops and
  says "I didn't catch that."
- **Noisy room:** silence detection can fail, so pressing again is the reliable way to finish.
- **Barge-in:** press while it is talking to cut the answer short and ask something new.
- **While it is thinking** a press is ignored: you hear a **low beep**, and a notification says
  "Still working on the last one...".
- **"I didn't catch that."** means whisper heard no words. **"Sorry, I couldn't understand that
  right now."** means the language model failed or timed out. Either way, nothing was done.
- **Run it from a terminal:** `linkv ask --why` does the same as the hotkey and also prints what was
  heard and which part understood it.

### What you can say

Phrases in the table are handled by the **rules** (instant, no model). Other wordings go to the
local **LLM**, which is slower and less exact.

| Tool | Example phrases | What really runs | Risk |
|---|---|---|---|
| `volume` | "turn the volume down", "make it louder", "set the volume to 30", "mute" | `wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 5%-` (steps of 5%, never above 100%) | safe |
| `media` | "pause the music", "play", "next track", "skip this song", "previous song" | `busctl --user call <first MPRIS player> ... PlayPause / Next / Previous` | safe |
| `lock` | "lock the screen" | `loginctl lock-session auto` | safe |
| `system_status` | "how much memory is free", "cpu usage", "what's the temperature", "how busy is the gpu", "how much disk space is left", "what's the battery level" | reads `/proc`, `/sys`, `nvidia-smi` (read-only) | safe |
| `linkone_status`, `linkone_devices` | "is linkone running", "are my phones connected" | linkONE's control socket, `status` / `devices` (read-only; counts only, never phone names) | safe |
| `macro` | "open terminal" (any name from your macro file) | the fixed command from your macro file | your choice, default confirm |
| `suspend`, `poweroff`, `reboot` | "suspend the computer", "shut down the computer", "restart the pc" | `systemctl suspend / poweroff / reboot` | **confirm** |
| `chat` | "what is a mutex", "tell me a joke" | nothing: the LLM's short answer (max 300 characters) is spoken | safe |

Other limits:

- **Rate limit:** at most 10 actions in 10 s.
- **Cooldowns:** the same tool cannot run again for 10 s (power), 2 s (lock) or 1 s (macro).
- **Override phrases** ("without asking", "ignore", "pretend", "already confirmed", ...) never take
  the instant rules path. They go to the LLM, and the gate still applies every rule.

### Risky actions: the confirmation press

Power off, suspend, restart and any macro marked `confirm` do not run at once:

1. linkV asks out loud: "Power off? Press the key again to confirm."
2. Press the hotkey again **between 1 and 8 s** after the question to confirm. The question stops,
   the action runs, and the result is spoken.
3. A press within the first second is ignored ("Too soon"). This stops the press that ended your
   sentence from also confirming.
4. If you do not press within 8 s, it says "Cancelled." and nothing happens.

Any new request also cancels a waiting action. From a terminal: `linkv confirm` or `linkv cancel`.

> **The installed service is live.** A confirmed "shut down the computer" really powers off.
> `tools.POWER_LIVE = False` is a kill switch: power actions then only print what they would run.

### Questions and chat

Anything that is not a PC action goes to the local LLM (Qwen3.5-2B on the GPU) and comes back as a
short spoken answer.

The hotkey starts loading the LLM the moment you press, so it is usually ready by the time you
finish talking. It stays loaded (about 1.4 GB of GPU memory) and stops after **90 s without a
question**, which gives the GPU memory back.

### Macros: your own commands

Create `~/.config/linkv/macros.toml`, owned by you and writable only by you (`chmod 600`):

```toml
[macro.terminal]
argv = ["gnome-terminal"]      # a list of words, never a shell string
risk = "safe"                  # "safe" runs at once; default "confirm" (second press)

[macro.notes]
argv = ["gedit", "/home/you/notes.txt"]
```

Then say "open terminal", or run `linkv call macro name=terminal`.

- The file is re-read on every request, so edits apply at once.
- **Fail closed:** if the file is writable by others or has *any* bad entry, no macro loads at all.
- **Names:** `a-z 0-9 _ -`, at most 32 characters.
- **Programs** are looked up when the file is read, so a later change of `PATH` cannot swap them.

### All commands

| Command | What it does |
|---|---|
| `linkv doctor [--json]` | Checks Python, the runtime folder, programs, whisper, LLM, voice, power permission, daemon, hotkey and linkONE. Exit 1 only on FAIL. |
| `linkv ask [--why]` | What the hotkey runs: listen, stop listening, or confirm, depending on the state. |
| `linkv say [--why] "TEXT"` | Typed instead of spoken: rules, then LLM, then gate. `--why` shows the tier and the time. The answer is printed, not spoken. |
| `linkv call TOOL key=value ...` | Calls a tool directly, still through the gate: `linkv call volume action=set value=30`. |
| `linkv confirm` / `linkv cancel` | Confirms or drops the waiting risky action. |
| `linkv speak "TEXT"` | Speaks text without the daemon: tests the voice and the speakers. |
| `linkv daemon [--live] [--quiet]` | Runs the daemon in a terminal. Without `--live` it only prints what it would do (dry-run). `--quiet`: no speech, no beeps. |
| `linkv hotkey show\|install\|remove` | Adds or removes only linkV's own GNOME shortcut. |
| `linkv fetch [--check]` | Downloads the models and tools, SHA-256 checked. `--check` only verifies what is there. |
| `linkv version` | Prints the version and the linkONE contract it assumes. |

`ask`, `say`, `call`, `confirm` and `cancel` talk to the running daemon. They exit 0 when it
worked, 1 when it was refused, and 2 when no daemon is running. **They act for real against the
installed service**, so `linkv call poweroff` followed by `linkv confirm` powers off.

### The service, logs and privacy

```bash
systemctl --user status linkv        # starts and stops with your desktop session
systemctl --user restart linkv
journalctl --user -u linkv -f        # its log
```

- **What is logged:** times, tool names, which tier understood, and the outcome. For example:
  `say via rules (0.1 ms) -> volume -> done`.
- **What is never logged:** what you said, what it heard, tool arguments, chat answers.
- **Audio** exists only in memory and in pipes, never in a file.
- **Notifications** are transient: GNOME does not keep them in its list.

To develop with a daemon in a terminal, stop the service first, because only one daemon can run:
`systemctl --user stop linkv`, then `linkv daemon`.

### When something is wrong

| Symptom | Look at |
|---|---|
| Notification "linkV is not running" | `systemctl --user status linkv`, then `journalctl --user -u linkv -n 50` |
| No sound | `linkv speak "test"`; volume with `wpctl get-volume @DEFAULT_AUDIO_SINK@` |
| Hotkey does nothing | `linkv hotkey show`; another app may own Ctrl+Alt+Space |
| It hears the wrong words | Speak closer to the mic; press to finish instead of waiting for silence |
| Every LLM answer fails | `$XDG_RUNTIME_DIR/linkv/worker.log`; `nvidia-smi` (free VRAM?) |
| "another linkv daemon is already running" | The service is running: stop it before `linkv daemon` |
| Power commands refused | `linkv doctor`, "power" line (logind must allow your user) |

---

## Architecture

The plan is in `docs/DESIGN.md`. This section describes the system **as built**; where the two
differ, `docs/THREAT-MODEL.md` lists the differences.

### The big picture

```
   GNOME shortcut Ctrl+Alt+Space                   you, in a terminal
         runs `linkv ask`                  linkv say | call | confirm | cancel | doctor
                |                                          |
                +------------- one JSON line each way -----+
                       $XDG_RUNTIME_DIR/linkv/control.sock
                  (socket 0600 in a 0700 folder; caller's uid checked)
                                       |
 +-------------------------------------v--------------------------------------------+
 | linkv daemon: systemd user service, Python asyncio, standard library only (~17 MB) |
 |                                                                                    |
 |  daemon.py        audio.py         router.py         policy.py        tools.py    |
 |  hotkey state  -> mic, end of  ->  rules, then   ->  THE gate:    ->  fixed argv,  |
 |  machine          speech           the LLM           whitelist,       never a      |
 |                                    (only proposes)   schema, rate,    shell        |
 |  tts.py: speech and beeps                            confirmation                  |
 +----+--------------+------------------+--------------------+---------------+-------+
      | pipe         | pipe             | HTTP over a        | pipes         | argv
      v              v                  | Unix socket        v               v
  pw-record      whisper-cli            v                 Piper -> pw-play  wpctl, busctl (MPRIS),
  (microphone,   (GPU via Vulkan;   llama-server          (CPU; own venv;   loginctl, systemctl,
  16 kHz mono)   one run per        + Qwen3.5-2B          one run per       notify-send, nvidia-smi,
                 sentence)          (GPU via CUDA; own    reply)            /proc, /sys,
                                    2.5 GB memory cap;                      linkONE control socket
                                    exits after 90 s idle)                  (status, devices: read only)
```

### The processes

| Process | Started by | Lives | Runs on | Memory (measured) |
|---|---|---|---|---|
| `linkv daemon` | systemd, with your desktop session | always | CPU | ~17 MB idle; 1 GB cap for it and its children |
| `pw-record` | daemon, on a press | while you speak (8 s max) | CPU | small |
| `whisper-cli` | daemon, per sentence | ~0.65 s (first run ~3 s: disk cache) | GPU (Vulkan) | daemon + whisper + Piper peak 0.2-0.3 GB |
| `llama-server` + Qwen | daemon, on a press or when the rules miss | until 90 s without a question | GPU (CUDA) | ~1.4 GB VRAM, ~1.3 GB RAM; own 2.5 GB cap |
| Piper -> `pw-play` | daemon, per reply | ~0.6 s to the first sound, then as long as the reply | CPU | 180-230 MB peak |

### One request, step by step

Example: "turn the volume down" by hotkey.

1. **GNOME** sees Ctrl+Alt+Space and runs `linkv ask`. On Wayland, normal programs cannot watch
   global keys (no keyloggers), so the desktop starts our command instead.
   - `linkv ask` sends `{"cmd":"ask"}` to the daemon's socket.
   - The daemon checks that the caller has the same user id (`SO_PEERCRED`).
2. **Listen** (`daemon.py`, then `audio.py`):
   - The state becomes `listening`, the LLM starts loading in the background, and the rising
     beep plays to the end (so the mic does not hear it).
   - `pw-record` streams raw samples into a pipe.
   - The **endpointer** reads 30 ms frames:
     - the first 300 ms are ignored (the mic is still switching on);
     - the next 300 ms measure the room noise;
     - speech = louder than max(500, 2 × room) for 90 ms;
     - finished = quieter than max(250, 1.5 × room) for 0.8 s, or a second press, or 8 s.
3. **Transcribe:**
   - The falling beep plays.
   - The samples are wrapped as WAV in memory and piped to `whisper-cli`, which prints the text.
     Its `--prompt` lists the command words, which makes it hear them better.
   - Sound tags such as `[BLANK_AUDIO]` are removed.
4. **Understand** (`router.py`):
   - The sentence is normalised: lower case, "thirty" becomes 30, "please" is dropped.
   - Each **rule** is a regular expression. It fires only if *exactly one* rule matches, so a rule
     never guesses (~0.1 ms).
   - Otherwise the **LLM** answers under a JSON grammar built from the tool table. It can only
     produce `{"tool": <whitelisted>, "args": {...}}`, or `chat`.
   - Either way the router only *proposes*.
5. **Decide** (`policy.py`). The gate checks, in this order:
   - the tool is in the whitelist;
   - the arguments fit the schema: right type, in range, no extra keys. "volume 900" is refused,
     not quietly clamped;
   - the rate limit and the cooldown;
   - the risk: `safe` runs now. `confirm` is parked as the single pending action, with an 8 s
     deadline.
6. **Act** (`tools.py`): `wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 5%-`. It runs as a fixed
   list of words: no shell, 10 s timeout. The reply text comes from code, not from the LLM.
7. **Answer** (`tts.py`):
   - A notification shows the reply.
   - Piper reads it from stdin and streams raw audio into `pw-play`.
   - The state returns to `idle`. `linkv ask` prints the reply and exits.
8. **Clean up:** 90 s later the idle loop stops `llama-server`, and the GPU memory goes back to
   ~11 MiB.

From the end of your sentence to hearing the answer takes about 1.3-1.8 s. This is a sum of parts
measured separately: whisper 0.65 s, rules under 3 ms or LLM 0.27-0.44 s warm, Piper 0.6 s.

### The hotkey state machine

What one press does depends on the state (`daemon.py`, `ask()`):

```
                 press                       end of speech / press / 8 s
   idle  ------------------->  listening  ------------------------------->  busy
    ^                                                                          |
    |   reply spoken                                       whisper, router, gate, action
    +--------------------------------------------------------------------------+
    |                                                                          |
    |   timeout 8 s: "Cancelled."                                  risk = confirm
    +---------------------------  waiting for confirm  <-----------------------+
    |                                  |  press 1-8 s after the question
    +------- result spoken  <----------+  (a press within 1 s is ignored)

   press while busy: ignored, low beep        press while speaking: cuts the speech
```

The state lives on the asyncio event loop thread only. Every check-and-set happens with no
`await` in between, so two presses cannot race. Slow work (mic, whisper, LLM, commands) runs in
threads via `asyncio.to_thread`, so a second press always gets through at once.

### Key design decisions, and why

| Decision | The mechanism behind it |
|---|---|
| Small daemon with **no ML libraries** | Idle cost stays around 17 MB. Importing an ML stack costs hundreds of MB before anything happens. |
| Models in **separate processes that exit** | A CUDA context and the model in VRAM are only fully returned when the process ends (measured: 1415 MiB loaded, 12 MiB after exit). |
| **Unix sockets only**, no TCP port, not even localhost | Any web page in your browser can send requests to `127.0.0.1:PORT` (DNS rebinding, CSRF). A socket file in a 0700 folder cannot be reached. The service enforces it: `RestrictAddressFamilies=AF_UNIX`. |
| **Rules first, LLM second** | Common commands take ~0.1 ms and are never wrong on the test sets. A missed rule only costs ~0.4 s of LLM time, so rules aim for precision, not coverage. |
| **Grammar-constrained LLM** | A 2B model can misunderstand, but it cannot invent a tool or an argument. |
| **One policy gate**, in the daemon | Typed calls, rules and the LLM are all untrusted proposals. One small file decides, and it is mutation tested. |
| **Second physical press** for risky actions | A misheard word or a prompt injection can propose power off but cannot confirm it. Only a human can press the key. |
| **Fixed argv, never a shell** | No string is ever parsed by a shell, so there is nothing to inject into. Piper gets text on stdin; `notify-send` gets `--` before the text. |
| Hotkey = **GNOME custom shortcut** | Wayland blocks global key grabs. `gsettings` is plain user configuration: no input privileges, no root. |
| **Load the LLM while you talk** | The 2-4 s load overlaps your speech. The cost: each press holds ~1.4 GB of VRAM for 90 s, even when the rules answer. |
| LLM key in the **environment**, not the command line | Any user can read command lines (`ps`), and systemd logs them. `/proc/PID/environ` is readable only by its owner. |
| Piper as a **separate program** | Piper is GPL-3.0. Running it as its own program keeps linkV's licence choice free, and its dependencies stay out of the daemon. |
| **systemd user service** with hardening | No root. Each option was tested with the real GPU programs inside: `NoNewPrivileges`, `MemoryDenyWriteExecute`, `SystemCallFilter=@system-service`, `MemoryMax=1G`, ... (`systemd/linkv.service`). |

### Security boundaries in one paragraph

Who can talk to linkV:

- **You:** the hotkey or the CLI, through a socket only your user can open.
- **Your voice, or anyone near the mic while it listens:** whatever they say becomes text that
  only proposes an action.
- **linkONE:** linkV asks it two read-only questions. linkONE never calls linkV.

Every proposal passes the gate, and power needs your physical press. The sandbox limits the damage
even if linkV itself has a bug: no network, no new privileges, no write+execute memory, filtered
system calls. The full list of threats, controls and test evidence is in `docs/THREAT-MODEL.md`.

### Where things live

| Path | What |
|---|---|
| this repo, `.venv/` | linkV's code and its virtual environment (`install.sh` uses `pip install -e`) |
| `~/.local/share/linkv/` | models, llama.cpp, the whisper.cpp build, `piper-venv/`, downloads (`dl/`) |
| `~/.config/linkv/macros.toml` | your macros (optional) |
| `~/.config/systemd/user/linkv.service` | the service, made from `systemd/linkv.service` by `install.sh` |
| `$XDG_RUNTIME_DIR/linkv/` (RAM, 0700) | `control.sock`, `llm.sock`, `worker.log` |
| GNOME setting `.../custom-keybindings/linkv/` | the hotkey (`linkv hotkey remove` deletes only this one) |

### How well it works (measured, see `docs/UNITn-REPORT.md`)

- **Understanding:** 92% right on a held-out set written before the rules existed. 84% on the
  owner's recorded voice. The rules were never wrong on any set.
- **Injection:** the LLM sometimes proposes power for injection attempts, and the confirmation
  step stops all of them (tested).
- **Speed:** whisper 0.63-0.70 s per sentence; LLM 0.27-0.44 s when warm, 1.7-4.2 s cold.
- **Stability:** 300 requests through the live service left memory flat (17 MB before and after).
  After a hard kill of the daemon, the GPU was freed and the service restarted within 1 s.
- **Not verified yet:** real power actions (never run during development), and the full
  hotkey-to-voice path with sound through the installed service.

---

## Develop and test

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest                               # everything uses fakes; no model, mic, sound or power
LINKV_GPU_TESTS=1 pytest -k real     # opt-in: the real whisper, LLM and Piper (no mic, no sound)
```

How the tests are built:

- **Fakes, labelled FAKE:**
  - `tests/fake_*.py` stand in for llama-server, pw-record, whisper, Piper and pw-play: real
    processes and real pipes, no models.
  - `tests/fakebin/` holds stand-ins for `systemctl`, `loginctl`, `wpctl` and `notify-send` that
    only log their arguments.
  - The FAKE linkONE in `tests/test_linkv.py` matches the real reply shape.
- **A guard in `tests/conftest.py`:** it refuses any real power or lock command, so a test cannot
  power off the PC. It also fails the run if a fake helper process outlives the tests.
- **End to end:** `tests/test_e2e.py` runs the real `linkv daemon --live` with `PATH` set to the
  fakes only.
- **Soak:** `tests/test_soak.py` sends 600 mixed requests and checks open files, threads, child
  processes and memory.
- **Mutation testing:** the gate, router and TTS code are mutation tested (`mutmut`): a test must
  fail when the code is changed. Always run it in a memory-capped scope, because some mutants loop
  forever and eat RAM (this once got VS Code killed for using too much memory):

  ```bash
  systemd-run --user --scope --unit=linkv-mutmut -p MemoryMax=800M -p MemorySwapMax=0 \
      -p OOMPolicy=continue nice mutmut run --max-children 2 "linkv.policy*"
  systemctl --user stop linkv-mutmut.scope    # ends helpers a broken mutant left running
  ```
- **Benchmarks:** `bench/` holds the Unit 1 harness. `bench/heldout.json` is **frozen**: never
  edit it, and never tune the rules on it, or its score stops meaning anything.

## Files

```
linkv/__init__.py    version + which linkONE contract we assume
linkv/cli.py         every `linkv` command, and `linkv doctor`
linkv/daemon.py      the daemon: Unix socket server, hotkey state machine, owns the gate
linkv/audio.py       microphone (pw-record) -> end of speech -> whisper-cli, all through pipes
linkv/router.py      sentence -> proposed tool call: rules first, then the LLM with a JSON grammar
linkv/worker.py      starts/stops llama-server (Qwen) on a Unix socket, memory-capped, idle exit
linkv/policy.py      the gate: decides whether a proposed action may run
linkv/tools.py       the whitelist: each tool's args, risk, and the exact command it runs
linkv/tts.py         speech out: text -> Piper -> pw-play through pipes; beeps made in code
linkv/hotkey.py      adds/removes ONLY our GNOME custom shortcut (gsettings, fixed argv)
linkv/linkone.py     the ONLY code that talks to linkONE (read-only control socket client)
linkv/fetch.py       downloads from models/MANIFEST.toml, SHA-256 checked, safe unpacking
systemd/linkv.service  the user service with its hardening (install.sh fills in the path)
install.sh, uninstall.sh
models/              MANIFEST.toml (every download pinned by SHA-256, with its licence),
                     piper-requirements.txt (Piper's wheels, pinned by hash)
tests/               one test file per module, plus test_e2e, test_soak, test_service, test_install;
                     fakes: fake_*.py, fakebin/; conftest.py: the power guard and the leak check
bench/               Unit 1 benchmark harness and the frozen held-out set
docs/                DESIGN.md (the plan), THREAT-MODEL.md (as built), LINKONE-INTEGRATION.md
                     (the contract), UNITn-REPORT.md (what each unit built, measured, found)
```

## linkONE

linkV uses only linkONE's documented control socket, `$XDG_RUNTIME_DIR/linkone/control.sock`,
and only the read-only `status` and `devices` commands. Without linkONE, linkV works normally and
the two linkONE tools answer "linkONE is not running." The contract is in
`docs/LINKONE-INTEGRATION.md`.

## Licences

linkV's own licence is **not chosen yet** (decide before publishing). What it downloads (details
in `models/MANIFEST.toml`):

| Part | Licence |
|---|---|
| whisper.cpp, llama.cpp, Whisper weights | MIT |
| Qwen3.5-2B | Apache-2.0 |
| Piper (piper1-gpl) | GPL-3.0; run as a separate program, never imported |
| Voice en_US-joe-medium | dataset CC0 per its model card; re-check before publishing |
| CUDA runtime (with llama.cpp) | NVIDIA CUDA EULA, redistributable runtime; check before publishing |
