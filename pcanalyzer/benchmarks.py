"""Live benchmark and health suite (about 40 seconds in total).

    background   what is using CPU, GPU and RAM right now (before any load)
    cpu          5 s single-core + 5 s multi-core, compared with the expected score
    thermal      temperatures where Windows exposes them, clock speed under load
    memory       RAM copy bandwidth
    storage      256 MB temporary file on the Windows drive (deleted straight away)
    network      ping, jitter, packet loss; optional download/upload speed test

Every test catches its own errors and returns {"ok": False, "error": ...} instead of
raising, so one broken sensor or a blocked network never stops the scan.
"""

from __future__ import annotations

import ctypes
import mmap
import os
import random
import re
import sys
import threading
import time

from . import cpubench, native
from .hwdb import match_cpu
from .winquery import IS_WINDOWS, cim, nvidia_smi, run_cmd, to_float

MB = 1024 * 1024
GB = 1024 ** 3

PING_TARGETS = [("Cloudflare DNS (1.1.1.1)", "1.1.1.1"), ("Google DNS (8.8.8.8)", "8.8.8.8")]
SPEEDTEST_HOST = "speed.cloudflare.com"
USER_AGENT = "PC-Spec-Analyzer/1.0 (hardware report tool)"

_IGNORED_PROCS = {"system idle process", "registry", "memory compression", "secure system", "idle"}


def _badge(value, pass_at, warn_at, higher_is_better=True) -> str:
    if value is None:
        return "info"
    if higher_is_better:
        return "pass" if value >= pass_at else "warn" if value >= warn_at else "fail"
    return "pass" if value <= pass_at else "warn" if value <= warn_at else "fail"


# --------------------------------------------------------------------------- #
# Background load: who is using the CPU, GPU and RAM right now
# --------------------------------------------------------------------------- #

_FRIENDLY = {"svchost": "Windows services (svchost)", "msmpeng": "Windows Defender (MsMpEng)",
             "dwm": "Desktop Window Manager (dwm)", "explorer": "Windows Explorer", "system": "Windows kernel (System)",
             "msedgewebview2": "Edge WebView app helper", "searchhost": "Windows Search", "searchindexer": "Windows Search indexer",
             "runtimebroker": "Windows app broker", "wmiprvse": "Windows management service (WmiPrvSE)",
             "csrss": "Windows session manager (csrss)", "audiodg": "Windows audio engine",
             "tiworker": "Windows Update installer (TiWorker)", "msedge": "Microsoft Edge", "chrome": "Google Chrome",
             "firefox": "Firefox", "opera": "Opera", "brave": "Brave", "wallpaper32": "Wallpaper Engine",
             "wallpaper64": "Wallpaper Engine", "steamwebhelper": "Steam (web helper)", "ms-teams": "Microsoft Teams",
             "vmmem": "Virtual machine / WSL (vmmem)", "vmmemwsl": "WSL (vmmem)", "nvcontainer": "NVIDIA container",
             "radeonsoftware": "AMD Software", "code": "VS Code"}


def _proc_label(name: str) -> str:
    base = re.sub(r"\.exe$", "", name or "", flags=re.I)
    return _FRIENDLY.get(base.lower(), base)


def gpu_engine_usage(rows) -> tuple[dict[int, float], float]:
    """Per-process and overall GPU use from the "GPU Engine" counters, read the way Task Manager does.

    ``rows`` is [(instance name, percent)]. A process's engines are summed per graphics adapter and
    engine type (3D, video decode, ...), and its busiest type is its usage. Overall usage is the
    busiest engine type on the busiest adapter, so a laptop's two GPUs are never added together.
    """
    per_pid: dict[int, dict[tuple, float]] = {}
    overall: dict[tuple, float] = {}
    for inst, val in rows:
        if val <= 0:
            continue
        m = re.match(r"pid_(\d+)_luid_(0x[0-9a-f]+_0x[0-9a-f]+)_.*engtype_(\w+)", inst, re.I)
        if m:
            pid, key = int(m.group(1)), (m.group(2).lower(), m.group(3))
        else:
            m = re.match(r"pid_(\d+)_.*engtype_(\w+)", inst)
            if not m:
                continue
            pid, key = int(m.group(1)), ("", m.group(2))
        engines = per_pid.setdefault(pid, {})
        engines[key] = engines.get(key, 0.0) + val
        overall[key] = overall.get(key, 0.0) + val
    return ({pid: max(engines.values()) for pid, engines in per_pid.items()},
            min(100.0, max(overall.values(), default=0.0)))


def background_snapshot(interval: float = 2.5, tick=None, top: int = 5) -> dict:
    """Sample every process for ``interval`` seconds. Names only: no paths, no command lines."""
    import psutil

    me = os.getpid()
    mine = {me}
    try:
        mine.update(c.pid for c in psutil.Process(me).children(recursive=True))
    except Exception:
        pass
    ncpu = psutil.cpu_count(logical=True) or 1

    procs = {}
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if p.info["pid"] in mine or p.info["pid"] == 0:
                continue
            p.cpu_percent(None)
            procs[p.info["pid"]] = p
        except Exception:
            continue

    q = native.PdhQuery()
    h_engine = q.add(r"\GPU Engine(*)\Utilization Percentage")
    h_procmem = q.add(r"\GPU Process Memory(*)\Dedicated Usage")
    h_adapter = q.add(r"\GPU Adapter Memory(*)\Dedicated Usage")
    q.collect()
    psutil.cpu_percent(None)

    t0 = time.perf_counter()
    while True:
        elapsed = time.perf_counter() - t0
        if elapsed >= interval:
            break
        if tick:
            tick(elapsed / interval)
        time.sleep(min(0.1, interval - elapsed))

    total_cpu = psutil.cpu_percent(None)
    q.collect()

    cpu_by, ram_by, pid_name, count = {}, {}, {}, 0
    for pid, p in procs.items():
        try:
            name = p.info["name"] or ""
            if not name or name.lower() in _IGNORED_PROCS:
                continue
            label = _proc_label(name)
            pid_name[pid] = label
            cpu = p.cpu_percent(None) / ncpu
            try:
                mem = p.memory_full_info().uss
            except Exception:
                mem = p.memory_info().rss
            count += 1
            cpu_by[label] = cpu_by.get(label, 0.0) + cpu
            ram_by[label] = ram_by.get(label, 0) + mem
        except Exception:
            continue

    per_pid, gpu_total = gpu_engine_usage(q.array(h_engine))
    gpu_by: dict[str, float] = {}
    for pid, val in per_pid.items():
        if pid in mine:
            continue
        label = pid_name.get(pid)
        if not label:
            continue
        gpu_by[label] = gpu_by.get(label, 0.0) + val
    vram_by: dict[str, float] = {}
    for inst, val in q.array(h_procmem):
        m = re.match(r"pid_(\d+)_", inst)
        if m and val > 0 and int(m.group(1)) in pid_name:
            label = pid_name[int(m.group(1))]
            vram_by[label] = vram_by.get(label, 0.0) + val
    adapters = [v for _, v in q.array(h_adapter)]
    q.close()

    def top_n(d: dict, key: str, scale=1.0, minimum=0.0, digits=1):
        rows = sorted(d.items(), key=lambda kv: -kv[1])[:top]
        return [{"name": n, key: round(v * scale, digits)} for n, v in rows if v * scale >= minimum]

    vm = psutil.virtual_memory()
    return {
        "processes": {
            "count": count,
            "top_ram": top_n(ram_by, "mem_mb", 1 / MB, 1, 0),
            "top_cpu": top_n(cpu_by, "cpu_pct", 1.0, 0.3),
            "top_gpu": [dict(r, vram_mb=round(vram_by.get(r["name"], 0) / MB))
                        for r in top_n(gpu_by, "gpu_pct", 1.0, 0.3)],
            "top_vram": top_n(vram_by, "vram_mb", 1 / MB, 20, 0),
            "cpu_total_pct": round(total_cpu, 1),
            "gpu_total_pct": round(gpu_total, 1) if h_engine else None,
            "vram_used_gb": round(max(adapters, default=0) / GB, 2) if adapters else None,
            "gpu_counters": bool(h_engine),
        },
        "memory": {
            "total_gb": round(vm.total / GB, 1),
            "available_gb": round(vm.available / GB, 1),
            "used_pct": round(vm.percent, 1),
        },
    }


# --------------------------------------------------------------------------- #
# Temperatures
# --------------------------------------------------------------------------- #

def read_temps() -> dict:
    """Best-effort temperatures in Celsius: {'cpu': float|None, 'gpu': float|None, 'cpu_source': str}."""
    out = {"cpu": None, "gpu": None, "cpu_source": "", "gpu_source": ""}
    # GPU: nvidia-smi first, then the Windows graphics kernel (works for AMD and Intel too)
    try:
        rows = nvidia_smi(["temperature.gpu"])
        vals = [to_float(r.get("temperature.gpu")) for r in rows]
        vals = [v for v in vals if v]
        if vals:
            out["gpu"], out["gpu_source"] = max(vals), "nvidia-smi"
    except Exception:
        pass
    if out["gpu"] is None:
        try:
            temps = [t["temp_c"] for t in native.gpu_temperatures() if t["vendor_id"] != 0x1414]
            if temps:
                out["gpu"], out["gpu_source"] = max(temps), "Windows GPU driver"
        except Exception:
            pass
    # CPU: a running hardware monitor exposes real sensors; otherwise fall back to ACPI thermal zones
    for ns in ("root\\LibreHardwareMonitor", "root\\OpenHardwareMonitor"):
        try:
            rows = cim("Sensor", ["Name", "SensorType", "Value", "Identifier"], namespace=ns)
        except Exception:
            rows = []
        vals = [to_float(r.get("Value")) for r in rows
                if str(r.get("SensorType")) == "Temperature" and "cpu" in str(r.get("Identifier") or "").lower()
                and re.search(r"package|tctl|tdie|core \(|cpu", str(r.get("Name") or ""), re.I)]
        vals = [v for v in vals if v and 5 < v < 130]
        if vals:
            out["cpu"], out["cpu_source"] = max(vals), "hardware monitor"
            return out
    try:
        rows = cim("Win32_PerfFormattedData_Counters_ThermalZoneInformation",
                   ["Name", "Temperature", "HighPrecisionTemperature"])
        vals = []
        for r in rows:
            hp, k = to_float(r.get("HighPrecisionTemperature")), to_float(r.get("Temperature"))
            c = (hp / 10.0 - 273.15) if hp else (k - 273.15 if k else None)
            if c is not None and 15 < c < 125:
                vals.append(c)
        if vals:
            out["cpu"], out["cpu_source"] = round(max(vals), 1), "ACPI thermal zone"
            return out
    except Exception:
        pass
    try:
        rows = cim("MSAcpi_ThermalZoneTemperature", ["CurrentTemperature"], namespace="root\\wmi")
        vals = [to_float(r.get("CurrentTemperature")) / 10.0 - 273.15 for r in rows if to_float(r.get("CurrentTemperature"))]
        vals = [v for v in vals if 15 < v < 125]
        if vals:
            out["cpu"], out["cpu_source"] = round(max(vals), 1), "ACPI thermal zone"
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------- #
# CPU benchmark
# --------------------------------------------------------------------------- #

def _run_workers(n: int, seconds: float, tick=None, sampler: native.ClockSampler | None = None,
                 cpus: list[int] | None = None) -> dict:
    """Run ``n`` benchmark processes in parallel for ``seconds``. Returns rates and clock samples.

    ``cpus`` keeps the workers on those logical CPUs (each worker pins itself).
    """
    import multiprocessing as mp

    ctx = mp.get_context("spawn")
    ready, go, out = ctx.Semaphore(0), ctx.Event(), ctx.Queue()
    procs = [ctx.Process(target=cpubench.worker, args=(ready, go, seconds, out, cpus), daemon=True) for _ in range(n)]
    for p in procs:
        p.start()
    started = 0
    deadline = time.perf_counter() + 45
    while started < n and time.perf_counter() < deadline:
        if ready.acquire(timeout=0.5):
            started += 1
    if started == 0:
        for p in procs:
            p.terminate()
        raise RuntimeError("benchmark workers did not start")

    if sampler:
        sampler.mark()
    go.set()
    t0 = time.perf_counter()
    samples: list[tuple[float, dict]] = []
    while True:
        elapsed = time.perf_counter() - t0
        if elapsed >= seconds:
            break
        time.sleep(min(0.5, max(0.05, seconds - elapsed)))
        if sampler:
            s = sampler.sample()
            if s:
                samples.append((time.perf_counter() - t0, s))
        if tick:
            tick(min(1.0, (time.perf_counter() - t0) / seconds))

    results = []
    for _ in range(started):
        try:
            results.append(out.get(timeout=10))
        except Exception:
            break
    for p in procs:
        p.join(timeout=2)
        if p.is_alive():
            p.terminate()
    good = [r for r in results if r and r[0] > 0 and r[1] > 0]
    if not good:
        raise RuntimeError("benchmark workers returned no results")
    def steady(units, elapsed, slices):
        # mean of the best 60% of half-second slices: ignores moments another program butted in
        if len(slices) < 3:
            return units / elapsed
        keep = sorted(slices, reverse=True)[:max(2, int(len(slices) * 0.6 + 0.5))]
        return sum(keep) / len(keep)

    rate = sum(steady(r[0], r[1], r[3] if len(r) > 3 else []) for r in good)
    first = sum(r[2] / (r[1] / 2.0) for r in good)
    second = sum((r[0] - r[2]) / (r[1] / 2.0) for r in good)
    return {"rate": rate, "average_rate": sum(r[0] / r[1] for r in good), "workers": len(good), "samples": samples,
            "sustain": (second / first) if first > 0 else 1.0}


def core_groups(logical: int, physical: int) -> list[list[int]]:
    """Logical CPUs grouped by physical core, fast cores only.

    Windows numbers the two threads of a core next to each other (0+1, 2+3, ...). On Intel hybrid chips
    the P-cores (two threads each) come first and the E-cores (one thread each) after them; the E-cores
    are left out because a single-core score is meant to come from a fast core.
    """
    if logical <= 0 or physical <= 0 or logical > 2 * physical or logical < physical:
        return []
    if logical == physical:
        return [[i] for i in range(logical)]
    return [[2 * i, 2 * i + 1] for i in range(logical - physical)]


def quiet_cpus(groups: list[list[int]], load: list[float], busy_pct: float = 20.0) -> list[int] | None:
    """Logical CPUs of the cores no other program is using, from per-CPU load in percent.

    None when every core is quiet (nothing to avoid) or the numbers do not fit together.
    """
    if not groups or len(load) < max(c for g in groups for c in g) + 1:
        return None
    use = lambda g: sum(load[c] for c in g)
    quiet = [g for g in groups if use(g) < busy_pct] or [min(groups, key=use)]
    if len(quiet) == len(groups) and sum(len(g) for g in groups) == len(load):
        return None
    return sorted(c for g in quiet for c in g)


def _single_core(seconds: float, tick=None, sampler: native.ClockSampler | None = None) -> dict:
    """Single-core test in two halves; the better half counts.

    The first half runs wherever Windows puts it. A program that keeps one CPU thread busy (a stuck
    updater, for example) can share that physical core and cut the score by a third or more, which
    reads as a slow or broken CPU. So the second half runs only on cores nothing else is using.
    Background programs can only make a score lower, never higher, so keeping the better half is fair.
    """
    import psutil

    half = seconds / 2.0
    first = _run_workers(1, half, (lambda f: tick(f / 2)) if tick else None, sampler)
    runs, samples = [first["rate"]], list(first["samples"])
    try:
        load = psutil.cpu_percent(interval=0.4, percpu=True)
        cpus = quiet_cpus(core_groups(psutil.cpu_count(logical=True) or 0, psutil.cpu_count(logical=False) or 0), load)
        second = _run_workers(1, half, (lambda f: tick(0.5 + f / 2)) if tick else None, sampler, cpus)
        runs.append(second["rate"])
        samples += second["samples"]
    except Exception:
        pass
    return {"rate": max(runs), "runs": runs, "samples": samples}


def cpu_benchmark(system: dict, db: dict, seconds: float = 5.0, tick_single=None, tick_multi=None,
                  on_stage=None) -> dict:
    """Single-core and multi-core tests. ``on_stage(name)`` is called before 'single' and 'multi'."""
    cpu = system.get("cpu") or {}
    threads = int(cpu.get("threads") or os.cpu_count() or 1)
    base = cpu.get("base_ghz")
    cal = db.get("calibration") or {}
    sampler = native.ClockSampler()
    res: dict = {"ok": True, "seconds": seconds, "threads_used": threads}
    try:
        if on_stage:
            on_stage("single")
        st = _single_core(seconds, tick_single, sampler)
        if on_stage:
            on_stage("multi", st["rate"])
        mt = _run_workers(threads, seconds, tick_multi, sampler)
    except Exception as exc:
        sampler.close()
        return {"ok": False, "error": f"CPU benchmark could not run ({type(exc).__name__})"}
    sampler.close()

    res["single_raw"], res["multi_raw"] = round(st["rate"], 2), round(mt["rate"], 2)
    res["single_runs"] = [round(r, 2) for r in st["runs"]]
    res["scaling"] = round(mt["rate"] / st["rate"], 2) if st["rate"] else None
    res["sustain_ratio"] = round(mt["sustain"], 3)

    st_cal, mt_cal = cal.get("st_raw_per_index"), cal.get("mt_raw_per_index")
    if st_cal and mt_cal:
        res["single_index"] = round(st["rate"] / st_cal, 1)
        res["multi_index"] = round(mt["rate"] / mt_cal, 1)
        res["single_points"] = int(round(res["single_index"] * 10))
        res["multi_points"] = int(round(res["multi_index"] * 10))

    if base:
        peaks = [s["max_core"] for _, s in st["samples"]]
        if peaks:
            res["peak_ghz_single"] = round(base * max(peaks) / 100.0, 2)
        totals = [(t, s["total"]) for t, s in mt["samples"]]
        if totals:
            res["avg_ghz_multi"] = round(base * sum(v for _, v in totals) / len(totals) / 100.0, 2)
            early = [v for t, v in totals if t <= seconds * 0.4] or [totals[0][1]]
            late = [v for t, v in totals if t >= seconds * 0.7] or [totals[-1][1]]
            res["clock_start_ghz"] = round(base * max(early) / 100.0, 2)
            res["clock_end_ghz"] = round(base * (sum(late) / len(late)) / 100.0, 2)

    entry = match_cpu(cpu.get("name") or "", db, cpu.get("cores"), cpu.get("threads"),
                      is_laptop=(system.get("system") or {}).get("form_factor") == "laptop",
                      wmi_socket=cpu.get("socket"))
    if entry.get("source") == "database" and res.get("single_index"):
        res["expected_single_points"] = int(round(entry["st"] * 10))
        res["expected_multi_points"] = int(round(entry["mt"] * 10))
        res["single_pct"] = round(res["single_index"] / entry["st"], 3)
        res["multi_pct"] = round(res["multi_index"] / entry["mt"], 3)
        res["single_badge"] = _badge(res["single_pct"], 0.86, 0.72)
        res["multi_badge"] = _badge(res["multi_pct"], 0.80, 0.64)
    else:
        res["single_badge"] = res["multi_badge"] = "info"
    return res


def thermal_check(cpu_res: dict, idle: dict, loaded: dict) -> dict:
    """Combine temperatures with the clock and score behaviour seen during the multi-core test."""
    out = {
        "cpu_idle_c": idle.get("cpu"), "cpu_load_c": loaded.get("cpu"), "cpu_source": loaded.get("cpu_source") or idle.get("cpu_source"),
        "gpu_c": loaded.get("gpu") or idle.get("gpu"), "gpu_source": loaded.get("gpu_source") or idle.get("gpu_source"),
        "gpu_load_c": None, "throttling": False, "reason": "",
        "clock_start_ghz": cpu_res.get("clock_start_ghz"), "clock_end_ghz": cpu_res.get("clock_end_ghz"),
        "sustain_ratio": cpu_res.get("sustain_ratio"),
    }
    if out["gpu_c"] and out["gpu_c"] >= 85:
        out["gpu_load_c"] = out["gpu_c"]   # hot even though this scan does not load the GPU
    reasons = []
    t = out["cpu_load_c"]
    if t is not None and t >= 95:
        reasons.append(f"the CPU reached {t:.0f}°C under a 5 second load")
    start, end = out["clock_start_ghz"], out["clock_end_ghz"]
    sustain = out["sustain_ratio"] or 1.0
    if start and end and end < start * 0.87 and sustain < 0.93:
        reasons.append(f"the CPU clock fell from {start:.1f} to {end:.1f} GHz within seconds of full load")
    elif sustain < 0.85:
        reasons.append(f"multi-core speed dropped {100 - sustain * 100:.0f}% within seconds of full load")
    if reasons:
        out["throttling"] = True
        out["reason"] = " and ".join(reasons)
    hot = max([v for v in (out["cpu_load_c"], out["gpu_load_c"]) if v] or [0])
    out["badge"] = "fail" if out["throttling"] else "warn" if hot >= 85 else (
        "pass" if (out["cpu_load_c"] or out["clock_end_ghz"]) else "info")
    return out


# --------------------------------------------------------------------------- #
# RAM
# --------------------------------------------------------------------------- #

def ram_benchmark(seconds: float = 1.5, ddr: str | None = None, tick=None) -> dict:
    try:
        import psutil
        avail = psutil.virtual_memory().available
    except Exception:
        avail = 2 * GB
    size = 128 * MB if avail > 1.5 * GB else 32 * MB
    try:
        src, dst = mmap.mmap(-1, size), mmap.mmap(-1, size)
    except Exception as exc:
        return {"ok": False, "error": f"could not allocate test memory ({type(exc).__name__})"}
    try:
        a = ctypes.addressof(ctypes.c_char.from_buffer(src))
        b = ctypes.addressof(ctypes.c_char.from_buffer(dst))
        ctypes.memset(a, 0x5A, size)
        ctypes.memset(b, 0x00, size)
        copied, best = 0, 0.0
        t0 = time.perf_counter()
        while True:
            t1 = time.perf_counter()
            ctypes.memmove(b, a, size)
            dt = time.perf_counter() - t1
            copied += size
            best = max(best, size / dt if dt > 0 else 0)
            elapsed = time.perf_counter() - t0
            if tick:
                tick(min(1.0, elapsed / seconds))
            if elapsed >= seconds:
                break
        avg = copied / (time.perf_counter() - t0)
    finally:
        del a, b
        try:
            src.close()
            dst.close()
        except Exception:
            pass
    gbps = round(avg / GB, 1)
    old = ddr in ("DDR3", "DDR2", "LPDDR3")
    return {"ok": True, "copy_gbps": gbps, "peak_gbps": round(best / GB, 1), "block_mb": size // MB,
            "badge": _badge(gbps, 4.5 if old else 7.0, 2.8 if old else 4.5)}


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #

_GENERIC_WRITE, _GENERIC_READ = 0x40000000, 0x80000000
_CREATE_ALWAYS = 2
_FLAG_NO_BUFFERING, _FLAG_DELETE_ON_CLOSE, _FLAG_WRITE_THROUGH = 0x20000000, 0x04000000, 0x80000000
_INVALID_HANDLE = ctypes.c_void_p(-1).value


def _test_dir(os_letter: str) -> str | None:
    import tempfile
    for cand in (tempfile.gettempdir(), os.environ.get("LOCALAPPDATA"), os.environ.get("PUBLIC"),
                 f"{os_letter}:\\"):
        if cand and os.path.isdir(cand) and os.path.abspath(cand)[:1].upper() == os_letter and os.access(cand, os.W_OK):
            return cand
    return None


def storage_benchmark(system: dict, size_mb: int = 256, random_seconds: float = 2.5, tick=None) -> dict:
    """Sequential and random 4K speed of the Windows drive using a temporary file (always deleted)."""
    if not IS_WINDOWS:
        return {"ok": False, "error": "Windows only"}
    os_letter = (os.environ.get("SystemDrive") or "C:")[:1].upper()
    drive = next((d for d in system.get("storage") or [] if d.get("is_os")), None) or {}
    folder = _test_dir(os_letter)
    if not folder:
        return {"ok": False, "error": "no writable folder on the Windows drive"}
    try:
        import shutil
        free = shutil.disk_usage(folder).free
    except Exception:
        free = 0
    if free < (size_mb + 768) * MB:
        return {"ok": False, "error": "skipped: less than 1 GB free on the Windows drive"}

    path = os.path.join(folder, f"pcsa_speedtest_{os.getpid()}.tmp")
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    for fn in (k32.WriteFile, k32.ReadFile):
        fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        fn.restype = ctypes.c_int
    k32.SetFilePointerEx.argtypes = [ctypes.c_void_p, ctypes.c_int64, ctypes.c_void_p, ctypes.c_uint32]
    k32.SetFilePointerEx.restype = ctypes.c_int
    k32.FlushFileBuffers.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]

    handle = k32.CreateFileW(path, _GENERIC_READ | _GENERIC_WRITE, 0, None, _CREATE_ALWAYS,
                             _FLAG_NO_BUFFERING | _FLAG_DELETE_ON_CLOSE | _FLAG_WRITE_THROUGH, None)
    if not handle or handle == _INVALID_HANDLE:
        return {"ok": False, "error": "could not create the temporary test file"}

    block = 1 * MB
    buf = mmap.mmap(-1, block)                      # page-aligned, as unbuffered I/O requires
    buf.write(os.urandom(block))
    addr = ctypes.addressof(ctypes.c_char.from_buffer(buf))
    done = ctypes.c_uint32(0)
    res: dict = {"ok": True, "size_mb": size_mb, "drive": drive.get("model"), "drive_type": drive.get("type")}
    phases = 4.0

    def progress(phase: int, frac: float) -> None:
        if tick:
            tick((phase + max(0.0, min(1.0, frac))) / phases)

    try:
        # 1. sequential write
        t0 = time.perf_counter()
        for i in range(size_mb):
            if not k32.WriteFile(handle, addr, block, ctypes.byref(done), None) or done.value != block:
                raise OSError("write failed")
            if i % 16 == 0:
                progress(0, i / size_mb)
        k32.FlushFileBuffers(handle)
        res["seq_write_mbps"] = round(size_mb / (time.perf_counter() - t0), 0)

        # 2. sequential read
        k32.SetFilePointerEx(handle, 0, None, 0)
        t0 = time.perf_counter()
        for i in range(size_mb):
            if not k32.ReadFile(handle, addr, block, ctypes.byref(done), None) or done.value != block:
                raise OSError("read failed")
            if i % 16 == 0:
                progress(1, i / size_mb)
        res["seq_read_mbps"] = round(size_mb / (time.perf_counter() - t0), 0)

        # 3 + 4. random 4K read then write, one request at a time (queue depth 1)
        rng = random.Random(1234)
        slots = size_mb * MB // 4096
        for phase, name, fn in ((2, "rand_read", k32.ReadFile), (3, "rand_write", k32.WriteFile)):
            ops = 0
            t0 = time.perf_counter()
            while True:
                k32.SetFilePointerEx(handle, rng.randrange(slots) * 4096, None, 0)
                if not fn(handle, addr, 4096, ctypes.byref(done), None):
                    raise OSError("random I/O failed")
                ops += 1
                if ops % 64 == 0:
                    el = time.perf_counter() - t0
                    progress(phase, el / random_seconds)
                    if el >= random_seconds:
                        break
                    if ops >= 4_000_000:
                        break
            el = time.perf_counter() - t0
            res[f"{name}_iops"] = int(ops / el)
            res[f"{name}_mbps"] = round(ops * 4096 / MB / el, 1)
    except Exception as exc:
        res = {"ok": False, "error": f"storage test failed ({type(exc).__name__})"}
    finally:
        del addr
        try:
            buf.close()
        except Exception:
            pass
        k32.CloseHandle(handle)                     # FILE_FLAG_DELETE_ON_CLOSE removes the file here
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass
    if not res.get("ok"):
        return res

    res["file_deleted"] = not os.path.exists(path)
    kind = str(drive.get("type") or "")
    if "NVMe" in kind:
        limits = {"seq_read": (1500, 700), "seq_write": (900, 400), "rand_read": (30, 15), "rand_write": (40, 15)}
    elif "HDD" in kind:
        limits = {"seq_read": (90, 45), "seq_write": (80, 40), "rand_read": (0.4, 0.2), "rand_write": (0.6, 0.2)}
    else:
        limits = {"seq_read": (380, 200), "seq_write": (300, 150), "rand_read": (18, 8), "rand_write": (25, 10)}
    res["badges"] = {k: _badge(res.get(f"{k}_mbps"), *v) for k, v in limits.items()}
    order = {"fail": 0, "warn": 1, "pass": 2, "info": 3}
    res["badge"] = min(res["badges"].values(), key=lambda b: order[b])
    return res


# --------------------------------------------------------------------------- #
# Network latency
# --------------------------------------------------------------------------- #

def _ping_exe(ip: str, count: int) -> list[float | None]:
    out = run_cmd(["ping", "-n", str(count), "-w", "1000", ip], timeout=count * 2 + 5)
    times = [float(m.group(1)) for m in re.finditer(r"[=<]\s*(\d+)\s*ms\b.*?TTL", out, re.I)]
    return times + [None] * max(0, count - len(times)) if out else []


def _ping_stats(name: str, kind: str, rtts: list[float | None], host: str | None = None) -> dict:
    sent = len(rtts)
    good = [r for r in rtts if r is not None]
    res = {"name": name, "kind": kind, "sent": sent, "received": len(good)}
    if host:
        res["host"] = host
    if not sent:
        res.update(ok=False, loss_pct=None, avg_ms=None, jitter_ms=None)
        return res
    res["ok"] = bool(good)
    res["loss_pct"] = round((sent - len(good)) / sent * 100, 1)
    if good:
        res["avg_ms"] = round(sum(good) / len(good), 1)
        res["min_ms"], res["max_ms"] = round(min(good), 1), round(max(good), 1)
        diffs = [abs(good[i] - good[i - 1]) for i in range(1, len(good))]
        res["jitter_ms"] = round(sum(diffs) / len(diffs), 1) if diffs else 0.0
    else:
        res["avg_ms"] = res["jitter_ms"] = None
    if kind == "internet":
        order = {"fail": 0, "warn": 1, "pass": 2, "info": 3}
        badges = [_badge(res["avg_ms"], 45, 90, False), _badge(res["jitter_ms"], 6, 15, False),
                  _badge(res["loss_pct"], 0, 2.5, False)]
        res["badge"] = min(badges, key=lambda b: order[b]) if good else "fail"
    else:
        res["badge"] = _badge(res["avg_ms"], 5, 20, False) if good else "info"
    return res


def ping_test(count: int = 10, gateway: str | None = None, tick=None) -> dict:
    """Ping 1.1.1.1, 8.8.8.8 and the router in parallel. The router address is never returned."""
    jobs = [(name, "internet", ip) for name, ip in PING_TARGETS]
    if gateway:
        jobs.append(("Your router", "router", gateway))
    results: dict[int, list] = {}

    def run(i: int, ip: str) -> None:
        rtts = native.icmp_ping(ip, count=count)
        results[i] = rtts if rtts else _ping_exe(ip, count)

    threads = [threading.Thread(target=run, args=(i, ip), daemon=True) for i, (_, _, ip) in enumerate(jobs)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    budget = count * 1.3 + 4
    while any(t.is_alive() for t in threads) and time.perf_counter() - t0 < budget:
        if tick:
            tick(min(0.95, (time.perf_counter() - t0) / (count * 0.25 + 1)))
        time.sleep(0.1)
    targets = [_ping_stats(name, kind, results.get(i, []), host=ip if kind == "internet" else None)
               for i, (name, kind, ip) in enumerate(jobs)]
    internet = [t for t in targets if t["kind"] == "internet"]
    return {"ok": any(t.get("ok") for t in internet), "targets": targets,
            "online": any(t.get("ok") for t in internet)}


# --------------------------------------------------------------------------- #
# Internet speed test (Cloudflare)
# --------------------------------------------------------------------------- #

class _Meter:
    def __init__(self) -> None:
        self.bytes = 0
        self.lock = threading.Lock()
        self.errors = 0

    def add(self, n: int) -> None:
        with self.lock:
            self.bytes += n


def _measure(meter: _Meter, threads: list[threading.Thread], seconds: float, cap_bytes: int,
             stop: threading.Event, tick=None, ramp: float = 1.0) -> tuple[float | None, int]:
    """Watch the shared byte counter; return (Mbps over the steady window, total bytes)."""
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    timeline: list[tuple[float, int]] = []
    while True:
        time.sleep(0.1)
        el = time.perf_counter() - t0
        timeline.append((el, meter.bytes))
        if tick:
            tick(min(1.0, el / seconds))
        if el >= seconds or meter.bytes >= cap_bytes or not any(t.is_alive() for t in threads):
            break
    stop.set()
    total = meter.bytes
    moving = [(t, b) for t, b in timeline if b > 0]
    if len(moving) < 3:
        return None, total
    first_t = moving[0][0]
    window = [(t, b) for t, b in moving if t >= first_t + ramp] or moving[len(moving) // 2:]
    if len(window) < 2:
        window = moving
    (ta, ba), (tb, bb) = window[0], window[-1]
    if tb - ta <= 0.2 or bb <= ba:
        (ta, ba), (tb, bb) = moving[0], moving[-1]
        if tb - ta <= 0:
            return None, total
    return (bb - ba) * 8 / (tb - ta) / 1e6, total


def speed_test(down_seconds: float = 6.0, up_seconds: float = 5.0, tick=None) -> dict:
    """Download and upload speed against Cloudflare's public speed test endpoints."""
    import http.client
    import ssl

    try:
        ctx = ssl.create_default_context()
    except Exception as exc:
        return {"ok": False, "error": f"TLS setup failed ({type(exc).__name__})"}
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    res: dict = {"ok": False, "server": "Cloudflare"}

    # ---- download ---------------------------------------------------------
    meter, stop = _Meter(), threading.Event()

    def down() -> None:
        while not stop.is_set():
            conn = None
            try:
                conn = http.client.HTTPSConnection(SPEEDTEST_HOST, timeout=8, context=ctx)
                conn.request("GET", "/__down?bytes=25000000", headers=headers)
                r = conn.getresponse()
                if r.status != 200:
                    meter.errors += 1
                    return
                while not stop.is_set():
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    meter.add(len(chunk))
            except Exception:
                meter.errors += 1
                return
            finally:
                try:
                    if conn:
                        conn.close()
                except Exception:
                    pass

    mbps, used = _measure(meter, [threading.Thread(target=down, daemon=True) for _ in range(4)],
                          down_seconds, 250 * MB, stop, (lambda f: tick(f * 0.55)) if tick else None)
    if mbps is None:
        res["error"] = "no response from the speed test server"
        return res
    res.update(ok=True, download_mbps=round(mbps, 1), download_mb=round(used / MB))

    # ---- upload -----------------------------------------------------------
    meter, stop = _Meter(), threading.Event()
    payload = os.urandom(64 * 1024)

    def up() -> None:
        size = 1 * MB
        while not stop.is_set():
            conn = None
            try:
                conn = http.client.HTTPSConnection(SPEEDTEST_HOST, timeout=8, context=ctx)
                sent_here = 0
                t1 = time.perf_counter()

                def body():
                    nonlocal sent_here
                    while sent_here < size:
                        if stop.is_set():
                            raise ConnectionAbortedError
                        sent_here += len(payload)
                        meter.add(len(payload))
                        yield payload

                conn.request("POST", "/__up", body=body(),
                             headers=dict(headers, **{"Content-Type": "application/octet-stream",
                                                      "Content-Length": str(((size + len(payload) - 1) // len(payload)) * len(payload))}))
                r = conn.getresponse()
                r.read()
                if r.status >= 400:
                    meter.errors += 1
                    return
                dt = max(0.05, time.perf_counter() - t1)
                size = int(min(25 * MB, max(256 * 1024, size * 1.5 / dt)))
            except Exception:
                if not stop.is_set():
                    meter.errors += 1
                return
            finally:
                try:
                    if conn:
                        conn.close()
                except Exception:
                    pass

    mbps, used = _measure(meter, [threading.Thread(target=up, daemon=True) for _ in range(3)],
                          up_seconds, 80 * MB, stop, (lambda f: tick(0.55 + f * 0.45)) if tick else None)
    if mbps is not None:
        res.update(upload_mbps=round(mbps, 1), upload_mb=round(used / MB))
    res["download_badge"] = _badge(res.get("download_mbps"), 25, 10)
    res["upload_badge"] = _badge(res.get("upload_mbps"), 5, 2)
    return res


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #

STAGES = [("Background programs", 3), ("CPU single-core", 6), ("CPU multi-core", 7), ("Memory speed", 2),
          ("Drive speed", 9), ("Ping and packet loss", 3), ("Internet speed", 12)]


def run_all(system: dict, db: dict, progress=None, quick: bool = False, speedtest: bool = True,
            gateway: str | None = None) -> dict:
    """Run the whole suite. ``progress`` is a progress.Progress (or None)."""
    cpu_s = 2.0 if quick else 5.0

    def start(label):
        if progress:
            progress.start(label)

    def tick(frac):
        if progress:
            progress.tick(frac)

    def done(text="", status="ok"):
        if progress:
            progress.done(text, status)

    def status_of(badge):
        return {"pass": "ok", "warn": "warn", "fail": "fail"}.get(badge, "ok")

    bench: dict = {}

    # 1. background -----------------------------------------------------------
    start("Background programs")
    idle_temps = {}
    try:
        idle_temps = read_temps()
        snap = background_snapshot(1.2 if quick else 2.5, tick)
        bench["processes"], bench["memory"] = snap["processes"], snap["memory"]
        done(f"{snap['processes']['count']} running, RAM {snap['memory']['used_pct']:.0f}% used")
    except Exception as exc:
        bench["processes"], bench["memory"] = {"error": type(exc).__name__}, {}
        done("could not read the process list", "skip")

    # 2 + 3. CPU ----------------------------------------------------------------
    st_cal = (db.get("calibration") or {}).get("st_raw_per_index")

    def on_stage(which, single_rate=None):
        if which == "multi":
            done(f"{single_rate / st_cal * 10:.0f} pts" if (single_rate and st_cal) else
                 (f"{single_rate:.0f} units per second" if single_rate else ""))
            start("CPU multi-core")
        else:
            start("CPU single-core")

    cpu_res = cpu_benchmark(system, db, cpu_s, tick, tick, on_stage)
    bench["cpu"] = cpu_res
    loaded_temps = {}
    try:
        loaded_temps = read_temps()
    except Exception:
        pass
    if cpu_res.get("ok"):
        if cpu_res.get("multi_points"):
            pct = f" ({cpu_res['multi_pct'] * 100:.0f}% of expected)" if cpu_res.get("multi_pct") else ""
            done(f"{cpu_res['multi_points']} pts{pct}", status_of(cpu_res.get("multi_badge")))
        else:
            done(f"{cpu_res['multi_raw']:.0f} units per second")
    else:
        done(cpu_res.get("error", "failed"), "skip")
    bench["thermal"] = thermal_check(cpu_res if cpu_res.get("ok") else {}, idle_temps, loaded_temps)

    # 4. RAM ----------------------------------------------------------------------
    start("Memory speed")
    try:
        ram = ram_benchmark(0.8 if quick else 1.5, (system.get("ram") or {}).get("ddr"), tick)
    except Exception as exc:
        ram = {"ok": False, "error": type(exc).__name__}
    bench["ram"] = ram
    done(f"{ram['copy_gbps']} GB/s copy" if ram.get("ok") else ram.get("error", "failed"),
         status_of(ram.get("badge")) if ram.get("ok") else "skip")

    # 5. storage ------------------------------------------------------------------
    start("Drive speed")
    try:
        sto = storage_benchmark(system, 128 if quick else 256, 1.0 if quick else 2.5, tick)
    except Exception as exc:
        sto = {"ok": False, "error": type(exc).__name__}
    bench["storage"] = sto
    done(f"read {sto['seq_read_mbps']:.0f} MB/s, write {sto['seq_write_mbps']:.0f} MB/s" if sto.get("ok")
         else sto.get("error", "failed"), status_of(sto.get("badge")) if sto.get("ok") else "skip")

    # 6. ping ---------------------------------------------------------------------
    start("Ping and packet loss")
    try:
        net = ping_test(5 if quick else 10, gateway, tick)
    except Exception as exc:
        net = {"ok": False, "targets": [], "online": False, "error": type(exc).__name__}
    bench["network"] = net
    best = min((t for t in net.get("targets", []) if t["kind"] == "internet" and t.get("avg_ms") is not None),
               key=lambda t: t["avg_ms"], default=None)
    if best:
        done(f"{best['avg_ms']:.0f} ms, jitter {best['jitter_ms']:.1f} ms, loss {best['loss_pct']:.0f}%",
             status_of(best.get("badge")))
    else:
        done("no reply (offline or pings blocked)", "skip")

    # 7. speed test -----------------------------------------------------------------
    start("Internet speed")
    if not speedtest:
        bench["speed"] = {"ok": False, "skipped": True, "error": "skipped (--no-speedtest)"}
        done("skipped", "skip")
    elif not net.get("online"):
        bench["speed"] = {"ok": False, "skipped": True, "error": "skipped: no internet connection found"}
        done("skipped (offline)", "skip")
    else:
        try:
            spd = speed_test(3.0 if quick else 6.0, 2.5 if quick else 5.0, tick)
        except Exception as exc:
            spd = {"ok": False, "error": type(exc).__name__}
        bench["speed"] = spd
        if spd.get("ok"):
            up = f", up {spd['upload_mbps']:.0f} Mbps" if spd.get("upload_mbps") is not None else ""
            done(f"down {spd['download_mbps']:.0f} Mbps{up}", status_of(spd.get("download_badge")))
        else:
            done(spd.get("error", "failed"), "skip")
    if progress:
        progress.finish()
    return bench
