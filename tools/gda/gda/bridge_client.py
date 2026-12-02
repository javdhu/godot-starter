import json
import socket


def call(port: int, req: dict, timeout: float = 60) -> dict:
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.settimeout(timeout)
    s.sendall((json.dumps(req) + "\n").encode())
    buf = b""
    while not buf.endswith(b"\n"):
        d = s.recv(1 << 16)
        if not d:
            break
        buf += d
    s.close()
    return json.loads(buf or b'{"ok": false, "error": "no reply"}')
