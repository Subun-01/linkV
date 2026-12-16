"""FAKE llama-server for tests: NOT the real one. Speaks just enough of its HTTP API over a Unix socket.

Usage: LLAMA_API_KEY=KEY python fake_llama.py --host PATH.sock    (other arguments are ignored)
FAKE_MODE (env): normal | slow (answer after 10 s) | crash (exit on first question)
                 | garbage (non-JSON body) | never_ready (never answers /health) | die_at_start
FAKE_REPLY (env): the model text to return (default: a lock call).
"""

import http.server
import json
import os
import socketserver
import sys
import time

args = sys.argv[1:]
sock = args[args.index("--host") + 1]
key = os.environ["LLAMA_API_KEY"]           # like the real one: the key comes from the environment
mode = os.environ.get("FAKE_MODE", "normal")
reply = os.environ.get("FAKE_REPLY", '{"tool": "lock", "args": {}}')

if mode == "die_at_start":
    sys.exit(3)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):           # Unix sockets have no client address to print
        pass

    def send(self, status, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health" and mode != "never_ready":
            self.send(200, {"status": "ok"})
        else:
            self.send(503, {"status": "loading"})

    def do_POST(self):
        if self.headers.get("Authorization") != f"Bearer {key}":
            self.send(401, {"error": "bad key"})
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with open(sock + ".last_request.json", "w") as f:      # lets tests see what was asked
            json.dump(body, f)
        if mode == "crash":
            os._exit(1)
        if mode == "slow":
            time.sleep(10)
        if mode == "garbage":
            self.send(200, b"this is not json")
            return
        self.send(200, {"choices": [{"message": {"content": reply}}]})


class Server(socketserver.UnixStreamServer):
    def get_request(self):               # BaseHTTPRequestHandler wants (host, port)-like addresses
        conn, _ = super().get_request()
        return conn, ("unix", 0)


Server(sock, Handler).serve_forever()
