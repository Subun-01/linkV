"""FAKE pw-record for tests: NOT the real one. No microphone is touched.

Writes raw 16 kHz mono 16-bit samples to stdout in real time (30 ms per frame), like
`pw-record --raw ... -`. Arguments are ignored.
FAKE_MIC (env): speech  0.6 s silence, 1 s loud tone, then silence forever
                talk    0.6 s silence, then loud tone forever (someone who never stops)
                silence silence forever
                die     0.6 s of silence, then exit (mic unplugged)
                hang    never writes anything
                wav:PATH  the samples of that WAV, then silence forever
FAKE_PIDFILE (env): write our pid here, so a test can check we were stopped.
"""

import array
import os
import sys
import time
import wave

FRAME = 480
mode = os.environ.get("FAKE_MIC", "speech")
if os.environ.get("FAKE_PIDFILE"):
    with open(os.environ["FAKE_PIDFILE"], "w") as f:
        f.write(str(os.getpid()))

silence = bytes(FRAME * 2)
tone = array.array("h", [3000, -3000] * (FRAME // 2)).tobytes()     # RMS exactly 3000


def frames():
    if mode == "hang":
        time.sleep(3600)
    if mode.startswith("wav:"):
        pcm = wave.open(mode[4:]).readframes(10**7)
        for i in range(0, len(pcm) - FRAME * 2 + 1, FRAME * 2):
            yield pcm[i:i + FRAME * 2]
    elif mode in ("speech", "die", "talk"):
        yield from [silence] * 20                      # 600 ms: the endpointer's ramp + room measurement
        if mode == "die":
            return
        if mode == "speech":
            yield from [tone] * 33
    while True:
        yield tone if mode == "talk" else silence


out = sys.stdout.buffer
try:
    for fr in frames():
        out.write(fr)
        out.flush()
        time.sleep(0.03)
except BrokenPipeError:
    pass
