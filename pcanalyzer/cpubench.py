"""CPU benchmark workload.

Kept in its own tiny module on purpose: benchmark worker processes import only this
file, so they start fast and carry no other code.

The workload mixes integer math, floating point math, zlib compression and BLAKE2
hashing. Results are a raw "work units per second" rate; ``benchmarks.py`` converts that
to the same index scale as the CPU table in data/hardware_db.json.
"""

from __future__ import annotations

import hashlib
import os
import time
import zlib

_PAYLOAD = bytes((i * 131 + (i >> 5) * 17) % 251 for i in range(48 * 1024))


def work_unit() -> int:
    """One fixed chunk of mixed CPU work (roughly 5 ms on a 2020 desktop CPU)."""
    x, acc = 1234567, 0
    for _ in range(9000):                       # integer math
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        acc ^= x >> 7
    f = 0.0
    for i in range(1, 5000):                    # floating point math
        f += (i * 0.5) ** 0.5 / (i + 1.0)
    c = zlib.compress(_PAYLOAD, 6)              # compression
    h = hashlib.blake2b(_PAYLOAD).digest()      # hashing
    return acc ^ len(c) ^ h[0] ^ int(f)


def run_for(seconds: float, slice_seconds: float = 0.5) -> tuple[int, float, int, list[float]]:
    """Run work units for ``seconds``.

    Returns (units, elapsed seconds, units in the first half, work rate of each half-second slice).
    The per-slice rates let the caller ignore moments when another program interrupted the test.
    """
    t0 = time.perf_counter()
    end = t0 + seconds
    half = t0 + seconds / 2.0
    n = first_half = 0
    slices: list[float] = []
    slice_start, slice_units = t0, 0
    while True:
        work_unit()
        n += 1
        slice_units += 1
        now = time.perf_counter()
        if now < half:
            first_half = n
        if now - slice_start >= slice_seconds:
            slices.append(slice_units / (now - slice_start))
            slice_start, slice_units = now, 0
        if now >= end:
            return n, now - t0, first_half, slices


def pin_to(cpus) -> None:
    """Keep this process on the given logical CPUs. Best effort: a refusal just leaves it unpinned."""
    try:
        if hasattr(os, "sched_setaffinity"):
            os.sched_setaffinity(0, set(cpus))
            return
        import ctypes
        mask = 0
        for c in cpus:
            if 0 <= c < 64:
                mask |= 1 << c
        if mask:
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
            k32.SetProcessAffinityMask(k32.GetCurrentProcess(), mask)
    except Exception:
        pass


def worker(ready, go, seconds: float, out, cpus=None) -> None:
    """Entry point for a benchmark process: warm up, wait for the shared start signal, run."""
    try:
        if cpus:
            pin_to(cpus)
        for _ in range(8):
            work_unit()
        ready.release()
        if not go.wait(60):
            return
        out.put(run_for(seconds))
    except Exception:
        try:
            out.put((0, 0.0, 0, []))
        except Exception:
            pass
