# linkV and linkONE: the integration contract

This file is how a future session (or a future you) understands the link between the two projects.
Keep it in sync with `linkv/__init__.py` (`CONTRACT`, `MIN_LINKONE`) and `linkv/linkone.py`.

- **Contract assumed:** `linkONE-contract v1` (linkONE 0.6.0)
- **Minimum linkONE version:** `0.6.0` (compared as numbers: 0.10.0 is newer than 0.6.0)
- **Direction:** linkV depends on linkONE. linkONE never depends on linkV and is never modified by it.

## What linkV relies on

| linkONE part | How linkV uses it | Where in code | Verified how |
| --- | --- | --- | --- |
| Control socket path `$XDG_RUNTIME_DIR/linkone/control.sock` (Interface A) | connect, send one JSON line, read one JSON line | `linkone.request` | **verified on real linkONE 0.13.1** (2026-12-16): connect, one JSON line in, one JSON line out; mode 0600 dir 0700. **Not documented by linkONE** (see Open items) |
| `{"cmd":"status"}` reply: `ok`, `version`, `engine` required; `pid, port, sessions, devices, pairing_open, urls` kept if present | `linkv doctor`, later the voice tool "is linkONE running" | `linkone.check` | **verified on real linkONE 0.13.1**: exactly these fields, `urls` are `https://` now. Real sample is in `tests/test_linkv.py` (REAL_STATUS) |
| `{"cmd":"devices"}` reply: `devices: [{id, name, created, connected}]` | later, read-only voice tool | `linkone.request` | **verified on real linkONE 0.13.1** (structure only): `created` is an integer (unix time), not a string. Sample + shape test in `tests/test_linkv.py` |
| Socket trust: mode 0600, owned by the same uid, `SO_PEERCRED` uid equals ours | we refuse sockets that fail these checks | `linkone._check_socket_file`, `_peer_uid` | contract tests |

## What linkV does NOT use (and must not)

- `pair` and `revoke` control commands (too much power for audio-triggered actions).
- Interface B, the phone WebSocket protocol.
- Interface C, `engine.sock` (hazard: the engine releases every held key when any client disconnects).
- `~/.config/linkone/devices.json` (never read, written or copied).

## Behaviour when linkONE is absent, old or broken

`linkv doctor` reports one of: `missing`, `too_old`, `engine_down`, `bad_reply`, `untrusted` (values of `linkone.Result.status`).
Every one of these is a **warning**, not a failure: linkV keeps working and only the `linkone_*` voice tools disable themselves.

## Open change requests

None. Version 1 (PC microphone, local actions) needs nothing from linkONE.

Candidates for later stages, **not filed yet** (full blocks are written when a unit needs them):

| Id | Need | Blocks | Status |
| --- | --- | --- | --- |
| A | Authenticated extension channel (reserved namespace forwarded to a local Unix socket) | phone-mic stage | not filed |
| B | linkONE serves extension web assets and lists a tab | phone-mic stage | not filed |
| C | Local `type` command on the control socket (dictation) | dictation feature | not filed |

The phone-mic stage also needed linkONE's HTTPS: **it now exists** (linkONE 0.13.1, local CA the phone must trust). Whether `getUserMedia` works on that setup is still to be confirmed on the phone (browsers allow `getUserMedia` only on secure contexts).

## Open items

1. ~~Exercise 0~~ done 2026-12-16 against linkONE 0.13.1 (`status` reply matches; `linkone status` exit 0). **Still open:** linkONE's own `docs/` and README do not document the control-socket requests, replies or `linkone status` exit codes (0/1/2). Ask the linkONE session to document them; until then they are verified by observation only, and exit codes 1 and 2 are not yet observed.
2. Decide whether to bump `CONTRACT`/`MIN_LINKONE` to 0.13.1 (not done: waiting for the owner).
3. When a `LINKONE INTERFACE UPDATE` arrives: bump `CONTRACT`/`MIN_LINKONE`, update this file, change the contract tests first, then the code.
