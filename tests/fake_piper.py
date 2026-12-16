"""FAKE Piper for tests: NOT the real one. No model, no sound.

Like `python -m piper -m VOICE --output-raw`: reads text from stdin, writes raw 16-bit audio to
stdout. Arguments are ignored. Output: 2 bytes per character of the text it read (silence).
FAKE_PIPER (env): normal | long (then keeps writing for 10 s, in real time) | die (exit 1 at once)
FAKE_HEARD (env): if set, write the exact text received on stdin there.
It also prints the text on stderr, like a chatty log: linkV must never pass that on.
"""

import os
import sys
import time

mode = os.environ.get("FAKE_PIPER", "normal")
if mode == "die":
    sys.exit(1)
text = sys.stdin.buffer.read()
sys.stderr.write(f"fake piper read: {text!r}\n")     # like a chatty log: must never reach linkV's log
sys.stderr.flush()
if os.environ.get("FAKE_HEARD"):
    with open(os.environ["FAKE_HEARD"], "wb") as f:
        f.write(text)
out = sys.stdout.buffer
try:
    out.write(b"\0\0" * len(text))
    out.flush()
    if mode == "long":
        for _ in range(1000):
            out.write(b"\0" * 441)
            out.flush()
            time.sleep(0.01)
except BrokenPipeError:
    pass
