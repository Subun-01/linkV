"""`linkv hotkey show|install|remove`: the GNOME custom shortcut Ctrl+Alt+Space -> `linkv ask`.

Why a GNOME shortcut: on Wayland a normal program cannot watch global key presses (that is a
security feature: no keyloggers). GNOME itself sees the key and starts our command.

How GNOME stores custom shortcuts (gsettings, plain user settings, no root):
  org.gnome.settings-daemon.plugins.media-keys custom-keybindings = ['/path/one/', '/path/two/']
  and per path: name, command, binding.
We add and remove ONLY our own path; any other shortcut in the list is kept exactly as it was.
Every gsettings call is a fixed argv (no shell). Tests swap `run` for a fake.
"""

import ast
import os
import re
import shlex
import shutil
import subprocess
import sys

SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
LIST_KEY = "custom-keybindings"
PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/linkv/"
ENTRY = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:" + PATH
BINDING = "<Control><Alt>space"
KEY_LABEL = "Ctrl+Alt+Space"
SAFE_PATH = re.compile(r"^/[A-Za-z0-9/_-]*/$")


class HotkeyError(Exception):
    pass


def real_run(argv):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HotkeyError(f"{argv[0]} could not run: {exc}") from None
    if r.returncode != 0:
        raise HotkeyError(f"{' '.join(argv[:3])} failed: {r.stderr.strip()[:200]}")
    return r.stdout


def gvariant_str(s):
    """A Python string -> GVariant text, the format `gsettings set` parses: 'it\\'s'."""
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def parse_value(text):
    """gsettings get output -> Python value. "@as []" -> [], "'abc'" -> 'abc'."""
    text = text.strip()
    if text.startswith("@as "):
        text = text[4:]
    try:
        return ast.literal_eval(text)              # GVariant text of strings/lists is valid Python here
    except (ValueError, SyntaxError):
        raise HotkeyError(f"unexpected gsettings value {text[:80]!r}; not touching anything") from None


def read_list(run):
    paths = parse_value(run(["gsettings", "get", SCHEMA, LIST_KEY]))
    if not isinstance(paths, list) or not all(isinstance(p, str) and SAFE_PATH.match(p) for p in paths):
        raise HotkeyError("the custom shortcut list looks unusual; not touching it")
    return paths


def write_list(run, paths):
    run(["gsettings", "set", SCHEMA, LIST_KEY, "[" + ", ".join(gvariant_str(p) for p in paths) + "]"])


def same_key(a, b):
    """'<Ctrl><Alt>Space' and '<Control><Alt>space' are the same key for GNOME."""
    norm = lambda k: k.lower().replace("<ctrl>", "<control>").replace("<primary>", "<control>")
    return norm(a) == norm(b)


def conflicts(run, paths):
    """Where else is our key already used? Built-in shortcuts and other custom shortcuts."""
    found = []
    for line in run(["gsettings", "list-recursively"]).splitlines():
        schema, _, rest = line.partition(" ")
        key, _, value = rest.partition(" ")
        if any(same_key(k, BINDING) for k in re.findall(r"'([^']*)'", value)):
            found.append(f"{schema} {key}")
    for p in paths:
        if p != PATH:
            other = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:" + p
            if same_key(parse_value(run(["gsettings", "get", other, "binding"])), BINDING):
                found.append(f"custom shortcut {p}")
    return found


def linkv_command():
    """The absolute path of THIS linkv (the venv's), so GNOME starts the right one."""
    exe = os.path.join(os.path.dirname(sys.executable), "linkv")
    if not os.access(exe, os.X_OK):
        exe = shutil.which("linkv")
    if not exe:
        raise HotkeyError("cannot find the linkv command")
    return shlex.quote(exe) + " ask"            # GNOME splits the command like a shell would


def show(run):
    paths = read_list(run)
    if PATH not in paths:
        return None
    return {k: parse_value(run(["gsettings", "get", ENTRY, k])) for k in ("name", "command", "binding")}


def install(run, command):
    paths = read_list(run)
    clash = conflicts(run, paths)
    if clash:
        raise HotkeyError(f"{KEY_LABEL} is already used by: {', '.join(clash)}")
    # Fill in our entry first, THEN add it to the list: GNOME never sees a half-made shortcut.
    for key, value in (("name", "linkV"), ("command", command), ("binding", BINDING)):
        run(["gsettings", "set", ENTRY, key, gvariant_str(value)])
    if PATH not in paths:
        write_list(run, paths + [PATH])
    got = show(run)                                # read back: prove it really is there
    if got != {"name": "linkV", "command": command, "binding": BINDING}:
        raise HotkeyError(f"wrote the shortcut but read back {got!r}")
    return got


def remove(run):
    paths = read_list(run)
    if PATH in paths:
        write_list(run, [p for p in paths if p != PATH])
    for key in ("name", "command", "binding"):
        run(["gsettings", "reset", ENTRY, key])
    return PATH in paths


def main(action, run=real_run):
    try:
        if action == "show":
            got = show(run)
            print(f"{KEY_LABEL} -> {got['command']}" if got else "linkV hotkey is not installed")
        elif action == "install":
            got = install(run, linkv_command())
            print(f"Installed: {KEY_LABEL} runs {got['command']}")
        else:
            print("Removed the linkV hotkey." if remove(run) else "linkV hotkey was not installed.")
    except HotkeyError as exc:
        print(f"hotkey: {exc}", file=sys.stderr)
        return 1
    return 0
