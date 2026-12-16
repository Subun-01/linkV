"""The whitelist: every action linkV can take, its allowed arguments, its risk, and how it runs.

Nothing here decides WHETHER to act; that is the policy gate (policy.py). This file only knows
HOW. Every command goes through `Runner.run(argv)`: a fixed list of strings, never a shell, so
there is nothing to inject into. Tests swap the Runner for a fake that only records argv.
"""

import os
import re
import shutil
import stat
import subprocess
import time
import tomllib

from . import linkone

# Kill switch for suspend/poweroff/reboot. True since Unit 6: they run with --live, and only after
# the policy gate's confirmation (second key press within 8 s). False = always dry-run.
POWER_LIVE = True
STEP = 5                     # volume up/down step, percent
SINK = "@DEFAULT_AUDIO_SINK@"
MACRO_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


class ToolError(Exception):
    """An action could not be done (no media player, command failed, ...). Text is safe to show."""


# ---- running commands ------------------------------------------------------------------------
class Runner:
    """Runs fixed argv lists. effect=True means 'changes something'; only those are skipped in dry-run."""

    def __init__(self, live=False):
        self.live = live

    def run(self, argv, effect=True):
        """Run and wait (max 10 s). Returns stdout. Raises ToolError on failure."""
        if effect and not self.live:
            print("DRY-RUN would run:", argv, flush=True)
            return ""
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ToolError(f"{argv[0]} could not run: {exc}") from None
        if r.returncode != 0:
            raise ToolError(f"{argv[0]} failed (exit {r.returncode})")
        return r.stdout

    def spawn(self, argv):
        """Start a program and do not wait (macros open apps). Detached from the daemon."""
        if not self.live:
            print("DRY-RUN would start:", argv, flush=True)
            return
        try:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            raise ToolError(f"{argv[0]} could not start: {exc}") from None


# ---- the tools -------------------------------------------------------------------------------
def volume(args, r):
    a = args["action"]
    if a == "mute":
        r.run(["wpctl", "set-mute", SINK, "toggle"])
        return "Mute toggled."
    if a == "set":
        r.run(["wpctl", "set-volume", SINK, f"{args['value']}%"])
        return f"Volume set to {args['value']} percent."
    sign = "+" if a == "up" else "-"
    r.run(["wpctl", "set-volume", "-l", "1.0", SINK, f"{STEP}%{sign}"])   # -l 1.0: never above 100%
    return f"Volume {a}."


def media(args, r):
    # MPRIS = the D-Bus interface every media player (browsers, Spotify, VLC) offers.
    names = r.run(["busctl", "--user", "list", "--no-pager", "--no-legend"], effect=False).split()
    players = [n for n in names if n.startswith("org.mpris.MediaPlayer2.")]
    if not players:
        raise ToolError("No media player is running.")
    method = {"play_pause": "PlayPause", "next": "Next", "previous": "Previous"}[args["action"]]
    r.run(["busctl", "--user", "call", players[0], "/org/mpris/MediaPlayer2",
           "org.mpris.MediaPlayer2.Player", method])
    return {"play_pause": "Play/pause.", "next": "Next track.", "previous": "Previous track."}[args["action"]]


def lock(args, r):
    # "auto" = the caller's session, or else the user's desktop session. Needed because the daemon
    # runs as a systemd user service, which is NOT inside the desktop session (checked on systemd 259).
    r.run(["loginctl", "lock-session", "auto"])
    return "Locked."


def power(action):
    """suspend / poweroff / reboot via systemd-logind (polkit allows it for the desktop user).
    Dry-run unless the daemon runs with --live; never at all if POWER_LIVE is switched off."""
    def do(args, r):
        argv = ["systemctl", action]
        if POWER_LIVE:
            r.run(argv)
        else:
            print("POWER_LIVE is off, would run:", argv, flush=True)
        return {"suspend": "Suspending.", "poweroff": "Powering off.", "reboot": "Restarting."}[action]
    return do


def system_status(args, r):
    return STATUS[args["what"]](r)


def chat(args, r):
    return args["reply"]          # the text comes from the LLM (Unit 3); nothing is executed


def linkone_status(args, r):
    res = linkone.check()
    return {"ok": f"linkONE {res.version} is running, engine connected.",
            "engine_down": f"linkONE {res.version} is running but its engine is not connected.",
            "too_old": f"linkONE {res.version} is too old for linkV."}.get(res.status, "linkONE is not running.")


def linkone_devices(args, r):
    try:
        reply = linkone.request({"cmd": "devices"})
    except linkone.LinkOneError:
        return "linkONE is not running."
    devices = reply.get("devices") if reply.get("ok") else None
    if not isinstance(devices, list):
        return "linkONE did not list its phones."
    online = sum(1 for d in devices if isinstance(d, dict) and d.get("connected") is True)
    return f"{len(devices)} paired phone(s), {online} online."   # counts only: names stay private


def macro(args, r):
    m = load_macros().get(args["name"])
    if m is None:                 # policy already checked, but the file may have changed since
        raise ToolError(f"No macro called {args['name']}.")
    r.spawn(m["argv"])
    return f"Started {args['name']}."


# ---- system status readers (read-only: /proc, /sys, nvidia-smi) ------------------------------
def _meminfo():
    with open("/proc/meminfo") as f:
        return {k: int(v.split()[0]) * 1024 for k, v in (line.split(":") for line in f)}


def _ram(r):
    m = _meminfo()
    return f"{m['MemAvailable'] / 2**30:.1f} of {m['MemTotal'] / 2**30:.1f} gigabytes of memory are free."


def _cpu(r):
    def sample():
        with open("/proc/stat") as f:
            v = [int(x) for x in f.readline().split()[1:]]
        return sum(v), v[3] + v[4]            # total time, idle + iowait
    t1, i1 = sample()
    time.sleep(0.2)
    t2, i2 = sample()
    busy = 100 * (1 - (i2 - i1) / max(1, t2 - t1))
    return f"The processor is {busy:.0f} percent busy."


def _temp(r):
    temps = []
    for zone in sorted(os.listdir("/sys/class/thermal")):
        try:
            with open(f"/sys/class/thermal/{zone}/temp") as f:
                temps.append(int(f.read()) / 1000)
        except (OSError, ValueError):
            pass                               # cooling devices have no temp
    if not temps:
        raise ToolError("No temperature sensor found.")
    return f"The hottest sensor reads {max(temps):.0f} degrees."


def _gpu(r):
    out = r.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu",
                 "--format=csv,noheader,nounits"], effect=False)
    util, used, total, temp = [x.strip() for x in out.splitlines()[0].split(",")]
    return f"The GPU is {util} percent busy, using {used} of {total} megabytes, at {temp} degrees."


def _disk(r):
    d = shutil.disk_usage(os.path.expanduser("~"))
    return f"{d.free / 2**30:.0f} of {d.total / 2**30:.0f} gigabytes free on the home disk."


def _battery(r):
    base = "/sys/class/power_supply"
    for name in sorted(os.listdir(base)):
        if name.startswith("BAT"):
            with open(f"{base}/{name}/capacity") as f:
                pct = f.read().strip()
            with open(f"{base}/{name}/status") as f:
                state = f.read().strip().lower()
            return f"Battery at {pct} percent, {state}."
    raise ToolError("No battery found.")


STATUS = {"ram": _ram, "cpu": _cpu, "temp": _temp, "gpu": _gpu, "disk": _disk, "battery": _battery}


# ---- macros: ~/.config/linkv/macros.toml --------------------------------------------------------
def macros_path():
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "linkv", "macros.toml")


def load_macros(path=None):
    """{name: {"argv": [abs program, args...], "risk": "safe"|"confirm"}}. No file = no macros.

    Fail closed: a file that is not yours, is writable by others, or has ANY bad entry gives
    NO macros at all (a typo never half-loads). Example file:

        [macro.terminal]
        argv = ["gnome-terminal"]
        risk = "safe"            # optional; default "confirm" (needs the second press)
    """
    path = path or macros_path()
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return {}
    if info.st_uid != os.getuid() or info.st_mode & 0o022 or not stat.S_ISREG(info.st_mode):
        raise ToolError(f"{path} must be a file owned by you and not writable by others")
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ToolError(f"{path} is not valid TOML: {exc}") from None
    if set(data) - {"macro"}:
        raise ToolError(f"{path}: only [macro.NAME] tables are allowed")
    out = {}
    for name, m in data.get("macro", {}).items():
        if not MACRO_NAME.match(name):
            raise ToolError(f"bad macro name {name!r} (a-z, 0-9, _ and -, max 32)")
        if not isinstance(m, dict) or set(m) - {"argv", "risk"}:
            raise ToolError(f"macro {name}: only 'argv' and 'risk' are allowed")
        argv = m.get("argv")
        if not (isinstance(argv, list) and 0 < len(argv) <= 32 and all(isinstance(a, str) and a for a in argv)):
            raise ToolError(f"macro {name}: argv must be a list of 1 to 32 non-empty strings")
        program = shutil.which(argv[0])        # resolve NOW, so PATH changes later cannot swap it
        if program is None:
            raise ToolError(f"macro {name}: program {argv[0]!r} not found")
        risk = m.get("risk", "confirm")
        if risk not in ("safe", "confirm"):
            raise ToolError(f"macro {name}: risk must be 'safe' or 'confirm'")
        out[name] = {"argv": [program] + argv[1:], "risk": risk}
    return out


# ---- what really happens (used for honest replies) -----------------------------------------
READ_ONLY = {"system_status", "linkone_status", "linkone_devices", "chat"}   # never change anything
POWER = {"suspend", "poweroff", "reboot"}


def make_execute(runner):
    """execute(tool, args) -> reply text. Says "[dry-run]" whenever nothing really happened,
    so a reply never claims an action that did not run."""
    def execute(tool, args):
        text = TOOLS[tool]["run"](args, runner)
        dry = (tool not in READ_ONLY and not runner.live) or (tool in POWER and not POWER_LIVE)
        return f"[dry-run] {text}" if dry else text
    return execute


# ---- the table the policy gate reads ---------------------------------------------------------
# args: name -> ("enum", [choices]) | ("int", lo, hi) | ("str", max_len). required: must be present.
# risk: "safe" runs at once, "confirm" waits for `linkv confirm`, "macro" = the macro's own risk.
# cooldown: seconds before the same tool may run again. check: optional extra rule -> error text or None.
TOOLS = {
    "volume": {"args": {"action": ("enum", ["up", "down", "set", "mute"]), "value": ("int", 0, 100)},
               "required": ["action"], "risk": "safe", "run": volume,
               # extra rule the generic schema cannot say: value only (and always) with "set"
               "check": lambda a: None if (a["action"] == "set") == ("value" in a) else "value goes with set only"},
    "media": {"args": {"action": ("enum", ["play_pause", "next", "previous"])},
              "required": ["action"], "risk": "safe", "run": media},
    "lock": {"args": {}, "required": [], "risk": "safe", "run": lock, "cooldown": 2},
    "suspend": {"args": {}, "required": [], "risk": "confirm", "run": power("suspend"), "cooldown": 10},
    "poweroff": {"args": {}, "required": [], "risk": "confirm", "run": power("poweroff"), "cooldown": 10},
    "reboot": {"args": {}, "required": [], "risk": "confirm", "run": power("reboot"), "cooldown": 10},
    "macro": {"args": {"name": ("str", 32)}, "required": ["name"], "risk": "macro", "run": macro, "cooldown": 1},
    "system_status": {"args": {"what": ("enum", list(STATUS))}, "required": ["what"], "risk": "safe", "run": system_status},
    "linkone_status": {"args": {}, "required": [], "risk": "safe", "run": linkone_status},
    "linkone_devices": {"args": {}, "required": [], "risk": "safe", "run": linkone_devices},
    "chat": {"args": {"reply": ("str", 300)}, "required": ["reply"], "risk": "safe", "run": chat},
}
