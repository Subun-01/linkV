"""`linkv fetch`: download what linkV needs, every file checked against models/MANIFEST.toml.

Only entries with `install = true` are fetched. Safe to run again: a file that is already there
with the right SHA-256 is skipped. A download goes to NAME.part first and is renamed only if its
SHA-256 matches, so a half or tampered download is never used.
Archives (.tar.gz) are unpacked with tarfile's "data" filter: it refuses absolute paths, "..",
links that point outside, and device files, so a bad archive cannot write outside its folder.
"""

import hashlib
import os
import tarfile
import tomllib
import urllib.request

HOME = os.path.expanduser("~/.local/share/linkv")
MANIFEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "models", "MANIFEST.toml")
CHUNK = 1 << 20


class FetchError(Exception):
    pass


def entries(manifest=MANIFEST):
    """The entries to install: (name, url, sha256, path under HOME, unpack dir or None, strip)."""
    with open(manifest, "rb") as f:
        data = tomllib.load(f)
    out = []
    for kind in ("binary", "source", "model"):
        for e in data.get(kind, []):
            if e.get("install") is True:
                path = e.get("path") or os.path.join("models", e["file"])
                out.append((e["name"], e["url"], e["sha256"], path, e.get("dir") if kind != "model" else None,
                            e.get("strip", 0)))
    return out


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def download(url, dest, want, opener=urllib.request.urlopen):
    """url -> dest, only if the SHA-256 is right. https only."""
    if not url.startswith("https://"):
        raise FetchError(f"refusing a non-https URL: {url}")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part, h = dest + ".part", hashlib.sha256()
    try:
        with opener(url, timeout=60) as r, open(part, "wb") as f:
            while block := r.read(CHUNK):
                h.update(block)
                f.write(block)
    except OSError as exc:                       # network errors (URLError) are OSErrors too
        if os.path.exists(part):
            os.unlink(part)
        raise FetchError(f"download failed: {exc}") from None
    if h.hexdigest() != want:
        os.unlink(part)
        raise FetchError(f"wrong SHA-256 for {os.path.basename(dest)}: got {h.hexdigest()}, want {want}")
    os.replace(part, dest)                       # atomic: the file appears complete or not at all


def unpack(archive, folder, strip=0):
    """Extract a .tar.gz into folder, dropping `strip` leading path parts (like tar --strip-components)."""
    def cut(name):
        return "/".join(name.split("/")[strip:])
    os.makedirs(folder, exist_ok=True)
    try:
        with tarfile.open(archive, "r:gz") as tar:
            members = []
            for m in tar.getmembers():
                m.name = cut(m.name)
                if not m.name:
                    continue                     # the top folder itself
                if m.islnk():
                    m.linkname = cut(m.linkname)
                members.append(m)
            tar.extractall(folder, members=members, filter="data")
    except (tarfile.TarError, OSError) as exc:   # FilterError (outside path, bad link) is a TarError
        raise FetchError(f"cannot unpack {os.path.basename(archive)}: {exc}") from None


def fetch(home=HOME, manifest=MANIFEST, opener=urllib.request.urlopen, check=False, say=print):
    """Get everything; returns how many entries failed. check=True: verify only, download nothing."""
    failed = 0
    for name, url, want, path, folder, strip in entries(manifest):
        dest = os.path.join(home, path)
        try:
            if os.path.exists(dest) and sha256(dest) == want:
                state = "already there"
            elif check:
                raise FetchError("missing" if not os.path.exists(dest) else "WRONG SHA-256")
            else:
                say(f"..   {name}: downloading {url}")
                download(url, dest, want, opener)
                state = "downloaded, SHA-256 ok"
            if folder and not check:
                marker = os.path.join(home, folder, f".unpacked-{os.path.basename(dest)}")
                if not (os.path.exists(marker) and open(marker).read() == want):
                    unpack(dest, os.path.join(home, folder), strip)
                    with open(marker, "w") as f:
                        f.write(want)
                    state += ", unpacked"
            say(f"ok   {name}: {state}")
        except FetchError as exc:
            say(f"FAIL {name}: {exc}")
            failed += 1
    return failed
