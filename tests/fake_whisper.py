"""FAKE whisper-cli for tests: NOT the real one. No model is loaded.

Reads a WAV from stdin (like `whisper-cli -f - -otxt -of -`), checks it is 16 kHz mono 16-bit,
and prints FAKE_TEXT. Arguments are ignored. Writes no files.
FAKE_STT (env): normal | fail (exit 1) | slow (sleep 5 s) | badutf8 (prints invalid UTF-8)
                (always: exit 3 if the WAV is not 16 kHz mono 16-bit)
FAKE_SEEN (env): if set, write "<seconds of audio>\n<LD_LIBRARY_PATH>" there (what arrived).
"""

import io
import os
import sys
import time
import wave

data = sys.stdin.buffer.read()
mode = os.environ.get("FAKE_STT", "normal")
try:
    w = wave.open(io.BytesIO(data))
    ok = (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
    seconds = w.getnframes() / 16000
except (wave.Error, EOFError):
    ok, seconds = False, 0
if not ok:
    sys.exit(3)
if os.environ.get("FAKE_SEEN"):
    with open(os.environ["FAKE_SEEN"], "w") as f:
        f.write(f"{seconds}\n{os.environ.get('LD_LIBRARY_PATH', '')}")
if mode == "fail":
    sys.exit(1)
if mode == "slow":
    time.sleep(5)
if mode == "badutf8":
    sys.stdout.buffer.write(b"lock \xff\xfe it\n")
    sys.exit(0)
print(os.environ.get("FAKE_TEXT", " Turn the volume down."))
