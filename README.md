# linkV

A local, free, lightweight voice assistant for an Ubuntu PC. It sits next to
[linkONE](../linkONE) (the phone remote control) and depends on it in one direction only:
linkV may read linkONE's status; linkONE never knows linkV exists and is never modified.

**Status: Unit 0** (linkONE check + `doctor`). No audio or AI yet. Plan: `docs/DESIGN.md`.
Link to linkONE: `docs/LINKONE-INTEGRATION.md`.

## Try it

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
linkv doctor            # checks Python, runtime dir, and the linkONE link
linkv doctor --json
pytest                  # 44 tests, use a FAKE linkONE
```

`linkv doctor` exits 0 when linkONE is missing or old (linkV works without it); 1 only for real
problems (old Python, no login session).

## Files

```
linkv/__init__.py    version + which linkONE contract we assume
linkv/linkone.py     the ONLY code that talks to linkONE (control socket client + check)
linkv/cli.py         `linkv doctor` / `linkv version`
tests/test_linkv.py  all tests, including a tiny FAKE linkONE
docs/                DESIGN.md (plan), LINKONE-INTEGRATION.md (the contract)
```

New files get added unit by unit, only when a unit needs them.

Licence: not chosen yet (decide before publishing).
