"""Terminal progress bar for the scan."""

from __future__ import annotations

import sys
import time


class Progress:
    """One bar across the whole scan, made of weighted stages.

        p = Progress([("Reading hardware", 4), ("CPU single-core", 6)])
        p.start("Reading hardware"); p.tick(0.5); p.done("Ryzen 5 5600")
    """

    WIDTH = 28

    def __init__(self, stages: list[tuple[str, float]], enabled: bool = True, color: bool = False) -> None:
        self.stages = stages
        self.total = sum(w for _, w in stages) or 1.0
        self.done_weight = 0.0
        self.current: tuple[str, float] | None = None
        self.enabled = enabled
        self.color = color
        self.tty = bool(getattr(sys.stdout, "isatty", lambda: False)())
        enc = (getattr(sys.stdout, "encoding", "") or "").lower()
        self.blocks = self.tty and "utf" in enc
        self._last_draw = 0.0
        self._last_len = 0

    # ------------------------------------------------------------------ #
    def _write(self, text: str) -> None:
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except Exception:
            pass

    def _bar(self, overall: float) -> str:
        filled = int(round(self.WIDTH * max(0.0, min(1.0, overall))))
        full, empty = ("█", "░") if self.blocks else ("#", "-")
        return full * filled + empty * (self.WIDTH - filled)

    def _draw(self, frac: float, force: bool = False) -> None:
        if not self.enabled or not self.tty or self.current is None:
            return
        now = time.perf_counter()
        if not force and now - self._last_draw < 0.08:
            return
        self._last_draw = now
        label, weight = self.current
        overall = (self.done_weight + weight * max(0.0, min(1.0, frac))) / self.total
        line = f"  [{self._bar(overall)}] {overall * 100:3.0f}%  {label}"
        pad = " " * max(0, self._last_len - len(line))
        self._last_len = len(line)
        self._write("\r" + line + pad)

    # ------------------------------------------------------------------ #
    def start(self, label: str) -> None:
        weight = next((w for name, w in self.stages if name == label), 1.0)
        self.current = (label, weight)
        if self.enabled and not self.tty:
            self._write(f"  ... {label}\n")
        self._draw(0.0, force=True)

    def tick(self, frac: float) -> None:
        self._draw(frac)

    def done(self, result: str = "", status: str = "ok") -> None:
        if self.current is None:
            return
        label, weight = self.current
        self.done_weight += weight
        self.current = None
        if not self.enabled:
            return
        mark = {"ok": "ok", "warn": "!!", "fail": "XX", "skip": "--"}.get(status, "ok")
        if self.color:
            code = {"ok": "32", "warn": "33", "fail": "31", "skip": "90"}.get(status, "32")
            mark = f"\x1b[{code}m{mark}\x1b[0m"
        line = f"  [{mark}] {label}" + (f": {result}" if result else "")
        if self.tty:
            self._write("\r" + " " * (self._last_len + 2) + "\r" + line + "\n")
            self._last_len = 0
        else:
            self._write(f"      {mark if not self.color else status}  {result}\n" if result else "")

    def finish(self) -> None:
        if self.enabled and self.tty and self._last_len:
            self._write("\r" + " " * (self._last_len + 2) + "\r")
            self._last_len = 0
