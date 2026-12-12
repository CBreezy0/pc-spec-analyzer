"""The small local web server that makes the report's fix buttons work.

A plain HTML file cannot change Windows settings, so while the tool is still open it serves the
report from this PC and the buttons call back into the tool.

Safety:
  * It listens on 127.0.0.1 only. Nothing outside this PC can reach it.
  * The address contains a random token that only the browser tab the tool opened knows.
  * Requests must come from the report page itself (Host, Origin and a custom header are
    checked), so another website open in the browser cannot press the buttons.
  * It can only run the fixes that were planned for this scan. There is no way to send it a
    command, a path or a registry location.
"""

from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import fixes

_MAX_BODY = 32 * 1024
_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
}


class FixServer:
    def __init__(self, page_html: str, actions: list[dict], dry_run: bool = False, apply_fn=None, undo_fn=None,
                 store_path=None, remember: bool = True) -> None:
        self.page = page_html.encode("utf-8")
        self.actions = {a["id"]: a for a in actions}
        self.dry_run = dry_run
        self.apply_fn = apply_fn or fixes.apply
        self.undo_fn = undo_fn or fixes.undo
        self.store_path = store_path
        self.remember = remember and not dry_run
        self.applied: dict[str, list[list[dict]]] = {}   # action id -> undo records, one batch per press
        self.timers: dict[str, threading.Timer] = {}  # display changes waiting for "Keep"
        self.changed: list[str] = []                  # plain-English log for the console
        self.lock = threading.Lock()
        self.token = secrets.token_urlsafe(18)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.url = f"{self.origin}/{self.token}/"
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ #
    def start(self) -> "FixServer":
        self._thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        """Shut down. A display change that was never confirmed is put back first."""
        for action_id in list(self.timers):
            self._revert(action_id, "Put back because it was not confirmed.")
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    def state(self) -> dict:
        with self.lock:
            return {"applied": sorted(self.applied), "waiting": sorted(self.timers), "demo": self.dry_run}

    def do_apply(self, action_id: str, items) -> dict:
        action = self.actions.get(action_id)
        if not action:
            return {"ok": False, "message": "That fix is not part of this report."}
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            items = []
        with self.lock:
            if action_id in self.applied and action.get("kind") == "apply" and not action.get("items"):
                return {"ok": True, "message": "Already done.", "undoable": True}
            result = self.apply_fn(action, items, dry_run=self.dry_run)
            if not result.get("ok"):
                return {"ok": False, "message": result.get("message") or "It did not work."}
            if action.get("kind") == "apply":
                records = result.get("undo") or []
                self.applied.setdefault(action_id, []).append(records)
                if self.remember and records:
                    fixes.remember(action.get("button") or action_id, records, self.store_path)
                if not self.dry_run:
                    self.changed.append(result.get("message") or action.get("button") or action_id)
            out = {"ok": True, "message": result.get("message") or "Done.", "undoable": action.get("kind") == "apply",
                   "done": result.get("done") or []}
            seconds = result.get("confirm_seconds") or 0
            if self.dry_run and action.get("confirm"):
                seconds = fixes.CONFIRM_SECONDS
            if seconds:
                timer = threading.Timer(seconds, self._revert, args=(action_id, "Put back because it was not confirmed."))
                timer.daemon = True
                self.timers[action_id] = timer
                timer.start()
                out["confirm_seconds"] = seconds
            return out

    def do_keep(self, action_id: str) -> dict:
        with self.lock:
            timer = self.timers.pop(action_id, None)
            still_applied = action_id in self.applied
        if timer:
            timer.cancel()
        if not still_applied:
            return {"ok": False, "message": "Too late: it was already put back. Press the button again to retry."}
        return {"ok": True, "message": "Kept."}

    def do_undo(self, action_id: str) -> dict:
        return self._revert(action_id, None)

    def _revert(self, action_id: str, note: str | None) -> dict:
        with self.lock:
            timer = self.timers.pop(action_id, None)
            batches = self.applied.pop(action_id, None)
        if timer:
            timer.cancel()
        if batches is None:
            return {"ok": True, "message": "Nothing to undo."}
        records = [r for batch in batches for r in batch]
        result = {"ok": True, "message": "Put back the way it was."} if self.dry_run else self.undo_fn(records)
        if result.get("ok"):
            if self.remember:
                for batch in batches:
                    if batch:
                        fixes.forget(batch, self.store_path)
            if not self.dry_run:
                self.changed.append(note or f"Undone: {self.actions[action_id].get('button', action_id)}")
        else:
            with self.lock:
                self.applied[action_id] = batches
        return result

    # ------------------------------------------------------------------ #
    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "PCSpecAnalyzer"
            sys_version = ""

            def log_message(self, *args):       # keep the console clean
                pass

            def _send(self, code: int, body: bytes, ctype: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in _HEADERS.items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _json(self, code: int, data: dict) -> None:
                self._send(code, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

            def _route(self) -> str | None:
                """The part of the path after the token, or None when the request is not allowed in."""
                if self.headers.get("Host", "") != f"127.0.0.1:{server.port}":
                    return None
                prefix = f"/{server.token}/"
                path = self.path.split("?", 1)[0]
                if not secrets.compare_digest(path[:len(prefix)].encode(), prefix.encode()):
                    return None
                return path[len(prefix):]

            def do_GET(self):
                route = self._route()
                if route is None:
                    return self._send(404, b"Not found", "text/plain; charset=utf-8")
                if route == "":
                    return self._send(200, server.page, "text/html; charset=utf-8")
                if route == "api/state":
                    return self._json(200, server.state())
                return self._send(404, b"Not found", "text/plain; charset=utf-8")

            def do_POST(self):
                route = self._route()
                if route is None:
                    return self._send(404, b"Not found", "text/plain; charset=utf-8")
                if (self.headers.get("Origin") != server.origin or self.headers.get("X-PCSA") != "1"
                        or not (self.headers.get("Content-Type") or "").startswith("application/json")):
                    return self._json(403, {"ok": False, "message": "Not allowed."})
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    if not 0 < length <= _MAX_BODY:
                        raise ValueError
                    body = json.loads(self.rfile.read(length))
                    action_id = body["id"]
                    if not isinstance(action_id, str):
                        raise ValueError
                except Exception:
                    return self._json(400, {"ok": False, "message": "Bad request."})
                if route == "api/apply":
                    return self._json(200, server.do_apply(action_id, body.get("items") or []))
                if route == "api/undo":
                    return self._json(200, server.do_undo(action_id))
                if route == "api/keep":
                    return self._json(200, server.do_keep(action_id))
                return self._json(404, {"ok": False, "message": "Not found."})

        return Handler
