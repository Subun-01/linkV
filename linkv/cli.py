"""Command line: doctor, version, daemon, call, say, ask, confirm, cancel, hotkey, speak."""

import argparse
import json
import os
import re
import stat
import sys
import time

from . import CONTRACT, MIN_LINKONE, __version__, daemon, hotkey, linkone, tts

# Each check returns (name, level, message). level: ok | warn | FAIL.
# Only FAIL makes doctor exit 1: linkONE problems are just warnings (linkV works without it).


def check_python():
    have = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info >= (3, 11):
        return ("python", "ok", f"Python {have}")
    return ("python", "FAIL", f"Python {have} is too old, need 3.11+")


def check_runtime_dir():
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return ("runtime dir", "FAIL", "XDG_RUNTIME_DIR not set (not in a login session?)")
    try:
        info = os.stat(runtime)
    except OSError as exc:
        return ("runtime dir", "FAIL", f"cannot read {runtime}: {exc.strerror}")
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        return ("runtime dir", "FAIL", f"{runtime} is not a directory owned by you")
    return ("runtime dir", "ok", runtime)


def check_linkone():
    r = linkone.check()
    if r.status == "ok":
        return ("linkONE", "ok", f"{r.detail} (contract: {CONTRACT})")
    return ("linkONE", "warn", f"{r.status}: {r.detail}. linkV still works; linkONE voice tools are off")


def run_doctor(as_json):
    checks = [check_python(), check_runtime_dir(), check_linkone()]
    failed = any(level == "FAIL" for _, level, _ in checks)
    if as_json:
        print(json.dumps({"version": __version__, "contract": CONTRACT, "ok": not failed,
                          "checks": [dict(zip(("name", "level", "message"), c)) for c in checks]}, indent=2))
    else:
        print(f"linkV {__version__} doctor (assumes {CONTRACT}, linkONE >= {MIN_LINKONE})")
        for name, level, message in checks:
            print(f"[{level:^4}] {name}: {message}")
    return 1 if failed else 0


def parse_args(pairs):
    """['action=set', 'value=30'] -> {'action': 'set', 'value': 30}. Whole numbers become int."""
    out = {}
    for p in pairs:
        key, sep, value = p.partition("=")
        if not sep or not key:
            raise SystemExit(f"argument {p!r} must look like key=value")
        out[key] = int(value) if re.fullmatch(r"-?\d+", value) else value
    return out


def ask_daemon(req, why=False):
    """Send one request to the linkv daemon and print the answer. Exit 0 ok, 1 refused, 2 no daemon."""
    # say may wait for the LLM to load (cold start, a few s) plus its 8 s answer limit;
    # ask adds up to 8 s of listening and 15 s of whisper on top
    timeout = {"say": 30, "ask": 60}.get(req["cmd"], 2)
    try:
        reply = linkone.request(req, path=daemon.socket_path(), timeout=timeout)
    except linkone.LinkOneError as exc:
        print(f"linkv daemon not reachable ({exc}). Start it: linkv daemon", file=sys.stderr)
        if req["cmd"] == "ask":                    # pressed from a hotkey: there is no terminal to read
            daemon.notify("linkV is not running. Start it with: linkv daemon")
        return 2
    print(reply.get("text") or reply.get("error") or json.dumps(reply))
    if why and "heard" in reply:
        print(f"  (heard: {reply['heard']!r} in {reply['heard_ms']} ms)")
    if why and "tier" in reply:
        print(f"  (understood by {reply['tier']} in {reply['ms']} ms)")
    return 0 if reply.get("ok") else 1


def speak(text, speaker=None):
    """Say text here, without the daemon: checks the voice and the speakers. Exit 1 if it cannot."""
    for need in (tts.PIPER_PY, tts.VOICE):
        if not os.path.exists(need):
            print(f"speech output not installed: {need} is missing (see README, Unit 5)", file=sys.stderr)
            return 1
    problems = []
    sp = speaker or tts.Speaker(log=problems.append)
    sp.say(text)
    for _ in range(600):                           # wait until it has been said, at most 30 s
        if not sp.playing():
            break
        time.sleep(0.05)
    sp.stop()
    if problems:
        print(problems[0], file=sys.stderr)
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="linkv", description="linkV voice assistant")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check the environment and the linkONE link").add_argument(
        "--json", action="store_true", help="machine-readable output")
    sub.add_parser("version", help="print versions")
    d = sub.add_parser("daemon", help="run the daemon in this terminal (Ctrl+C stops it)")
    d.add_argument("--live", action="store_true", help="really act (default: print what it would do)")
    d.add_argument("--quiet", action="store_true", help="no speech and no beeps (notifications only)")
    c = sub.add_parser("call", help="ask the daemon to run a tool, e.g. linkv call volume action=down")
    c.add_argument("tool")
    c.add_argument("args", nargs="*", help="key=value pairs")
    y = sub.add_parser("say", help='type what you would say, e.g. linkv say "turn the volume down"')
    y.add_argument("text", nargs="+")
    y.add_argument("--why", action="store_true", help="show which tier understood it and how fast")
    a = sub.add_parser("ask", help="the hotkey: listen, or stop listening, or confirm (see README)")
    a.add_argument("--why", action="store_true", help="also show what was heard, by which tier, how fast")
    sub.add_parser("confirm", help="confirm the pending risky action")
    sub.add_parser("cancel", help="cancel the pending risky action")
    k = sub.add_parser("speak", help='check the voice and speakers, e.g. linkv speak "hello"')
    k.add_argument("text", nargs="+")
    h = sub.add_parser("hotkey", help=f"the GNOME shortcut ({hotkey.KEY_LABEL}) that runs `linkv ask`")
    h.add_argument("action", choices=["show", "install", "remove"])
    args = parser.parse_args(argv)
    if args.command == "doctor":
        return run_doctor(args.json)
    if args.command == "daemon":
        daemon.main(live=args.live, quiet=args.quiet)
        return 0
    if args.command == "call":
        return ask_daemon({"cmd": "call", "tool": args.tool, "args": parse_args(args.args)})
    if args.command == "say":
        return ask_daemon({"cmd": "say", "text": " ".join(args.text)}, why=args.why)
    if args.command == "ask":
        return ask_daemon({"cmd": "ask", "why": args.why}, why=args.why)
    if args.command == "speak":
        return speak(" ".join(args.text))
    if args.command == "hotkey":
        return hotkey.main(args.action)
    if args.command in ("confirm", "cancel"):
        return ask_daemon({"cmd": args.command})
    print(f"linkV {__version__} ({CONTRACT})")
    return 0
