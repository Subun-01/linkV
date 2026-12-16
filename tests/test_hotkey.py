"""Tests for linkv/hotkey.py with a FAKE gsettings (a dict). Your real GNOME settings are never touched."""

import ast

import pytest

from linkv import hotkey as H

OTHER = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom0/"
OTHER_ENTRY = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:" + OTHER
CMD = "/home/me/linkV/.venv/bin/linkv ask"


class FakeGsettings:
    """FAKE: answers like the real `gsettings` command (GVariant text), keeps values in a dict."""

    def __init__(self, custom="@as []", builtin=None, extra=None):
        self.values = {(H.SCHEMA, H.LIST_KEY): custom, **(extra or {})}
        self.builtin = builtin or ["org.gnome.desktop.wm.keybindings close ['<Alt>F4']"]
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)
        assert argv[0] == "gsettings"
        op, rest = argv[1], argv[2:]
        if op == "list-recursively":
            return "\n".join(self.builtin) + "\n"
        if op == "get":
            return self.values.get(tuple(rest), "''") + "\n"
        if op == "set":
            ast.literal_eval(rest[2])                        # must be valid GVariant text
            self.values[(rest[0], rest[1])] = rest[2]
            return ""
        if op == "reset":
            self.values.pop((rest[0], rest[1]), None)
            return ""
        raise AssertionError(argv)

    def list(self):
        return ast.literal_eval(self.values[(H.SCHEMA, H.LIST_KEY)].removeprefix("@as "))

    def sets(self):
        return [c for c in self.calls if c[1] in ("set", "reset")]


def test_install_on_an_empty_list():
    g = FakeGsettings()
    got = H.install(g, CMD)
    assert got == {"name": "linkV", "command": CMD, "binding": "<Control><Alt>space"}
    assert g.list() == [H.PATH]


def test_install_keeps_your_other_shortcuts_and_is_idempotent():
    g = FakeGsettings(custom=f"['{OTHER}']", extra={(OTHER_ENTRY, "binding"): "'<Super>t'"})
    H.install(g, CMD)
    H.install(g, CMD)
    assert g.list() == [OTHER, H.PATH]                       # yours first, ours once
    assert g.values[(OTHER_ENTRY, "binding")] == "'<Super>t'"


def test_entry_is_filled_before_it_is_listed():
    g = FakeGsettings()
    H.install(g, CMD)
    keys = [c[3] if c[2] == H.ENTRY else "LIST" for c in g.sets()]
    assert keys == ["name", "command", "binding", "LIST"]


@pytest.mark.parametrize("builtin", [
    ["org.gnome.shell.keybindings something ['<Control><Alt>space']"],
    ["org.gnome.shell.keybindings something ['<Ctrl><Alt>Space', '<Super>x']"],   # same key, other spelling
])
def test_refuses_a_key_already_used_by_gnome(builtin):
    g = FakeGsettings(builtin=builtin)
    with pytest.raises(H.HotkeyError, match="already used by: org.gnome.shell.keybindings something"):
        H.install(g, CMD)
    assert g.sets() == []                                    # nothing was changed


def test_refuses_a_key_already_used_by_another_custom_shortcut():
    g = FakeGsettings(custom=f"['{OTHER}']", extra={(OTHER_ENTRY, "binding"): "'<Primary><Alt>space'"})
    with pytest.raises(H.HotkeyError, match="custom0"):
        H.install(g, CMD)
    assert g.sets() == []


@pytest.mark.parametrize("weird", ["['/ok/', 5]", "['no-slashes']", "['/a/', '/b\\'c/']", "garbage(", "'text'"])
def test_unusual_list_is_never_touched(weird):
    g = FakeGsettings(custom=weird)
    with pytest.raises(H.HotkeyError):
        H.install(g, CMD)
    with pytest.raises(H.HotkeyError):
        H.remove(g)
    assert g.sets() == []


def test_read_back_mismatch_is_an_error():
    class Liar(FakeGsettings):                               # GNOME silently ignores one write
        def __call__(self, argv):
            if argv[1] == "set" and argv[-2] == "binding":
                return ""
            return super().__call__(argv)
    with pytest.raises(H.HotkeyError, match="read back"):
        H.install(Liar(), CMD)


def test_remove_takes_only_ours():
    g = FakeGsettings(custom=f"['{OTHER}']")
    H.install(g, CMD)
    assert H.remove(g) is True
    assert g.list() == [OTHER]
    assert all((H.ENTRY, k) not in g.values for k in ("name", "command", "binding"))
    assert H.remove(g) is False                              # again: nothing to do, no error


def test_show():
    g = FakeGsettings()
    assert H.show(g) is None
    H.install(g, CMD)
    assert H.show(g)["command"] == CMD


def test_quoting_survives_odd_characters():
    g = FakeGsettings()
    odd = "/home/o'neil/my dir/linkv ask"
    assert H.install(g, odd)["command"] == odd


@pytest.mark.parametrize("a,b,same", [
    ("<Control><Alt>space", "<Ctrl><Alt>Space", True),
    ("<Control><Alt>space", "<Primary><Alt>space", True),
    ("<Control><Alt>space", "<Control>space", False),
])
def test_same_key(a, b, same):
    assert H.same_key(a, b) is same


def test_command_is_this_venvs_linkv():
    cmd = H.linkv_command()
    assert cmd.endswith(" ask") and cmd.split()[0].startswith("/")


def test_main_reports_errors_with_exit_1(capsys):
    assert H.main("install", run=FakeGsettings(custom="garbage(")) == 1
    assert "not touching" in capsys.readouterr().err
    assert H.main("show", run=FakeGsettings()) == 0
