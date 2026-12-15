"""Download the models listed in models/MANIFEST.toml and check their SHA-256.

Usage: python bench/fetch.py [part-of-name ...]   (no args = all models)
Files go to ~/.local/share/linkv/models/. Re-running is safe: a file that already matches is skipped,
a partial one is resumed (curl -C -). A file whose hash is wrong is deleted, never used.
"""
import hashlib
import os
import subprocess
import sys
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.expanduser("~/.local/share/linkv/models")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def main(words):
    with open(os.path.join(ROOT, "models", "MANIFEST.toml"), "rb") as f:
        models = tomllib.load(f)["model"]
    os.makedirs(DEST, exist_ok=True)
    for m in models:
        if words and not any(w.lower() in m["name"].lower() for w in words):
            continue
        path = os.path.join(DEST, m["file"])
        if os.path.exists(path) and sha256(path) == m["sha256"]:
            print(f"ok (already there)  {m['name']}")
            continue
        print(f"downloading         {m['name']} ({m['size_mb']} MB)")
        subprocess.run(["curl", "-sSL", "-C", "-", "-o", path, m["url"]], check=True)
        if sha256(path) != m["sha256"]:
            os.remove(path)                      # never keep a file we cannot vouch for
            sys.exit(f"HASH MISMATCH for {m['name']}: file deleted")
        print(f"ok (hash verified)  {m['name']}")


if __name__ == "__main__":
    main(sys.argv[1:])
