# linkV threat model, as built (v0.6.0)

DESIGN.md section 6 is the plan. This is what the code does now and how each control was checked.
"Tested" = an automated test fails if the control is removed. "Live" = checked on the owner's PC.

## What we protect
1. The PC's state: power, screen lock, volume, media, apps started by macros.
2. Privacy: microphone audio, what you said, chat replies.
3. linkONE: never modified, read-only status only.

## Entry points
| Entry point | Who can reach it |
|---|---|
| Hotkey Ctrl+Alt+Space -> `linkv ask` -> microphone | anyone at the keyboard; then anyone audible in the room while it listens |
| Control socket `$XDG_RUNTIME_DIR/linkv/control.sock` | processes running as you (0600 file in a 0700 folder, peer uid checked) |
| `~/.config/linkv/macros.toml` | you (must be yours, not writable by others) |
| LLM output | a 2B model that can be wrong or manipulated by what it hears |
| Downloads (`linkv fetch`, Piper wheels) | the network, at install time only |
| linkONE control socket | read-only `status` and `devices`, nothing else |

## Threats, controls, evidence
| Threat | Control | Evidence | What remains |
|---|---|---|---|
| Someone in the room, or a video, says "shut down" | Mic only open after a key press (push-to-talk). Power and risky macros need a PHYSICAL second press 1-8 s after the spoken question; 8 s without = cancelled and said so. | Tested (state machine, 1 s guard, timeout, single use). Live in dry-run (Unit 4). | A person at your keyboard can do what you can. Safe tools (volume, media, lock, status, chat) run without confirmation. |
| A press meant as "stop listening" lands after the question | A confirm press must come at least 1 s after the question | Tested | Not yet pressed live. |
| The LLM invents a tool, argument or command | JSON-schema grammar, then the gate: whitelist, schema, bounds (rejects, never clamps), rate limit 10/10 s, risk. The worker cannot act; only the daemon runs commands. | Tested; mutmut 219/219 (gate), 593/594 (router) | The LLM can pick any SAFE tool wrongly (for example lock instead of volume). |
| Injection into a command | No shell anywhere: fixed argv lists. Macros are argv lists you wrote; speech only picks a name. Text to Piper goes on stdin, a notification after `--`. | Tested (exact argv everywhere; a reply starting with `-` stays text) | - |
| Power off from a test or an experiment | Tests swap the executor for fakes; `tests/conftest.py` refuses real power, lock and logout commands before they run; the end-to-end test's PATH holds only fake programs. | Tested, including the guard itself | - |
| Another program running as you | Same posture as linkONE: it could already do anything you can. Socket 0600 in 0700 folder, SO_PEERCRED uid check, 4 KB request limit, 2 s read timeout. | Tested | Accepted. |
| Another USER on this PC | Socket unreachable (permissions + uid check). The LLM key is no longer on any command line (`ps` shows command lines to everyone); it is in the worker's environment (0400). | Tested; live: no key in `ps` or the journal | Journal entries from Units 3-5 still contain keys of past worker runs (useless now: each key died with its worker). |
| Network attacker | No listening port at all. The service may only create Unix sockets (`RestrictAddressFamilies=AF_UNIX`): even a compromised child cannot open an internet socket. llama-server listens on a Unix socket. | Tested (unit file); live: AF_INET refused inside the service and the nested worker | `linkv fetch` downloads over HTTPS at install time (outside the service). |
| A compromised child (whisper, Piper, llama-server) | Inherits the service sandbox: seccomp filter, NoNewPrivileges, no W+X memory, no namespaces, no realtime, no SUID. Memory caps: service 1G, LLM 2.5G. | Live: Seccomp=2 and NoNewPrivs=1 in the daemon and in llama-server | No filesystem isolation: mount-namespace options are not available to user services on this Ubuntu. A child can read your files. |
| Privacy: audio | Audio exists only in RAM and pipes; never a file. GNOME shows the mic indicator while recording. | Tested (no file appears) | - |
| Privacy: what you said | The transcript is never logged and never shown in a notification. Only `linkv ask --why` prints it, in your terminal. Piper's and pw-play's own output is discarded (it could contain the text). | Tested | The spoken reply can be heard by people near you. Notifications are `--transient`. |
| Supply chain | Every download pinned by SHA-256 (models, llama.cpp, whisper.cpp source, voice; Piper wheels with `pip --require-hashes`). Downloads land in `.part` and are used only if the hash matches. Archives unpacked with the `data` filter (no `..`, absolute paths, outside links, setuid bits). | Tested (tampered file, half download, malicious archive) | The pinned upstream files themselves are trusted. |
| Resource exhaustion | Service MemoryMax 1G, LLM scope 2.5G, LLM idle exit 90 s, request and model timeouts, rate limit. A crashed daemon cannot leave the LLM holding the GPU (`ExecStopPost`). | Live: SIGKILL of the daemon left 11 MiB VRAM, restart in 1 s; 300 requests: memory flat. Tested: soak with 600 requests. | - |
| Config tampering | `macros.toml` must be yours and not writable by others; any bad entry disables the whole file. | Tested | - |
| linkONE harmed | Read-only `status`/`devices` only; never pair/revoke/engine.sock/devices.json. linkONE's git status checked before and after every session. | Tested (contract tests); live: clean | - |

## Differences from DESIGN.md
- Arguments out of range are REJECTED, not clamped (a misheard "900" should not quietly become 100).
- `MemoryDenyWriteExecute` works for the whole service here, including CUDA (DESIGN expected it to fail).
- No CPU fallback for the LLM when the GPU fails: the rules tier keeps working, the LLM tier says
  "Sorry, I couldn't understand that right now."
- No 5 s countdown after confirming (see UNIT5-REPORT).
- The macros folder mode is not checked, only the file (owner, not writable by others).
