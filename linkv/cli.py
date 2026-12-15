"""Command line: `linkv doctor [--json]` and `linkv version`."""

import argparse
import json
import os
import stat
import sys

from . import CONTRACT, MIN_LINKONE, __version__, linkone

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


def main(argv=None):
    parser = argparse.ArgumentParser(prog="linkv", description="linkV voice assistant")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check the environment and the linkONE link").add_argument(
        "--json", action="store_true", help="machine-readable output")
    sub.add_parser("version", help="print versions")
    args = parser.parse_args(argv)
    if args.command == "doctor":
        return run_doctor(args.json)
    print(f"linkV {__version__} ({CONTRACT})")
    return 0
