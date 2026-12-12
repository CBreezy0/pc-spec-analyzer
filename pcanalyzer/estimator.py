"""Offline FPS estimator. No game is ever launched.

Model, per game / preset / resolution:

    gpu_limit = preset.gpu_fps * (gpu_score/100)^gpu_exp * (pixels/1080p pixels)^-res_exp
    cpu_limit = game.cpu_fps  * preset.cpu_scale * (cpu_game/100)^cpu_exp
    avg       = (gpu_limit^-p + cpu_limit^-p)^(-1/p)        (smooth minimum, p = 3)
    1% low    = avg * low_ratio * penalties

``gpu_fps`` is what a GeForce RTX 3060 (score 100) does at 1080p when the CPU is not
in the way; ``cpu_fps`` is what a Ryzen 5 5600X (index 100) can feed when the GPU is
not in the way. Live benchmark results scale the scores through ``Profile`` multipliers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from .hwdb import match_cpu, match_gpu

STD_RES = [("720p", 1280, 720), ("1080p", 1920, 1080), ("1440p", 2560, 1440), ("4K", 3840, 2160)]
COMPARE_RES = [("1080p", 1920, 1080), ("1440p", 2560, 1440), ("4K", 3840, 2160)]
BLEND_P = 3.0


def res_label(w: int, h: int) -> str:
    for label, a, b in STD_RES:
        if (w, h) == (a, b):
            return label
    return f"{w}x{h}"


def round_fps(v: float) -> int:
    if v >= 100:
        return int(round(v / 5.0) * 5)
    return int(round(v))


@dataclass
class Profile:
    """Everything the estimator needs to know about one PC."""

    cpu: dict
    gpu: dict
    ram_gb: float = 16.0
    vram_gb: float | None = None
    cpu_mult: float = 1.0
    gpu_mult: float = 1.0
    low_mult: float = 1.0
    hdd: bool = False
    native: tuple = (1920, 1080)
    refresh_hz: int = 60
    is_laptop: bool = False
    adjustments: list = field(default_factory=list)

    def effective_vram(self) -> float:
        if self.gpu.get("integrated"):
            shared = min(self.ram_gb * 0.4, 8.0)
            return max(self.vram_gb or 0.0, shared)
        return float(self.vram_gb or self.gpu.get("vram") or 4.0)

    def with_changes(self, **kw) -> "Profile":
        return replace(self, **kw)


# --------------------------------------------------------------------------- #
# Building a profile from detected hardware + live benchmark results
# --------------------------------------------------------------------------- #

def pick_gaming_gpu(system: dict, db: dict, is_laptop: bool) -> tuple[dict | None, dict]:
    """Choose the GPU games would use: the fastest non-virtual adapter."""
    best: tuple[float, dict | None, dict] | None = None
    for g in system.get("gpus") or []:
        if g.get("type") == "virtual":
            continue
        m = match_gpu(g.get("name") or "", db, g.get("vram_gb"), is_laptop, g.get("type"))
        g["db"] = m
        if best is None or m["score"] > best[0]:
            best = (m["score"], g, m)
    if best is None:
        return None, {"key": None, "name": "Unknown graphics", "score": 8.0, "vram": None,
                      "integrated": True, "laptop": is_laptop, "source": "estimated",
                      "basis": "no graphics adapter detected"}
    return best[1], best[2]


def build_profile(system: dict, bench: dict | None, db: dict) -> Profile:
    bench = bench or {}
    sysinfo = system.get("system") or {}
    is_laptop = sysinfo.get("form_factor") == "laptop"

    cpu = system.get("cpu") or {}
    bcpu = bench.get("cpu") or {}
    cpu_m = match_cpu(cpu.get("name") or "", db, cpu.get("cores"), cpu.get("threads"),
                      bcpu.get("single_index"), bcpu.get("multi_index"), is_laptop, cpu.get("socket"))
    cpu["db"] = cpu_m

    gpu_hw, gpu_m = pick_gaming_gpu(system, db, is_laptop)
    vram = (gpu_hw or {}).get("vram_gb") or gpu_m.get("vram")

    ram = system.get("ram") or {}
    total = float(ram.get("total_gb") or 16.0)

    native, hz = (1920, 1080), 60
    displays = system.get("displays") or []
    primary = next((d for d in displays if d.get("primary")), displays[0] if displays else None)
    if primary and primary.get("width") and primary.get("height"):
        native = (int(primary["width"]), int(primary["height"]))
        hz = int(primary.get("hz") or 60)

    prof = Profile(cpu=cpu_m, gpu=gpu_m, ram_gb=total, vram_gb=vram, native=native,
                   refresh_hz=hz, is_laptop=is_laptop)
    igpu = bool(gpu_m.get("integrated"))

    def adj(label: str, detail: str) -> None:
        prof.adjustments.append({"label": label, "detail": detail})

    # --- RAM configuration -------------------------------------------------
    if ram.get("channel") == "single":
        prof.cpu_mult *= 0.88
        prof.low_mult *= 0.90
        if igpu:
            prof.gpu_mult *= 0.62
            adj("Single-channel RAM", "integrated graphics lose about 40% of their speed, CPU-limited FPS -12%")
        else:
            adj("Single-channel RAM", "CPU-limited FPS -12%, weaker 1% lows")
    speed, ddr = ram.get("speed_mts"), ram.get("ddr")
    slow = None
    if speed and ddr == "DDR4":
        slow = 0.93 if speed <= 2400 else 0.96 if speed <= 2666 else None
    elif speed and ddr == "DDR5":
        slow = 0.95 if speed <= 4800 else None
    if slow:
        prof.cpu_mult *= slow
        if igpu:
            prof.gpu_mult *= 0.92
        adj(f"RAM running at {speed} MT/s", f"CPU-limited FPS {round((slow - 1) * 100)}%")
    if total < 7.5:
        prof.cpu_mult *= 0.90
        prof.low_mult *= 0.70
        adj(f"Only {total:.0f} GB of RAM", "heavy stutter risk, FPS -10%, 1% lows -30%")
    elif total < 15.5:
        prof.low_mult *= 0.88
        adj(f"Only {total:.0f} GB of RAM", "1% lows -12% in modern games")

    # --- Live CPU benchmark vs baseline -----------------------------------
    counted = False
    sp = bcpu.get("single_pct")
    # Same line as the benchmark's pass mark (86%): a score that passes never costs FPS.
    if cpu_m.get("source") == "database" and sp is not None and sp < 0.86:
        f = max(0.55, min(1.0, sp / 0.95))
        prof.cpu_mult *= f
        counted = True
        adj("CPU scored below its baseline",
            f"single-core at {sp * 100:.0f}% of expected, CPU-limited FPS {round((f - 1) * 100)}%")
    thermal = bench.get("thermal") or {}
    if thermal.get("throttling") and not counted:
        prof.cpu_mult *= 0.90
        counted = True
        adj("Thermal throttling detected", "CPU-limited FPS -10%")

    # --- Power state --------------------------------------------------------
    if sysinfo.get("on_battery"):
        prof.gpu_mult *= 0.75
        if not counted:
            prof.cpu_mult *= 0.80
        adj("Running on battery", "laptops cut GPU and CPU power when unplugged (about -25%)")
    plan = ((system.get("os") or {}).get("power_plan") or "").lower()
    if "saver" in plan and not counted:
        prof.cpu_mult *= 0.85
        adj("Power saver plan active", "CPU-limited FPS -15%")

    # --- Memory pressure and storage ---------------------------------------
    mem = bench.get("memory") or {}
    if (mem.get("used_pct") or 0) >= 85:
        prof.low_mult *= 0.92
        adj("RAM almost full before any game is open", "1% lows -8%")
    os_drive = next((d for d in system.get("storage") or [] if d.get("is_os")), None)
    if os_drive and os_drive.get("type") == "HDD":
        prof.hdd = True
        adj("Windows is on a hard drive", "weaker 1% lows and long loads in open-world games")
    return prof


# --------------------------------------------------------------------------- #
# Core estimate
# --------------------------------------------------------------------------- #

def estimate(game: dict, preset: dict, prof: Profile, w: int, h: int) -> dict:
    px = max(0.1, (w * h) / (1920.0 * 1080.0))
    gscore = max(1.0, float(prof.gpu.get("score") or 10.0) * prof.gpu_mult)
    cscore = max(5.0, float(prof.cpu.get("game") or 60.0) * prof.cpu_mult)

    gpu_limit = preset["gpu_fps"] * (gscore / 100.0) ** game.get("gpu_exp", 1.0) * px ** (-game.get("res_exp", 0.68))
    cpu_limit = game["cpu_fps"] * preset.get("cpu_scale", 1.0) * (cscore / 100.0) ** game.get("cpu_exp", 1.0)

    need = max(preset["vram"] * 0.6, preset["vram"] * (1.0 + 0.18 * math.log2(px)))
    have = prof.effective_vram()
    s = have / need if need > 0 else 9.9
    vram_ok = s >= 0.92
    if not vram_ok:
        gpu_limit *= 0.5 + 0.5 * s ** 1.5

    raw = (gpu_limit ** -BLEND_P + cpu_limit ** -BLEND_P) ** (-1.0 / BLEND_P)

    ratio = game.get("low_ratio", 0.72)
    balance = cpu_limit / gpu_limit
    if balance > 1.5:
        ratio += 0.05
    elif balance < 0.85:
        ratio -= 0.04
    threads = int(prof.cpu.get("threads") or 8)
    cores = int(prof.cpu.get("cores") or 4)
    if threads <= 4:
        ratio *= 0.80
    elif cores <= 4:
        ratio *= 0.90
    elif threads <= 6:
        ratio *= 0.93
    ratio *= prof.low_mult
    if prof.hdd and game.get("streaming"):
        ratio *= 0.93
    if not vram_ok:
        ratio *= max(0.5, s)
    low = raw * max(0.30, min(ratio, 0.92))

    avg = raw
    cap = game.get("fps_cap")
    capped = False
    if cap and avg >= cap:
        avg, capped = float(cap), True
        low = min(low, cap * 0.97)

    if capped:
        limiter = "Cap"
    elif gpu_limit < cpu_limit * 0.9:
        limiter = "GPU"
    elif cpu_limit < gpu_limit * 0.9:
        limiter = "CPU"
    else:
        limiter = "Both"
    return {"avg": avg, "low": low, "raw": raw, "gpu_limit": gpu_limit, "cpu_limit": cpu_limit,
            "vram_need": need, "vram_ok": vram_ok, "limiter": limiter}


def _preset(game: dict, name: str) -> dict:
    for p in game["presets"]:
        if p["name"] == name:
            return p
    return game["presets"][-1]


def recommend(game: dict, prof: Profile) -> dict:
    """Highest quality that reaches the game's FPS target, preferring native resolution."""
    nw, nh = prof.native
    npx = nw * nh
    lower = [(lbl, w, h) for (lbl, w, h) in reversed(STD_RES) if w * h < npx * 0.95]
    order = [(res_label(nw, nh), nw, nh)] + lower
    primary_target = game.get("target_fps", 60)
    targets = [primary_target] + ([60] if primary_target > 60 else [])
    for target in targets:
        for lbl, w, h in order:
            for preset in reversed(game["presets"]):
                e = estimate(game, preset, prof, w, h)
                if e["avg"] >= target and e["vram_ok"]:
                    meets = target == primary_target
                    text = f"{lbl} {preset['name']}, ~{round_fps(e['avg'])} FPS"
                    if not meets:
                        text += f" (below the {primary_target} FPS target)"
                    return {"res": lbl, "w": w, "h": h, "preset": preset["name"], "avg": e["avg"],
                            "low": e["low"], "meets": meets, "target": primary_target,
                            "native": (w, h) == (nw, nh), "text": text}
    lbl, w, h = order[-1]
    preset = game["presets"][0]
    e = estimate(game, preset, prof, w, h)
    verdict = "below 60 FPS" if e["avg"] >= 30 else "not realistically playable"
    return {"res": lbl, "w": w, "h": h, "preset": preset["name"], "avg": e["avg"], "low": e["low"],
            "meets": False, "target": primary_target, "native": (w, h) == (nw, nh),
            "text": f"{lbl} {preset['name']}, ~{round_fps(e['avg'])} FPS ({verdict})"}


def estimate_all(db: dict, prof: Profile) -> list[dict]:
    out = []
    nw, nh = prof.native
    res_list = [(res_label(nw, nh), nw, nh, True)]
    for lbl, w, h in COMPARE_RES:
        if (w, h) != (nw, nh):
            res_list.append((lbl, w, h, False))
    for game in db.get("games", []):
        compare = _preset(game, game.get("compare", "High"))
        resolutions = []
        for lbl, w, h, native in res_list:
            e = estimate(game, compare, prof, w, h)
            resolutions.append({"label": lbl, "w": w, "h": h, "native": native, **e})
        presets_native = []
        for p in game["presets"]:
            e = estimate(game, p, prof, nw, nh)
            presets_native.append({"preset": p["name"], **e})
        out.append({
            "id": game["id"], "name": game["name"], "category": game.get("category", "aaa"),
            "target": game.get("target_fps", 60), "note": game.get("note"),
            "compare_preset": compare["name"], "resolutions": resolutions,
            "presets_native": presets_native, "recommended": recommend(game, prof),
        })
    return out


def geomean(values) -> float:
    vals = [v for v in values if v and v > 0]
    if not vals:
        return 0.0
    return math.exp(sum(math.log(v) for v in vals) / len(vals))


def category_mean(fps: list[dict], category: str, field_name: str = "avg") -> float:
    """Geometric mean at native resolution / compare preset for one game category."""
    return geomean(g["resolutions"][0][field_name] for g in fps if g["category"] == category)
