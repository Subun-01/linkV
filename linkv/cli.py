"""Command line: doctor, version, daemon, call, say, ask, confirm, cancel, hotkey, speak, fetch."""

import argparse
import json
import os
import re
import shutil
import stat
import sys
import time

from . import CONTRACT, MIN_LINKONE, __version__, audio, daemon, fetch, hotkey, linkone, tts
from . import worker as W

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


def check_programs():
    # package names on Ubuntu: pw-record/pw-play pipewire-bin, wpctl wireplumber, notify-send libnotify-bin
    missing = [p for p in ("pw-record", "pw-play", "wpctl", "notify-send", "systemd-run") if not shutil.which(p)]
    if missing:
        return ("programs", "FAIL", f"missing {', '.join(missing)}: sudo apt install pipewire-bin wireplumber libnotify-bin")
    return ("programs", "ok", "pw-record, pw-play, wpctl, notify-send, systemd-run")


def check_files(name, level, paths, ok_text, missing_text):
    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        return (name, level, f"{missing_text}: {missing[0]} is missing (run ./install.sh)")
    return (name, "ok", ok_text)


def check_whisper():
    return check_files("speech recognition", "FAIL", [os.path.join(audio.WHISPER_DIR, "whisper-cli"), audio.WHISPER_MODEL],
                       "whisper.cpp, small.en", "the hotkey cannot understand you")


def check_llm():
    return check_files("LLM", "warn", [os.path.join(W.LLAMA_DIR, "llama-server"), W.CUDART_DIR, W.MODEL],
                       "llama.cpp (CUDA), Qwen3.5-2B", "only the rules tier works")


def check_voice():
    return check_files("speech output", "warn", [tts.PIPER_PY, tts.VOICE], "Piper, voice en_US-joe-medium",
                       "replies are shown but not spoken")


def check_power(run=hotkey.real_run):
    """Ask systemd-logind (read-only) whether our user may suspend/power off/reboot without a password."""
    try:
        answers = {v: run(["busctl", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
                           "org.freedesktop.login1.Manager", f"Can{v}"]).strip() for v in ("Suspend", "PowerOff", "Reboot")}
    except hotkey.HotkeyError as exc:
        return ("power", "warn", f"cannot ask logind: {exc}")
    refused = [v for v, a in answers.items() if a != 's "yes"']
    if refused:
        return ("power", "warn", f"logind does not allow {', '.join(refused)} without a password: those voice commands will fail")
    return ("power", "ok", "suspend, power off and restart allowed (after your confirmation press)")


def check_daemon():
    try:
        reply = linkone.request({"cmd": "ping"}, path=daemon.socket_path(), timeout=2)
    except (linkone.LinkOneError, SystemExit):
        return ("daemon", "warn", "not running: systemctl --user start linkv (or: linkv daemon)")
    return ("daemon", "ok", "running, " + ("LIVE" if reply.get("live") else "DRY-RUN (start with --live to act)"))


def check_hotkey(run=hotkey.real_run):
    try:
        entry = hotkey.show(run)
    except hotkey.HotkeyError as exc:
        return ("hotkey", "warn", f"cannot read GNOME settings: {exc}")
    if not entry:
        return ("hotkey", "warn", "not installed: linkv hotkey install")
    return ("hotkey", "ok", f"{hotkey.KEY_LABEL} -> {entry['command']}")


# The order is the order printed. Only FAIL makes doctor exit 1.
CHECKS = [check_python, check_runtime_dir, check_programs, check_whisper, check_llm, check_voice,
          check_power, check_daemon, check_hotkey, check_linkone]


def run_doctor(as_json):
    checks = [check() for check in CHECKS]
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
    f = sub.add_parser("fetch", help="download the models and tools (sha256-checked, see models/MANIFEST.toml)")
    f.add_argument("--check", action="store_true", help="only verify what is there, download nothing")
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
    if args.command == "fetch":
        return 1 if fetch.fetch(check=args.check) else 0
    if args.command == "speak":
        return speak(" ".join(args.text))
    if args.command == "hotkey":
        return hotkey.main(args.action)
    if args.command in ("confirm", "cancel"):
        return ask_daemon({"cmd": args.command})
    print(f"linkV {__version__} ({CONTRACT})")
    return 0
