"""Tests for systemd/linkv.service: the hardening is really there and systemd really accepts it.

Why: systemd IGNORES a line it cannot parse (only a warning), so a typo or an end-of-line comment
silently turns a protection off. This happened once while writing Unit 6.
"""

import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
UNIT = os.path.join(HERE, "..", "systemd", "linkv.service")


def settings():
    """[section] key=value lines -> {(section, key): [values]}. Comments and blank lines skipped."""
    out, section = {}, None
    for line in open(UNIT).read().splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            section = line.strip("[]")
            continue
        key, _, value = line.partition("=")
        out.setdefault((section, key), []).append(value)
    return out


HARDENING = {
    "NoNewPrivileges": "yes", "RestrictAddressFamilies": "AF_UNIX", "LockPersonality": "yes",
    "RestrictRealtime": "yes", "SystemCallArchitectures": "native", "RestrictNamespaces": "yes",
    "RestrictSUIDSGID": "yes", "MemoryDenyWriteExecute": "yes", "SystemCallFilter": "@system-service",
    "SystemCallErrorNumber": "EPERM", "UMask": "0077", "MemoryMax": "1G",
}


def test_hardening_is_all_there_with_exact_values():
    s = settings()
    for key, value in HARDENING.items():
        assert s.get(("Service", key)) == [value], key


def test_no_end_of_line_comments():
    """`Key=value  # text` makes the value 'value  # text', which systemd rejects and ignores."""
    for (section, key), values in settings().items():
        for v in values:
            assert "#" not in v or key == "ExecStopPost", f"{key}={v}"


def test_runs_live_from_the_installed_command_and_cleans_up_the_worker():
    s = settings()
    assert s[("Service", "ExecStart")] == ["@LINKV@ daemon --live"]
    assert s[("Service", "ExecStopPost")] == ['-/usr/bin/pkill -u %U -f -- "--host %t/linkv/llm.sock"']
    assert s[("Service", "Restart")] == ["on-failure"]
    assert s[("Install", "WantedBy")] == ["graphical-session.target"]


def test_no_option_that_needs_root_or_a_mount_namespace():
    keys = {k for _, k in settings()}
    for bad in ("User", "Group", "ProtectSystem", "ProtectHome", "PrivateTmp", "PrivateDevices",
                "ReadOnlyPaths", "InaccessiblePaths", "PrivateNetwork", "PrivateUsers", "ProtectProc"):
        assert bad not in keys, bad


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="no systemd-analyze")
def test_systemd_accepts_every_line(tmp_path):
    unit = tmp_path / "linkv.service"
    unit.write_text(open(UNIT).read().replace("@LINKV@", "/bin/true"))
    r = subprocess.run(["systemd-analyze", "--user", "verify", str(unit)], capture_output=True, text=True, timeout=30)
    ours = [line for line in (r.stdout + r.stderr).splitlines() if str(unit) in line]
    assert r.returncode == 0 and ours == []
