"""Strict JSON-RPC client for the Codex app-server over stdio."""
from __future__ import annotations

import json
import queue
import threading


class _Protocol:
    """Small strict JSON-RPC client over app-server stdio."""
    def __init__(self, process):
        self.process = process
        self.events = queue.Queue()
        self._next_id = 0
        self._pending = {}
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._closed = False
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            for line in self.process.stdout:
                try:
                    msg = json.loads(line)
                except (ValueError, TypeError):
                    self._fail(RuntimeError("Codex app-server emitted invalid JSON")); return
                if not isinstance(msg, dict) or msg.get("jsonrpc", "2.0") != "2.0":
                    self._fail(RuntimeError("Codex app-server emitted an invalid RPC envelope")); return
                ident = msg.get("id")
                if ident is not None and ("result" in msg or "error" in msg):
                    waiter = self._pending.get(ident)
                    if waiter:
                        waiter.put(msg)
                    continue
                self.events.put(msg)
        finally:
            self._fail(EOFError("Codex app-server exited"))

    def _fail(self, error):
        self.events.put(error)
        for waiter in list(self._pending.values()):
            try:
                waiter.put_nowait(error)
            except queue.Full:
                pass

    def request(self, method, params, timeout=15):
        with self._lock:
            self._next_id += 1
            ident = self._next_id
            reply = queue.Queue(maxsize=1)
            self._pending[ident] = reply
            self._send({"id": ident, "method": method, "params": params})
        try:
            result = reply.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(f"Codex app-server timed out during {method}") from None
        finally:
            self._pending.pop(ident, None)
        if isinstance(result, BaseException):
            raise RuntimeError(str(result)) from None
        if "error" in result:
            raise RuntimeError(f"Codex app-server rejected {method}: {result['error'].get('message', 'unknown error')}")
        return result.get("result")

    def notify(self, method, params):
        self._send({"method": method, "params": params})

    def respond(self, ident, result=None, error=None):
        msg = {"id": ident}
        msg["error" if error else "result"] = error or result or {}
        self._send(msg)

    def _send(self, msg):
        with self._write_lock:
            self.process.stdin.write(json.dumps(msg) + "\n")
            self.process.stdin.flush()
