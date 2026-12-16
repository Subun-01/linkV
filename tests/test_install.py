"""Tests for install.sh / uninstall.sh that change NOTHING on this PC (temp HOME, tiny PATH).
The real install was run by hand on the owner's PC: see docs/UNIT6-REPORT.md."""

import os
import shutil
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)


def test_scripts_parse():
    for script in ("install.sh", "uninstall.sh"):
        assert subprocess.run(["bash", "-n", os.path.join(REPO, script)]).returncode == 0, script


def test_install_stops_before_changing_anything_when_programs_are_missing(tmp_path):
    """Only bash, dirname and readlink exist: it must list what is missing and touch nothing."""
    tiny = tmp_path / "bin"
    tiny.mkdir()
    for p in ("bash", "dirname", "readlink"):
        os.symlink(shutil.which(p), tiny / p)
    home = tmp_path / "home"
    home.mkdir()
    r = subprocess.run([str(tiny / "bash"), os.path.join(REPO, "install.sh")], capture_output=True, text=True,
                       env={"PATH": str(tiny), "HOME": str(home)}, timeout=30)
    assert r.returncode == 1
    assert "missing: python3 pw-record pw-play wpctl notify-send gsettings systemctl systemd-run busctl loginctl pkill" in r.stdout
    assert "sudo apt install" in r.stdout and list(home.iterdir()) == []      # printed, never run


def test_install_never_runs_sudo_and_uninstall_keeps_models_by_default():
    for script in ("install.sh", "uninstall.sh"):
        lines = [l for l in open(os.path.join(REPO, script)) if not l.lstrip().startswith("#")]
        assert not any("sudo" in l and "echo" not in l for l in lines), script
    un = open(os.path.join(REPO, "uninstall.sh")).read()
    assert 'if [ "${1:-}" = "--purge" ]; then\n    rm -rf "${HOME:?}/.local/share/linkv"' in un
