"""Optional in-game check: what uses the CPU and GPU while a real game is running.

The normal scan takes its background snapshot with no game open. This check runs after the
benchmarks: the user starts a game, the tool samples every couple of seconds for about a
minute, then splits the load into "the game" and "everything else".

Privacy: program names only. No window titles, file paths or command lines. The foreground
window is only used to learn which program is in front, never what it shows.
"""

from __future__ import annotations

import re
import sys
import time

from . import native
from .benchmarks import GB, MB, _IGNORED_PROCS, _proc_label, gpu_engine_usage

INTERVAL = 2.0          # seconds between samples
KNOWN_GAME_MIN_GPU = 5  # a game from the database counts once it uses this much GPU
FRONT_MIN_GPU = 15      # the program in front counts as the game from this much GPU
ANY_MIN_GPU = 30        # anything else needs this much GPU to be called the game

# Never "the game", however much GPU they use (compared in lowercase against the process name).
_NOT_GAMES = {"dwm", "csrss", "explorer", "system", "wallpaper32", "wallpaper64", "obs64", "obs32", "obs",
              "windowsterminal", "conhost", "cmd", "powershell", "pwsh", "openconsole", "pc-spec-analyzer", "python",
              "pythonw", "taskmgr", "searchhost", "startmenuexperiencehost", "shellexperiencehost", "lockapp"}
# Browsers and players use a lot of GPU for video. They only count when they are in front.
_BACKGROUND_ONLY = {"chrome", "msedge", "firefox", "opera", "brave", "vivaldi", "msedgewebview2", "vlc", "mpv",
                    "discord", "spotify", "steamwebhelper", "claude"}


# A performance-counter process instance: "chrome:1234" (Process V2), "chrome#3" or "chrome" (Process).
_INSTANCE = re.compile(r"^(.*?)(?::(\d+)|#\d+)?$")


def _base(name: str) -> str:
    return re.sub(r"\.exe$", "", name or "", flags=re.I).lower()


def known_game_name(process_name: str, games: list[dict] | None) -> str | None:
    """Match a process name against data/hardware_db.json > game_processes. A trailing * is a prefix match."""
    base = _base(process_name)
    for g in games or []:
        for pattern in g.get("match") or []:
            pattern = pattern.lower()
            if (pattern.endswith("*") and base.startswith(pattern[:-1])) or base == pattern:
                return g.get("name")
    return None


def tidy_game_name(process_name: str) -> str:
    """'Marvel-Win64-Shipping.exe' -> 'Marvel'. Used for games the database does not know."""
    name = re.sub(r"\.exe$", "", process_name or "", flags=re.I)
    name = re.sub(r"[-_ ](win64|wingdk|x64|dx11|dx12|vulkan)([-_ ](shipping|test|retail))?$", "", name, flags=re.I)
    name = re.sub(r"[-_ ](shipping|retail)$", "", name, flags=re.I)
    return name or process_name


# --------------------------------------------------------------------------- #
# Sampling
# --------------------------------------------------------------------------- #

class Sampler:
    """Reads per-program CPU, GPU and VRAM use. Call sample() every couple of seconds.

    Everything comes from Windows performance counters in one cheap read per sample, so the
    check itself stays out of the game's way (about 10 ms of work every two seconds).
    """

    def __init__(self, games: list[dict] | None = None) -> None:
        import psutil

        self.psutil = psutil
        self.games = games or []
        self.ncpu = psutil.cpu_count(logical=True) or 1
        try:
            self.own = _base(psutil.Process().name())
        except Exception:
            self.own = ""
        self._by_name: dict[str, dict | None] = {}
        self._by_pid: dict[int, dict | None] = {}
        self._slow: dict[int, object] = {}        # only used when the Process counters are missing
        self.q = native.PdhQuery()
        # Windows 11 has "Process V2" (instances are name:pid). Older builds have "Process" (name#n).
        self.h_cpu = self.h_mem = None
        for obj in ("Process V2", "Process"):
            h_mem = self.q.add(rf"\{obj}(*)\Working Set - Private")
            if h_mem and self.q.collect() and self.q.array(h_mem):
                self.h_mem = h_mem
                self.h_cpu = self.q.add(rf"\{obj}(*)\% Processor Time")
                break
        self.h_engine = self.q.add(r"\GPU Engine(*)\Utilization Percentage")
        self.h_procmem = self.q.add(r"\GPU Process Memory(*)\Dedicated Usage")
        self.h_adapter = self.q.add(r"\GPU Adapter Memory(*)\Dedicated Usage")
        self.count = 0
        self.q.collect()
        if not self.h_cpu:
            self._cpu_slow()
        psutil.cpu_percent(None)
        psutil.cpu_percent(None, percpu=True)

    # ---- who is who -------------------------------------------------------
    def _describe(self, name: str) -> dict | None:
        base = _base(name)
        if base in self._by_name:
            return self._by_name[base]
        if not base or base == "_total" or base in _IGNORED_PROCS or base == self.own:
            meta = None
        else:
            game = known_game_name(base, self.games)
            if game:
                meta = {"label": game, "kind": "known", "raw": name}
            else:
                kind = "never" if base in _NOT_GAMES else "front_only" if base in _BACKGROUND_ONLY else "maybe"
                meta = {"label": _proc_label(name), "kind": kind, "raw": name}
        self._by_name[base] = meta
        return meta

    def _describe_pid(self, pid: int) -> dict | None:
        if pid not in self._by_pid:
            try:
                self._by_pid[pid] = self._describe(self.psutil.Process(pid).name())
            except Exception:
                self._by_pid[pid] = None
        return self._by_pid[pid]

    def _cpu_slow(self) -> list[tuple[str, float]]:
        """Per-process CPU through psutil, for the rare PC where the Process counters are switched off."""
        out = []
        for p in self.psutil.process_iter(["name"]):
            try:
                keep = self._slow.setdefault(p.pid, p)
                out.append((keep.info.get("name") or "", keep.cpu_percent(None)))
            except Exception:
                continue
        return out

    # ---- one sample ---------------------------------------------------------
    def sample(self, with_temp: bool = True) -> dict:
        psutil = self.psutil
        cpu_total = psutil.cpu_percent(None)
        cores = psutil.cpu_percent(None, percpu=True) or [cpu_total]
        self.q.collect()

        rows: dict[str, dict] = {}

        def row(meta: dict | None) -> dict | None:
            if not meta:
                return None
            r = rows.get(meta["label"])
            if r is None:
                r = rows[meta["label"]] = {"cpu": 0.0, "gpu": 0.0, "vram": 0.0, "kind": meta["kind"], "raw": meta["raw"]}
            elif meta["kind"] == "known":
                r["kind"] = "known"
            return r

        cpu_rows = self.q.array(self.h_cpu, nocap=True) if self.h_cpu else self._cpu_slow()
        for inst, val in cpu_rows:
            m = _INSTANCE.match(inst)
            meta = self._describe(m.group(1) if m else inst)
            if m and m.group(2):                      # Process V2 names the pid: remember it, no lookup needed later
                self._by_pid.setdefault(int(m.group(2)), meta)
            r = row(meta)
            if r is not None and val > 0:
                r["cpu"] += val / self.ncpu

        per_pid, gpu_total = gpu_engine_usage(self.q.array(self.h_engine))
        for pid, val in per_pid.items():
            r = row(self._describe_pid(pid))
            if r is not None:
                r["gpu"] += val
        for inst, val in self.q.array(self.h_procmem):
            m = re.match(r"pid_(\d+)_", inst)
            if m and val > 0:
                r = row(self._describe_pid(int(m.group(1))))
                if r is not None:
                    r["vram"] += val
        adapters = [v for _, v in self.q.array(self.h_adapter)]

        front = None
        try:
            fpid = native.foreground_pid()
            meta = self._describe_pid(fpid) if fpid else None
            front = meta["label"] if meta else None
        except Exception:
            front = None

        temp = None
        if with_temp:
            try:
                temps = [t["temp_c"] for t in native.gpu_temperatures() if t.get("vendor_id") != 0x1414 and t.get("temp_c")]
                temp = max(temps) if temps else None
            except Exception:
                temp = None

        self.count += 1
        return {"cpu_total": cpu_total, "core_max": max(cores), "gpu_total": gpu_total if self.h_engine else None,
                "vram_used": max(adapters) if adapters else None, "gpu_temp": temp, "front": front, "procs": rows}

    def memory(self) -> dict[str, float]:
        """Private memory per program right now, in bytes (the number Task Manager shows)."""
        out: dict[str, float] = {}
        rows = self.q.array(self.h_mem) if self.h_mem else []
        if not rows:
            for p in self.psutil.process_iter(["name", "memory_info"]):
                try:
                    rows.append((p.info["name"] or "", float(p.info["memory_info"].rss)))
                except Exception:
                    continue
        for inst, val in rows:
            m = _INSTANCE.match(inst)
            meta = self._describe(m.group(1) if m else inst)
            if meta and val > 0:
                out[meta["label"]] = out.get(meta["label"], 0.0) + val
        return out

    def close(self) -> None:
        try:
            self.q.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Turning samples into an answer (pure function, unit tested)
# --------------------------------------------------------------------------- #

def _pick_game(means: dict[str, dict], front_share: dict[str, float]) -> str | None:
    by_gpu = sorted(means.items(), key=lambda kv: -kv[1]["gpu"])
    for label, m in by_gpu:                                   # 1. a game the database knows
        if m["kind"] == "known" and m["gpu"] >= KNOWN_GAME_MIN_GPU:
            return label
    for label, m in by_gpu:                                   # 2. the program that was in front
        if m["kind"] in ("maybe", "front_only") and front_share.get(label, 0) >= 0.5 and m["gpu"] >= FRONT_MIN_GPU:
            return label
    for label, m in by_gpu:                                   # 3. anything hammering the GPU
        if m["kind"] == "maybe" and m["gpu"] >= ANY_MIN_GPU:
            return label
    return None


def aggregate(samples: list[dict], memory: dict[str, float] | None = None, seconds: float | None = None,
              top: int = 5) -> dict:
    """Average the samples and split the load into the game and everything else."""
    n = len(samples)
    if n == 0:
        return {"ok": False, "reason": "no samples"}
    memory = memory or {}

    means: dict[str, dict] = {}
    front_count: dict[str, int] = {}
    for s in samples:
        if s.get("front"):
            front_count[s["front"]] = front_count.get(s["front"], 0) + 1
        for label, r in (s.get("procs") or {}).items():
            m = means.setdefault(label, {"cpu": 0.0, "gpu": 0.0, "vram": 0.0, "kind": r.get("kind", "maybe"), "raw": r.get("raw")})
            m["cpu"] += r.get("cpu", 0.0) / n
            m["gpu"] += r.get("gpu", 0.0) / n
            m["vram"] = max(m["vram"], r.get("vram", 0.0))
            if r.get("kind") == "known":
                m["kind"] = "known"
    front_share = {k: v / n for k, v in front_count.items()}

    def avg(key):
        vals = [s[key] for s in samples if s.get(key) is not None]
        return (sum(vals) / len(vals)) if vals else None

    def peak(key):
        vals = [s[key] for s in samples if s.get(key) is not None]
        return max(vals) if vals else None

    cpu_total, core_max = avg("cpu_total") or 0.0, avg("core_max")
    gpu_total, gpu_peak = avg("gpu_total"), peak("gpu_total")
    vram_used, temp_max = peak("vram_used"), peak("gpu_temp")

    game_label = _pick_game(means, front_share)
    game = None
    if game_label:
        g = means[game_label]
        shown = game_label if g["kind"] == "known" else tidy_game_name(g.get("raw") or game_label)
        game = {"name": shown, "known": g["kind"] == "known", "cpu_pct": round(g["cpu"], 1), "gpu_pct": round(min(100.0, g["gpu"]), 1),
                "vram_mb": round(g["vram"] / MB), "mem_mb": round(memory.get(game_label, 0) / MB),
                "in_front_pct": round(front_share.get(game_label, 0) * 100)}

    others = {k: v for k, v in means.items() if k != game_label}

    def top_n(key: str, out_key: str, scale: float, minimum: float, digits: int, source=None):
        src = source if source is not None else {k: v[key] for k, v in others.items()}
        rows = sorted(src.items(), key=lambda kv: -kv[1])[:top]
        return [{"name": k, out_key: round(v * scale, digits)} for k, v in rows if v * scale >= minimum]

    bg_cpu = sum(v["cpu"] for v in others.values())
    bg_gpu = min(100.0, sum(v["gpu"] for v in others.values()))
    other_mem = {k: v for k, v in memory.items() if k != game_label}

    res = {
        "ok": True, "samples": n, "seconds": round(seconds if seconds is not None else n * INTERVAL),
        "detected": game is not None, "game": game,
        "cpu_total_pct": round(cpu_total, 1), "cpu_busiest_core_pct": round(core_max, 1) if core_max is not None else None,
        "gpu_total_pct": round(gpu_total, 1) if gpu_total is not None else None,
        "gpu_peak_pct": round(gpu_peak, 1) if gpu_peak is not None else None,
        "vram_used_gb": round(vram_used / GB, 2) if vram_used else None,
        "gpu_temp_max_c": round(temp_max) if temp_max else None,
        "background": {"cpu_pct": round(bg_cpu, 1), "gpu_pct": round(bg_gpu, 1),
                       "vram_mb": round(sum(v["vram"] for v in others.values()) / MB),
                       "active": sum(1 for v in others.values() if v["cpu"] >= 0.5 or v["gpu"] >= 0.5)},
        "top_cpu": top_n("cpu", "cpu_pct", 1.0, 0.3, 1),
        "top_gpu": [dict(r, vram_mb=round(others[r["name"]]["vram"] / MB)) for r in top_n("gpu", "gpu_pct", 1.0, 0.3, 1)],
        "top_vram": top_n("vram", "vram_mb", 1 / MB, 20, 0),
        "top_ram": top_n("", "mem_mb", 1 / MB, 1, 0, source=other_mem),
    }
    res["limit"], res["limit_text"] = _read_limit(res)
    return res


def _read_limit(res: dict) -> tuple[str | None, str]:
    """Plain-English read of what held the frame rate back, from the measured GPU and CPU load."""
    if not res.get("detected"):
        return None, ""
    game = res["game"]["name"]
    gpu, core = res.get("gpu_total_pct"), res.get("cpu_busiest_core_pct")
    if gpu is None:
        return None, "Windows did not report GPU usage on this PC, so the limit could not be read."
    if gpu >= 92:
        return "gpu", (f"The graphics card ran at {gpu:.0f}% in {game}, so it is the limit here. Lower resolution or "
                       "graphics settings will raise FPS. A faster CPU will not.")
    if gpu >= 80:
        return "balanced", (f"The graphics card ran at {gpu:.0f}% in {game}, close to its limit. CPU and graphics card "
                            "are fairly evenly matched in this game.")
    if core is not None and core >= 88:
        return "cpu", (f"The graphics card only ran at {gpu:.0f}% while the busiest CPU core sat near {core:.0f}%. "
                       f"The CPU is the limit in {game}, so lower graphics settings will not add much FPS.")
    return "headroom", (f"The graphics card only ran at {gpu:.0f}% in {game}, so it had room to spare. Either a frame "
                        "cap or V-Sync is on, or the CPU is holding it back.")


# --------------------------------------------------------------------------- #
# The interactive flow
# --------------------------------------------------------------------------- #

def _beep(times: int = 1) -> None:
    try:
        import winsound
        for i in range(times):
            winsound.Beep(880 if times == 1 else 1175, 220)
            if i + 1 < times:
                time.sleep(0.12)
    except Exception:
        pass


def _key() -> str | None:
    """A key press waiting in the console, or None. Never blocks."""
    try:
        import msvcrt
        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):       # arrow and function keys send two codes
                msvcrt.getwch()
                return None
            return ch
    except Exception:
        return None
    return None


def run_game_check(games: list[dict] | None = None, wait_seconds: float = 120, sample_seconds: float = 60,
                   say=print, interactive: bool = True, beep: bool = True, interval: float = INTERVAL) -> dict:
    """Wait for the user to get into a game, then sample. Returns the aggregate() result."""
    tty = bool(getattr(sys.stdout, "isatty", lambda: False)())
    keys = interactive and tty

    def status(text: str) -> None:
        if tty:
            try:
                sys.stdout.write("\r  " + text.ljust(70))
                sys.stdout.flush()
            except Exception:
                pass

    say()
    say(" In-game check")
    say("   1. Start your game now and get into a match (or any busy scene).")
    say(f"   2. Measuring starts in {wait_seconds:.0f} seconds and runs for {sample_seconds:.0f} seconds.")
    say("      One beep means it started. Two beeps mean it is done.")
    say("   3. Keep playing until the two beeps. Then the report opens by itself.")
    if keys:
        say("   Already in a match? Press Enter here to start now (you get 10 seconds")
        say("   to switch back to the game). Press S to skip this check.")
    say()

    try:
        sampler = Sampler(games)
    except Exception as exc:
        return {"ok": False, "reason": f"could not start ({type(exc).__name__})"}

    try:
        end_wait = time.monotonic() + max(0.0, wait_seconds)
        while True:
            left = end_wait - time.monotonic()
            if left <= 0:
                break
            if keys:
                ch = _key()
                if ch in ("\r", "\n"):
                    end_wait = min(end_wait, time.monotonic() + 10)
                elif ch in ("s", "S", "\x1b"):
                    status("")
                    say("\r  In-game check skipped.")
                    return {"ok": False, "skipped": True}
            status(f"Measuring starts in {left:3.0f} s   (Enter = start now, S = skip)" if keys
                   else f"Measuring starts in {left:3.0f} s")
            time.sleep(min(0.25, max(0.0, left)))

        # throw away whatever built up while waiting, so the first sample covers game time only
        sampler.sample(with_temp=False)
        if beep:
            _beep(1)
        samples: list[dict] = []
        start = time.monotonic()
        next_at = start + interval
        try:
            while True:
                now = time.monotonic()
                if now - start >= sample_seconds and samples:
                    break
                status(f"Measuring in the game: {max(0.0, sample_seconds - (now - start)):3.0f} s left. Keep playing.")
                if now >= next_at:
                    samples.append(sampler.sample(with_temp=(len(samples) % 3 == 0)))
                    next_at += interval
                    continue
                time.sleep(min(0.2, max(0.0, next_at - now)))
        except KeyboardInterrupt:
            if len(samples) < 3:
                status("")
                say("\r  In-game check stopped early.")
                return {"ok": False, "skipped": True}
        elapsed = time.monotonic() - start
        memory = sampler.memory()
        if beep:
            _beep(2)
        status("")
        result = aggregate(samples, memory, seconds=elapsed)
        if result.get("detected"):
            say(f"\r  [ok] In-game check: {result['game']['name']}, GPU {result.get('gpu_total_pct') or 0:.0f}% busy, "
                f"background programs used {result['background']['cpu_pct']:.0f}% CPU")
        else:
            say("\r  [--] In-game check: no game was detected. The report shows what was running anyway.")
        return result
    finally:
        sampler.close()
