"""Minimal LSP client for Godot's GDScript language server (TCP), plus a stdio<->TCP
bridge so editors and Claude Code can use it as a normal stdio server."""
from __future__ import annotations

import json
import select
import socket
import sys
import time
from pathlib import Path
from urllib.parse import unquote


class Client:
    def __init__(self, port: int, root: Path, timeout: float = 30):
        deadline = time.time() + timeout
        while True:
            try:
                self.s = socket.create_connection(("127.0.0.1", port), timeout=2)
                break
            except OSError:
                if time.time() > deadline:
                    raise SystemExit(f"GDScript LSP not reachable on {port}")
                time.sleep(0.3)
        self.buf = b""
        self.next_id = 1
        self.root = root
        self.diags: dict[str, list] = {}
        self.request("initialize", {"processId": None, "rootUri": root.as_uri(), "capabilities": {}})
        self.notify("initialized", {})

    def _send(self, obj):
        b = json.dumps(obj).encode()
        self.s.sendall(b"Content-Length: %d\r\n\r\n" % len(b) + b)

    def notify(self, method, params):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def request(self, method, params, timeout=20):
        i = self.next_id
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": i, "method": method, "params": params})
        end = time.time() + timeout
        while time.time() < end:
            m = self.recv(end)
            if m and m.get("id") == i:
                return m.get("result")
        return None

    def recv(self, deadline):
        self.s.settimeout(0.5)
        while time.time() < deadline:
            if b"\r\n\r\n" in self.buf:
                h, rest = self.buf.split(b"\r\n\r\n", 1)
                n = int([l for l in h.split(b"\r\n") if l.lower().startswith(b"content-length")][0].split(b":")[1])
                if len(rest) >= n:
                    self.buf = rest[n:]
                    m = json.loads(rest[:n])
                    if m.get("method") == "textDocument/publishDiagnostics":
                        # Godot sends file:///C%3A/... on Windows: compare URIs unquoted on both sides.
                        self.diags[unquote(m["params"]["uri"])] = m["params"]["diagnostics"]
                    return m
            try:
                d = self.s.recv(1 << 16)
                if not d:
                    return None
                self.buf += d
            except socket.timeout:
                pass
        return None

    def check(self, files: list[Path], timeout=15) -> dict[str, list]:
        uris = []
        for f in files:
            uri = f.resolve().as_uri()
            uris.append(uri)
            self.diags.pop(unquote(uri), None)
            self.notify("textDocument/didOpen", {"textDocument": {
                "uri": uri, "languageId": "gdscript", "version": int(time.time()), "text": f.read_text()}})
        end = time.time() + timeout
        while time.time() < end and not all(unquote(u) in self.diags for u in uris):
            self.recv(min(end, time.time() + 0.5))
        for u in uris:
            self.notify("textDocument/didClose", {"textDocument": {"uri": u}})
        return {u: self.diags.get(unquote(u)) for u in uris}


def bridge(port: int):
    """Pipe stdin/stdout to the TCP LSP. Used as `gda lsp` by Claude Code / editors."""
    s = socket.create_connection(("127.0.0.1", port))
    s.setblocking(False)
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    if sys.platform == "win32":
        # select() takes only sockets on Windows: pump stdin from a thread instead.
        import threading
        s.setblocking(True)

        def up():
            while d := stdin.read1(1 << 16):
                s.sendall(d)
            s.shutdown(socket.SHUT_WR)
        threading.Thread(target=up, daemon=True).start()
        while d := s.recv(1 << 16):
            stdout.write(d)
            stdout.flush()
        return
    import os
    fd = stdin.fileno()
    while True:
        r, _, _ = select.select([fd, s], [], [])
        if fd in r:
            d = os.read(fd, 1 << 16)
            if not d:
                return
            s.sendall(d)
        if s in r:
            try:
                d = s.recv(1 << 16)
            except BlockingIOError:
                continue
            if not d:
                return
            stdout.write(d)
            stdout.flush()
