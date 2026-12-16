"""The ONLY place linkV talks to linkONE: its local control socket.

`request()` is generic (one JSON line in, one out, with trust checks), so the `linkv` CLI also
uses it to talk to linkV's own daemon, which speaks the same tiny protocol.

Protocol (observed on real linkONE 0.13.1): connect, send ONE JSON line, read ONE JSON line.
We only ever send {"cmd":"status"} and {"cmd":"devices"} (read-only).
"""

import json
import os
import re
import socket
import stat
import struct
import time
from typing import NamedTuple

from . import MIN_LINKONE

MAX_REQUEST = 4096      # linkONE rejects bigger requests
MAX_REPLY = 64 * 1024   # our cap, so a broken peer can't make us buffer forever
TIMEOUT = 2.0           # seconds, for the WHOLE exchange


class LinkOneError(Exception):
    """kind says what went wrong: 'missing' (not running), 'untrusted', or 'bad_reply'."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def socket_path():
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime or not os.path.isabs(runtime):
        raise LinkOneError("missing", "XDG_RUNTIME_DIR is not set")
    return os.path.join(runtime, "linkone", "control.sock")


def parse_version(text):
    """'0.13.1' -> (0, 13, 1). Compare as numbers: as strings '0.6.0' > '0.13.1' (wrong)."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", text)
    if not m:
        raise ValueError(f"not a version: {text!r}")
    return tuple(int(x) for x in m.groups())


def _check_socket_file(path):
    """Trust the file only if it is a socket, ours, and closed to group/others."""
    try:
        info = os.lstat(path)
    except OSError:
        raise LinkOneError("missing", f"socket not found: {path}") from None
    if not stat.S_ISSOCK(info.st_mode):
        raise LinkOneError("untrusted", f"{path} is not a socket")
    if info.st_uid != os.getuid():
        raise LinkOneError("untrusted", f"{path} is not owned by you")
    if info.st_mode & 0o077:
        raise LinkOneError("untrusted", f"{path} is open to group or others")


def _peer_uid(sock):
    """Ask the kernel which user runs the server on the other end (SO_PEERCRED)."""
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", creds)[1]


def request(cmd, path=None, timeout=TIMEOUT):
    """Send one command (a dict), return the reply (a dict). Raises LinkOneError."""
    payload = json.dumps(cmd, separators=(",", ":")).encode() + b"\n"
    if len(payload) > MAX_REQUEST:
        raise ValueError("request is over the 4096 byte limit")

    path = path or socket_path()
    _check_socket_file(path)
    deadline = time.monotonic() + timeout   # one deadline, so a slow-dripping peer can't stall us

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        try:
            sock.connect(path)
        except OSError as exc:
            raise LinkOneError("missing", f"cannot connect: {exc.strerror}") from None
        if _peer_uid(sock) != os.getuid():
            raise LinkOneError("untrusted", "the server on the socket runs as another user")

        try:
            sock.sendall(payload)
            buf = b""
            while b"\n" not in buf:                      # read until the end of the line
                left = deadline - time.monotonic()
                if left <= 0:
                    raise LinkOneError("missing", "timed out waiting for the server")
                sock.settimeout(left)
                chunk = sock.recv(4096)
                if not chunk:                            # peer closed
                    break
                buf += chunk
                if len(buf) > MAX_REPLY:
                    raise LinkOneError("bad_reply", "reply too large")
        except TimeoutError:
            raise LinkOneError("missing", "timed out waiting for the server") from None
        except OSError as exc:
            raise LinkOneError("missing", f"connection problem: {exc.strerror}") from None
    finally:
        sock.close()

    try:
        reply = json.loads(buf.split(b"\n", 1)[0])
    except ValueError:
        raise LinkOneError("bad_reply", "reply is empty or not JSON") from None
    if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool):
        raise LinkOneError("bad_reply", "reply is not an object with a boolean 'ok'")
    return reply


class Result(NamedTuple):
    status: str           # ok | missing | too_old | engine_down | bad_reply | untrusted
    detail: str           # one human sentence
    version: str = None   # linkONE's version if it told us
    info: dict = {}       # selected `status` fields (pid, port, urls, ...)

    @property
    def usable(self):
        """Read-only tools (status, devices) work whenever linkONE answers properly."""
        return self.status in ("ok", "engine_down")


def check(path=None, minimum=MIN_LINKONE):
    """Ask linkONE for `status` and decide if linkV can use it. Never raises."""
    try:
        reply = request({"cmd": "status"}, path=path)
    except LinkOneError as exc:
        return Result(exc.kind, str(exc))

    if not reply["ok"]:
        return Result("bad_reply", f"linkONE refused status: {reply.get('error', 'unknown')}")
    version = reply.get("version")
    try:
        found = parse_version(version)
    except (TypeError, ValueError):
        return Result("bad_reply", f"missing or unreadable version: {version!r}")

    keep = ("pid", "port", "sessions", "devices", "pairing_open", "urls")
    info = {k: reply[k] for k in keep if k in reply}
    if found < parse_version(minimum):
        return Result("too_old", f"linkONE {version} is older than the required {minimum}", version, info)
    if not isinstance(reply.get("engine"), bool):
        return Result("bad_reply", "status reply has no boolean 'engine'", version, info)
    if not reply["engine"]:
        return Result("engine_down", "linkONE is up but its engine is not connected", version, info)
    return Result("ok", f"linkONE {version} is running", version, info)
