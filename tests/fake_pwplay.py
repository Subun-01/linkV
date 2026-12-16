"""FAKE pw-play for tests: NOT the real one. Plays nothing.

Like `pw-play --raw --rate R ... -`: reads raw audio from stdin until the end.
FAKE_PLAYED (env): if set, append "<bytes received> <rate>" (one line per run) to that file.
FAKE_PLAY (env): normal | slow (0.1 s per 1000 bytes: slower than real playback, easy to see)
                 | hang (reads nothing, sleeps 10 s: a stuck sound server)
It also prints chatter on stdout and stderr: linkV must never pass that into its own log.
"""

import os
import sys
import time

print("fake pw-play chatter", flush=True)
print("fake pw-play chatter", file=sys.stderr, flush=True)
if os.environ.get("FAKE_PLAY") == "hang":
    time.sleep(10)
rate = sys.argv[sys.argv.index("--rate") + 1]
n = 0
while chunk := sys.stdin.buffer.read(1000):
    n += len(chunk)
    if os.environ.get("FAKE_PLAY") == "slow":
        time.sleep(0.1)
if os.environ.get("FAKE_PLAYED"):
    with open(os.environ["FAKE_PLAYED"], "a") as f:
        f.write(f"{n} {rate}\n")
