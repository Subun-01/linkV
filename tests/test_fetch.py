"""Tests for linkv/fetch.py with a FAKE downloader (no network) and archives built in the test."""

import hashlib
import io
import os
import re
import tarfile

import pytest

from linkv import audio, fetch, tts
from linkv import worker as W

MODEL = b"model bytes " * 1000


def sha(data):
    return hashlib.sha256(data).hexdigest()


def targz(files, links=()):
    """{name: (bytes, mode)} -> .tar.gz bytes, all under a top folder 'pkg-1.0/' (like GitHub's)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, (data, mode) in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))
        for name, target in links:
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return buf.getvalue()


ARCHIVE = targz({"pkg-1.0/": (b"", 0o755), "pkg-1.0/bin/tool": (b"#!/bin/sh\n", 0o755),
                 "pkg-1.0/README": (b"hi", 0o644)}, links=[("pkg-1.0/bin/tool2", "tool")])


@pytest.fixture
def box(tmp_path):
    """A manifest, a home folder and a FAKE internet that counts requests."""
    served = {"https://example.org/model.bin": MODEL, "https://example.org/pkg.tar.gz": ARCHIVE}
    asked = []

    def opener(url, timeout):
        asked.append(url)
        if url not in served:
            raise OSError("404")
        data = served[url]
        return data if isinstance(data, io.BytesIO) else io.BytesIO(data)

    def manifest(model_sha=sha(MODEL), archive_sha=sha(ARCHIVE), url="https://example.org/model.bin"):
        p = tmp_path / "MANIFEST.toml"
        p.write_text(f'''
[[model]]
name = "m"
file = "model.bin"
url = "{url}"
sha256 = "{model_sha}"
install = true

[[model]]
name = "not needed"
file = "other.bin"
url = "https://example.org/other.bin"
sha256 = "{"0" * 64}"

[[source]]
name = "pkg"
url = "https://example.org/pkg.tar.gz"
sha256 = "{archive_sha}"
path = "src/pkg.tar.gz"
dir = "src/pkg"
strip = 1
install = true
''')
        return str(p)
    home, lines = tmp_path / "home", []
    run = lambda m, **kw: fetch.fetch(home=str(home), manifest=m, opener=opener, say=lines.append, **kw)
    return type("Box", (), dict(home=home, asked=asked, manifest=staticmethod(manifest), run=staticmethod(run),
                                lines=lines, served=served))


def test_fetches_checks_and_unpacks(box):
    assert box.run(box.manifest()) == 0
    assert (box.home / "models/model.bin").read_bytes() == MODEL
    assert (box.home / "src/pkg/bin/tool").read_bytes() == b"#!/bin/sh\n"        # top folder stripped
    assert os.access(box.home / "src/pkg/bin/tool", os.X_OK)                     # programs stay runnable
    assert os.readlink(box.home / "src/pkg/bin/tool2") == "tool"
    assert box.asked == ["https://example.org/pkg.tar.gz", "https://example.org/model.bin"]   # not "not needed"
    assert "ok   pkg: downloaded, SHA-256 ok, unpacked" in box.lines


def test_second_run_downloads_and_unpacks_nothing(box):
    box.run(box.manifest())
    (box.home / "src/pkg/README").write_text("changed by you")
    box.asked.clear()
    box.lines.clear()
    assert box.run(box.manifest()) == 0 and box.asked == []
    assert box.lines == ["ok   pkg: already there", "ok   m: already there"]     # tools first, then models
    assert (box.home / "src/pkg/README").read_text() == "changed by you"


def test_wrong_hash_leaves_nothing_behind(box):
    assert box.run(box.manifest(model_sha="1" * 64)) == 1
    assert not (box.home / "models/model.bin").exists() and not (box.home / "models/model.bin.part").exists()
    assert any(l.startswith("FAIL m: wrong SHA-256 for model.bin") for l in box.lines)


def test_a_tampered_file_on_disk_is_replaced(box):
    box.run(box.manifest())
    (box.home / "models/model.bin").write_bytes(b"evil")
    box.asked.clear()
    assert box.run(box.manifest()) == 0 and box.asked == ["https://example.org/model.bin"]
    assert (box.home / "models/model.bin").read_bytes() == MODEL


class Broken(io.BytesIO):
    """A download that stops halfway: some bytes, then 'connection reset'."""
    def read(self, n=-1):
        if self.tell():
            raise ConnectionResetError("connection reset")
        return super().read(1000)


@pytest.mark.parametrize("url", ["https://example.org/missing", "https://example.org/broken"])
def test_network_error_is_a_failure_not_a_crash(box, url):
    box.served["https://example.org/broken"] = Broken(MODEL)
    assert box.run(box.manifest(url=url)) == 1
    assert not (box.home / "models/model.bin").exists() and not list((box.home / "models").glob("*.part"))
    assert any(l.startswith("FAIL m: download failed") for l in box.lines)


def test_only_https(box):
    assert box.run(box.manifest(url="http://example.org/model.bin")) == 1 and box.asked == [
        "https://example.org/pkg.tar.gz"]
    assert any("refusing a non-https URL" in l for l in box.lines)


def test_check_mode_downloads_nothing(box):
    assert box.run(box.manifest(), check=True) == 2 and box.asked == []
    assert box.lines == ["FAIL pkg: missing", "FAIL m: missing"]
    box.run(box.manifest())
    (box.home / "models/model.bin").write_bytes(b"evil")
    box.lines.clear()
    assert box.run(box.manifest(), check=True) == 1 and box.lines[-1] == "FAIL m: WRONG SHA-256"


@pytest.mark.parametrize("files,links", [
    ({"pkg-1.0/../../evil": (b"x", 0o644)}, ()),                  # climbs out of the folder
    ({"/tmp/evil-abs": (b"x", 0o644)}, ()),                       # absolute path
    ({}, [("pkg-1.0/escape", "/etc/passwd")]),                    # link pointing outside
    ({"pkg-1.0/suid": (b"x", 0o4755)}, ()),                       # setuid bit: dropped, not refused
])
def test_bad_archives_cannot_write_outside(tmp_path, files, links):
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(targz(files, links))
    out = tmp_path / "out"
    try:
        fetch.unpack(str(bad), str(out), strip=1)
    except fetch.FetchError:
        pass
    assert not (tmp_path / "evil").exists() and not os.path.exists("/tmp/evil-abs")
    assert not (out / "escape").exists()
    if (out / "suid").exists():
        assert not os.stat(out / "suid").st_mode & 0o7000


# ---- the REAL manifest: a contract between fetch and the code that uses the files --------------
def test_real_manifest_is_pinned_and_https():
    for name, url, want, path, folder, strip in fetch.entries():
        assert url.startswith("https://") and re.fullmatch(r"[0-9a-f]{64}", want), name
        assert not os.path.isabs(path) and ".." not in path, name


def test_fetch_provides_exactly_the_files_linkv_reads():
    got = {os.path.join(fetch.HOME, e[3]) for e in fetch.entries()}
    for used in (audio.WHISPER_MODEL, W.MODEL, tts.VOICE, tts.VOICE + ".json"):
        assert used in got, used
    folders = {os.path.join(fetch.HOME, e[4]) for e in fetch.entries() if e[4]}
    assert os.path.dirname(W.LLAMA_DIR) in folders and os.path.dirname(W.CUDART_DIR) in folders
    assert audio.WHISPER_DIR.startswith(os.path.join(fetch.HOME, "src/whisper/tree") + "/")
