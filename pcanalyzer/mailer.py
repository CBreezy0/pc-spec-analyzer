"""Email delivery of the text summary through Web3Forms (https://web3forms.com).

Why Web3Forms: it accepts a plain HTTPS POST with a public "access key", so no SMTP
password or mailbox login ever ships inside the .exe. The key can only do one thing:
deliver a message to the inbox of whoever created it.

The key is NOT in the repository. The GitHub Actions build writes it into
``pcanalyzer/_build_config.py`` (git-ignored) from the ``EMAIL_ACCESS_KEY`` secret.
For local runs it can come from the EMAIL_ACCESS_KEY environment variable instead.

Nothing in this module raises: every failure comes back as a result dict so the caller
can carry on and open the local report.
"""

from __future__ import annotations

import json
import os
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from . import APP_NAME, __version__

ENDPOINT = "https://api.web3forms.com/submit"
MAX_MESSAGE_CHARS = 60_000


def get_access_key() -> str:
    key = ""
    try:
        from ._build_config import EMAIL_ACCESS_KEY as built_in  # type: ignore
        key = built_in or ""
    except Exception:
        key = ""
    return (key or os.environ.get("EMAIL_ACCESS_KEY") or "").strip()


def _payload(key: str, subject: str, text: str, nickname: str) -> dict:
    return {
        "access_key": key,
        "subject": subject,
        "from_name": APP_NAME,
        "name": (nickname or "Anonymous")[:60],
        "message": text[:MAX_MESSAGE_CHARS],
    }


def send_summary(subject: str, text: str, nickname: str = "", key: str | None = None, timeout: float = 15.0) -> dict:
    """POST the summary. Returns {'sent': bool, 'status': str, 'http': int | None, 'detail': str}.

    status: sent | no_key | offline | blocked | rejected | error
      blocked  = Web3Forms refused a request that did not come from a browser (HTTP 403).
                 The caller can retry through the browser with ``write_browser_sender``.
    """
    key = get_access_key() if key is None else key
    if not key:
        return {"sent": False, "status": "no_key", "http": None, "detail": "No email key in this build."}
    try:
        body = json.dumps(_payload(key, subject, text, nickname)).encode("utf-8")
        req = urllib.request.Request(ENDPOINT, data=body, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "User-Agent": f"PC-Spec-Analyzer/{__version__}"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(20_000).decode("utf-8", "replace")
            try:
                ok = bool(json.loads(raw).get("success"))
            except ValueError:
                ok = 200 <= resp.status < 300
            return {"sent": ok, "status": "sent" if ok else "rejected", "http": resp.status,
                    "detail": "Email sent." if ok else "The email service did not accept the message."}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            raw = exc.read(4000).decode("utf-8", "replace")
            try:
                detail = str(json.loads(raw).get("message") or "")
            except ValueError:
                detail = ""
        except Exception:
            pass
        status = "blocked" if exc.code in (403, 405) else "rejected"
        return {"sent": False, "status": status, "http": exc.code, "detail": detail or f"HTTP {exc.code}"}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"sent": False, "status": "offline", "http": None, "detail": type(exc).__name__}
    except Exception as exc:  # belt and braces: the scan must never crash on email
        return {"sent": False, "status": "error", "http": None, "detail": type(exc).__name__}


_SENDER_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Sending your PC summary</title>
<style>html{color-scheme:dark}body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0b0b;color:#efefef;
font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}.box{max-width:460px;padding:28px;background:#191919;
border:1px solid rgba(255,255,255,.1);border-radius:12px;text-align:center}h1{font-size:20px;margin:0 0 8px}
p{margin:6px 0;color:#9c9c9c}a{color:#338ced}</style></head><body><div class="box">
<h1>Sending the summary</h1><p id="s">One moment. Your full report opens next.</p>
<p><a id="l" href="__REPORT__">Open the report now</a></p></div>
<script>
var data = __DATA__, next = __NEXT__, moved = false;
function go(){ if(!moved){ moved = true; location.replace(next); } }
var timer = setTimeout(go, 9000);
function say(t){ document.getElementById("s").textContent = t; }
try {
  var fd = new FormData();
  for (var k in data) { fd.append(k, data[k]); }
  fetch(__ENDPOINT__, {method: "POST", body: fd, headers: {"Accept": "application/json"}})
    .then(function(r){ return r.json().catch(function(){ return {}; }); })
    .then(function(j){ say(j && j.success ? "Sent. Opening your report." : "Could not send it automatically. Opening your report."); })
    .catch(function(){ say("Could not send it automatically. Opening your report."); })
    .then(function(){ clearTimeout(timer); setTimeout(go, 900); });
} catch (err) { go(); }
</script></body></html>
"""


def _js(value) -> str:
    return json.dumps(value).replace("</", "<\\/")


def write_browser_sender(subject: str, text: str, nickname: str, report_path: str, key: str | None = None,
                         next_url: str | None = None) -> str | None:
    """Fallback for when Web3Forms only accepts browser requests.

    Writes a small temporary page that submits the summary from the user's own browser
    (the way Web3Forms is designed to be called) and then jumps to the local report.
    Returns the page path, or None if it could not be written. The caller deletes it.
    """
    key = get_access_key() if key is None else key
    if not key:
        return None
    try:
        report_uri = next_url or Path(report_path).resolve().as_uri()
        page = (_SENDER_PAGE.replace("__DATA__", _js(_payload(key, subject, text, nickname)))
                .replace("__NEXT__", _js(report_uri)).replace("__REPORT__", report_uri)
                .replace("__ENDPOINT__", _js(ENDPOINT)))
        fd, path = tempfile.mkstemp(prefix="pcsa_send_", suffix=".html")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(page)
        return path
    except Exception:
        return None
