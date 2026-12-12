"""Bottleneck verdict, quick fixes and upgrade path (pure Python, unit-testable)."""

from __future__ import annotations

import copy
import math

from .estimator import (Profile, build_profile, category_mean, estimate_all, geomean,
                        res_label)

IMPACT_ORDER = {"High": 0, "Medium": 1, "Low": 2}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def _os_drive(system: dict) -> dict | None:
    return next((d for d in system.get("storage") or [] if d.get("is_os")), None)


def _primary_display(system: dict) -> dict | None:
    displays = system.get("displays") or []
    return next((d for d in displays if d.get("primary")), displays[0] if displays else None)


def _board_name(system: dict) -> str:
    mb = system.get("motherboard") or {}
    parts = [str(mb.get("manufacturer") or "").strip(), str(mb.get("model") or "").strip()]
    name = " ".join(p for p in parts if p)
    return name or "motherboard"


def _pct(v: float) -> str:
    return f"{v * 100:+.0f}%"


def _balance(fps: list[dict]) -> dict:
    """How the GPU and CPU limits compare at native resolution in AAA games."""
    aaa = [g["resolutions"][0] for g in fps if g["category"] == "aaa"]
    es = [g["resolutions"][0] for g in fps if g["category"] == "esports"]
    ratio = geomean((r["cpu_limit"] / r["gpu_limit"]) for r in aaa) or 1.0
    return {
        "ratio": ratio,
        "gpu_limit": geomean(r["gpu_limit"] for r in aaa),
        "cpu_limit": geomean(r["cpu_limit"] for r in aaa),
        "aaa_avg": geomean(r["avg"] for r in aaa),
        "esports_avg": geomean(r["avg"] for r in es),
        "esports_ratio": geomean((r["cpu_limit"] / r["gpu_limit"]) for r in es) or 1.0,
    }


# --------------------------------------------------------------------------- #
# Primary bottleneck
# --------------------------------------------------------------------------- #

def find_bottleneck(system: dict, bench: dict, prof: Profile, fps: list[dict]) -> dict:
    bal = _balance(fps)
    nw, nh = prof.native
    native = res_label(nw, nh)
    gpu_name, cpu_name = prof.gpu.get("name", "GPU"), prof.cpu.get("name", "CPU")
    r = bal["ratio"]
    cands: list[dict] = []

    # GPU / CPU balance ----------------------------------------------------
    if r >= 1.15:
        sev = 45 + min(35.0, 18.0 * math.log2(r))
        if bal["aaa_avg"] >= 100:
            sev -= 15
        elif bal["aaa_avg"] < 45:
            sev += 10
        healthy = bal["aaa_avg"] >= 60
        text = (f"At {native}, your {gpu_name} is what holds frame rates back in demanding games. "
                f"In GPU-heavy titles at High settings the graphics card tops out around "
                f"{bal['gpu_limit']:.0f} FPS, while your {cpu_name} could feed roughly {bal['cpu_limit']:.0f} FPS. "
                f"Lowering resolution or graphics settings (or a faster graphics card) will raise FPS. "
                f"A faster CPU would not.")
        if healthy:
            text += " This is the normal, healthy kind of bottleneck for a gaming PC."
        cands.append({"kind": "GPU", "severity": sev, "title": f"GPU-bound at {native}", "explanation": text})
    elif r <= 0.87:
        sev = 55 + min(35.0, 30.0 * math.log2(1.0 / r))
        text = (f"At {native}, your {cpu_name} runs out before your {gpu_name} does. In demanding games "
                f"the processor can prepare roughly {bal['cpu_limit']:.0f} frames per second, while the graphics "
                f"card could draw about {bal['gpu_limit']:.0f}. Lowering graphics settings will barely change "
                f"your FPS, and the GPU sits partly idle. A faster CPU (or faster RAM) is what unlocks more frames.")
        cands.append({"kind": "CPU", "severity": sev, "title": f"CPU-bound at {native}", "explanation": text})
    else:
        kind = "GPU" if r >= 1.0 else "CPU"
        text = (f"At {native}, your {cpu_name} and {gpu_name} are well matched: the CPU can feed about "
                f"{bal['cpu_limit']:.0f} FPS and the GPU can draw about {bal['gpu_limit']:.0f} FPS in demanding "
                f"games at High settings. Neither part is wasting the other. The "
                f"{'graphics card' if kind == 'GPU' else 'processor'} hits its limit slightly first.")
        cands.append({"kind": kind, "severity": 40.0, "title": f"Well balanced ({kind} limits first) at {native}",
                      "explanation": text, "balanced": True})

    # Thermal --------------------------------------------------------------
    thermal = bench.get("thermal") or {}
    if thermal.get("throttling"):
        why = thermal.get("reason") or "the CPU slowed itself down during the load test"
        cands.append({"kind": "Thermal", "severity": 88.0, "title": "Thermal-bound (overheating)",
                      "explanation": (f"During the stress test {why}. When a chip gets too hot it cuts its own "
                                      f"speed to protect itself, so you are not getting the performance you paid for. "
                                      f"Fix the cooling first: every FPS number below improves once temperatures are under control.")})

    # RAM ------------------------------------------------------------------
    ram = system.get("ram") or {}
    total = float(ram.get("total_gb") or 16.0)
    igpu = bool(prof.gpu.get("integrated"))
    if total < 7.5:
        cands.append({"kind": "RAM", "severity": 84.0, "title": "RAM-bound (not enough memory)",
                      "explanation": (f"This PC has only {total:.0f} GB of RAM. Windows plus a modern game needs more than that, "
                                      f"so the system constantly shuffles data to disk. That shows up as stutter, texture pop-in "
                                      f"and crashes, no matter how good the CPU and GPU are.")})
    elif total < 12.5:
        cands.append({"kind": "RAM", "severity": 80.0 if ram.get("channel") == "single" else 64.0,
                      "title": "RAM-bound (8 GB is too little)",
                      "explanation": (f"This PC has {total:.0f} GB of RAM. Most current games want 16 GB, so with a browser, "
                                      f"Discord or a launcher open the system runs out and starts stuttering. More memory is the "
                                      f"cheapest meaningful upgrade here.")})
    elif ram.get("channel") == "single":
        cands.append({"kind": "RAM", "severity": 78.0 if igpu else 60.0,
                      "title": "RAM-bound (single-channel memory)",
                      "explanation": ("The memory is running in single-channel mode (one stick, or two sticks in the wrong slots). "
                                      "That halves memory bandwidth, which costs roughly 10-20% FPS in CPU-heavy games"
                                      + (" and about 40% with integrated graphics, which use system RAM as video memory." if igpu else "."))})

    # Storage --------------------------------------------------------------
    osd = _os_drive(system)
    if osd and osd.get("type") == "HDD":
        cands.append({"kind": "Storage", "severity": 58.0, "title": "Storage-bound (Windows on a hard drive)",
                      "explanation": ("Windows and your games are on a spinning hard drive. Average FPS is not affected much, "
                                      "but boot, game loads and texture streaming are several times slower than on any SSD, "
                                      "and open-world games hitch while the drive catches up.")})

    # Display --------------------------------------------------------------
    disp = _primary_display(system) or {}
    hz = int(disp.get("hz") or prof.refresh_hz or 60)
    max_hz = int(disp.get("max_hz") or hz)
    if max_hz >= hz * 1.2 and max_hz >= hz + 15 and bal["aaa_avg"] >= hz * 1.15:
        cands.append({"kind": "Display", "severity": 72.0, "title": f"Display-bound (monitor set to {hz} Hz)",
                      "explanation": (f"Your monitor supports {max_hz} Hz but Windows is set to {hz} Hz, so you only see "
                                      f"{hz} frames per second even though this PC renders about {bal['aaa_avg']:.0f} FPS in AAA games "
                                      f"and {bal['esports_avg']:.0f} in esports titles. This is a free fix in Windows display settings.")})
    elif hz <= 75 and bal["aaa_avg"] >= hz * 1.5 and bal["esports_avg"] >= hz * 2.5:
        cands.append({"kind": "Display", "severity": 66.0, "title": f"Display-bound ({hz} Hz monitor)",
                      "explanation": (f"This PC renders about {bal['aaa_avg']:.0f} FPS in AAA games and {bal['esports_avg']:.0f} in esports "
                                      f"titles at {native}, but the monitor can only show {hz} per second. The hardware is well ahead of "
                                      f"the display. A higher refresh-rate (or higher resolution) monitor is the upgrade you would actually see.")})

    cands.sort(key=lambda c: -c["severity"])
    primary = cands[0]
    secondary = [c for c in cands[1:] if c["severity"] >= 50]
    return {"primary": primary, "secondary": secondary, "balance": bal, "native": native}


# --------------------------------------------------------------------------- #
# Quick fixes
# --------------------------------------------------------------------------- #

def find_quick_fixes(system: dict, bench: dict, prof: Profile, fps: list[dict]) -> list[dict]:
    fixes: list[dict] = []

    def add(fid, title, detail, impact="Medium", cost="Free"):
        fixes.append({"id": fid, "title": title, "detail": detail, "impact": impact, "cost": cost})

    ram = system.get("ram") or {}
    sysinfo = system.get("system") or {}
    is_laptop = sysinfo.get("form_factor") == "laptop"

    # RAM ------------------------------------------------------------------
    if ram.get("xmp_suspect"):
        add("xmp", "Turn on XMP / EXPO in the BIOS",
            (ram.get("xmp_note") or "Your RAM is running below its rated speed.")
            + " Restart, enter the BIOS (Del or F2), enable XMP (Intel) or EXPO/DOCP (AMD), save and exit.",
            "High")
    if ram.get("channel") == "single":
        sticks = int(ram.get("stick_count") or 1)
        if sticks >= 2:
            add("ram_slots", "Move the RAM sticks to the correct slots",
                "Two sticks are installed but they sit on the same memory channel. Move them to slots 2 and 4 "
                "(often labelled A2 and B2) to get dual-channel speed.", "High")
        else:
            add("ram_single", "Add a second RAM stick for dual-channel",
                "One stick means single-channel memory. A matching second stick restores dual-channel speed "
                "(10-20% more FPS in CPU-heavy games, much more with integrated graphics).", "High", "Cheap")

    # Displays -------------------------------------------------------------
    for d in system.get("displays") or []:
        hz, mx = int(d.get("hz") or 0), int(d.get("max_hz") or 0)
        if hz and mx >= hz * 1.2 and mx >= hz + 15:
            add("refresh", f"Set your monitor to {mx} Hz (it is at {hz} Hz)",
                f"{d.get('name') or 'This monitor'} supports {mx} Hz at {d.get('width')}x{d.get('height')} but Windows is using {hz} Hz. "
                "Settings > System > Display > Advanced display > Choose a refresh rate.", "High")
    gpus = [g for g in system.get("gpus") or [] if g.get("type") != "virtual"]
    has_discrete = any(g.get("type") == "discrete" for g in gpus)
    disp_adapter = next((g for g in gpus if g.get("is_display_adapter")), None)
    if (not is_laptop and has_discrete and disp_adapter and disp_adapter.get("type") == "integrated"):
        add("cable", "Plug the monitor into the graphics card",
            "The monitor is connected to the motherboard's video port, so games may be running on the weak integrated "
            "graphics. Move the cable to a port on the graphics card (lower on the back of the PC).", "High")

    # Storage --------------------------------------------------------------
    for d in system.get("storage") or []:
        used = d.get("used_pct")
        is_ssd = "SSD" in str(d.get("type") or "")
        if d.get("is_os") and d.get("type") == "HDD":
            add("os_hdd", "Windows is installed on a hard drive",
                "Moving Windows to any SSD is the single biggest responsiveness upgrade: boot and load times drop "
                "from minutes to seconds.", "High", "Cheap")
        if used is not None and is_ssd and used >= 90:
            add(f"full_{d.get('model')}", f"Free up space on {d.get('model') or 'your SSD'} ({used:.0f}% full)",
                "SSDs slow down sharply when nearly full, and Windows needs free space for updates and the page file. "
                "Aim for at least 15% free: uninstall unused games, empty the Recycle Bin, run Disk Cleanup.",
                "High" if d.get("is_os") else "Medium")
        elif used is not None and d.get("is_os") and used >= 92:
            add("os_full", f"The Windows drive is {used:.0f}% full",
                "Free some space so Windows has room for updates and the page file.", "Medium")
        health = str(d.get("health") or "").lower()
        if health and health not in ("healthy", "ok", "unknown"):
            add(f"health_{d.get('model')}", f"Drive health warning: {d.get('model') or 'drive'}",
                f"Windows reports this drive's health as '{d.get('health')}'. Back up anything important now and plan to replace it.",
                "High", "Cheap")

    # Thermals and CPU performance -----------------------------------------
    thermal = bench.get("thermal") or {}
    cpu_b = bench.get("cpu") or {}
    if thermal.get("throttling"):
        add("thermal", "Fix overheating / thermal throttling",
            (thermal.get("reason") or "The CPU slowed down under load.").rstrip(".").capitalize()
            + ". Blow dust out of the fans and heatsinks, make sure every fan spins, check the cooler is seated firmly, "
              "and replace the thermal paste if the PC is more than 3-4 years old."
            + (" On a laptop, raise the back for airflow." if is_laptop else ""), "High")
    else:
        hot = max([t for t in (thermal.get("cpu_load_c"), thermal.get("gpu_load_c")) if t] or [0])
        if hot >= 85:
            add("hot", f"Running hot ({hot:.0f}°C under a short load)",
                "Not throttling yet, but long gaming sessions will push it higher. Clean out dust and check the fan curve.",
                "Medium")
    sp = cpu_b.get("single_pct")
    if sp is not None and sp < 0.82 and not thermal.get("throttling"):
        add("cpu_slow", f"CPU is scoring {sp * 100:.0f}% of what this model should",
            "Likely causes: a power-saving plan, BIOS power limits, heavy background programs"
            + (", or running unplugged. " if is_laptop else ". ")
            + "Check the items below, then run the scan again.", "Medium")
    peak, boost = cpu_b.get("peak_ghz_single"), (prof.cpu.get("boost"))
    if peak and boost and peak < boost * 0.85 and (sp is None or sp < 0.9):
        add("no_boost", f"CPU is not reaching its boost clock ({peak:.1f} of {boost:.1f} GHz)",
            "Turbo/boost may be disabled in the BIOS or limited by the power plan.", "Medium")

    # Power ----------------------------------------------------------------
    plan = ((system.get("os") or {}).get("power_plan") or "")
    os_info = system.get("os") or {}
    mode = os_info.get("power_mode")
    if "saver" in plan.lower():
        add("power_plan", "Switch off the Power saver plan",
            "Power saver caps CPU speed. Use Balanced or High performance: Settings > System > Power.", "High")
    elif plan == "Balanced" and not is_laptop and mode != "Best performance":
        add("power_plan", "Use the High performance power plan",
            "On Balanced, Windows lets the CPU drop its speed between bursts of work, which can show up as small "
            "stutters. High performance keeps it ready. It uses a little more power when the PC is idle. "
            "Control Panel > Power Options.", "Low")
    elif is_laptop and not sysinfo.get("on_battery") and mode in ("Best power efficiency", "Balanced"):
        add("power_mode", "Set the Windows power mode to Best performance",
            f"The power mode is on {mode}, which holds the CPU and graphics chip back even when plugged in. "
            "Settings > System > Power > Power mode.", "Medium" if mode == "Best power efficiency" else "Low")
    if os_info.get("game_mode") is False:
        add("game_mode", "Turn on Windows Game Mode",
            "Game Mode stops Windows Update and other background work from interrupting a game. "
            "Settings > Gaming > Game Mode.", "Low")
    if os_info.get("background_recording"):
        add("bg_recording", "Turn off background recording",
            "Windows is recording your gameplay in the background all the time so you can save the last 30 seconds. "
            "That costs FPS, mostly on mid-range PCs. Settings > Gaming > Captures > Record what happened.", "Medium")
    if sysinfo.get("on_battery"):
        add("battery", "Plug in the charger when gaming",
            "On battery, laptops cut CPU and GPU power heavily. All numbers in this report were measured unplugged.", "High")

    # Drivers --------------------------------------------------------------
    for g in gpus:
        age = g.get("driver_age_days")
        if g.get("type") == "virtual" or age is None:
            continue
        if age > 365:
            add(f"driver_{g.get('name')}", f"Update the {g.get('name')} driver",
                f"The installed driver is from {g.get('driver_date')}, over a year old. New drivers add game optimizations and fixes.",
                "Medium")
        elif age > 200:
            add(f"driver_{g.get('name')}", f"Graphics driver is getting old ({g.get('name')})",
                f"Installed driver is from {g.get('driver_date')}. Worth updating before a new game release.", "Low")

    # Background load ------------------------------------------------------
    procs = bench.get("processes") or {}
    mem = bench.get("memory") or {}
    used = mem.get("used_pct") or 0
    if used >= 75:
        names = ", ".join(p["name"] for p in (procs.get("top_ram") or [])[:3])
        add("bg_ram", f"RAM is {used:.0f}% full before any game is open",
            f"Biggest users right now: {names}. Close what you do not need before gaming.",
            "High" if used >= 88 else "Medium")
    game = bench.get("game") or {}
    in_game = bool(game.get("ok") and game.get("detected") and game.get("game"))
    if in_game:                      # measured while a real game ran: better evidence than the idle snapshot
        gname = game["game"]["name"]
        bgd = game.get("background") or {}
        if (bgd.get("cpu_pct") or 0) >= 8:
            names = "; ".join(f"{p['name']} {p['cpu_pct']:.0f}%" for p in (game.get("top_cpu") or [])[:3] if p["cpu_pct"] >= 1)
            add("game_bg_cpu", f"Background programs used {bgd['cpu_pct']:.0f}% of the CPU during {gname}",
                f"Measured while you played: {names}. Close them before a session and the game gets that CPU time back.",
                "High" if bgd["cpu_pct"] >= 20 else "Medium")
        if (bgd.get("gpu_pct") or 0) >= 6:
            names = "; ".join(f"{p['name']} {p['gpu_pct']:.0f}%" for p in (game.get("top_gpu") or [])[:3] if p["gpu_pct"] >= 1)
            add("game_bg_gpu", f"Background programs used {bgd['gpu_pct']:.0f}% of the graphics card during {gname}",
                f"Measured while you played: {names}. Animated wallpapers, browser video, overlays and recording "
                "tools are the usual causes. Close or pause them while gaming.", "Medium")
        hot_gpu = game.get("gpu_temp_max_c")
        if hot_gpu and hot_gpu >= 85:
            add("game_gpu_hot", f"Graphics card reached {hot_gpu:.0f}°C in {gname}",
                "That is hot enough to throttle or get loud. Clean the dust out of the case and the card, check that "
                "the case fans spin, and set a steeper fan curve in the graphics driver.",
                "High" if hot_gpu >= 92 else "Medium")
        vram_total = max([g.get("vram_gb") or 0 for g in system.get("gpus") or [] if g.get("type") != "virtual"] or [0])
        vram_used = game.get("vram_used_gb")
        if vram_used and vram_total and vram_used >= vram_total * 0.95:
            add("game_vram_full", f"Video memory was full during {gname} ({vram_used:.1f} of {vram_total:.0f} GB)",
                "When VRAM runs out the game stutters and textures load late. Lower texture quality one step.", "Medium")
    hogs = [] if in_game else [p for p in (procs.get("top_cpu") or []) if (p.get("cpu_pct") or 0) >= 8]
    if hogs:
        add("bg_cpu", "Background programs are using CPU",
            "; ".join(f"{p['name']} {p['cpu_pct']:.0f}%" for p in hogs[:3])
            + " of total CPU while idle. That is CPU time your game does not get.", "Medium")
    ghogs = [] if in_game else [p for p in (procs.get("top_gpu") or []) if (p.get("gpu_pct") or 0) >= 8]
    if ghogs:
        add("bg_gpu", "Background programs are using the GPU",
            "; ".join(f"{p['name']} {p['gpu_pct']:.0f}%" for p in ghogs[:3])
            + " of GPU while idle (animated wallpapers, browser video and overlays are the usual causes).", "Medium")
    startup = [s for s in system.get("startup") or [] if s.get("enabled") is not False]
    heavy = [s for s in startup if s.get("impact") in ("High", "Medium")]
    if len(heavy) >= 3 or len(startup) >= 12:
        names = ", ".join(s["name"] for s in (heavy or startup)[:6])
        add("startup", f"{len(startup)} programs start with Windows",
            f"Worth disabling the ones you do not need at boot: {names}. "
            "Task Manager (Ctrl+Shift+Esc) > Startup apps > right-click > Disable.",
            "Medium" if len(heavy) >= 3 else "Low")

    # Network --------------------------------------------------------------
    net_hw = system.get("network") or {}
    net = bench.get("network") or {}
    ctype = net_hw.get("type")
    # Only servers that answered at least once count. No answer at all means the PC is offline or the
    # network blocks pings (common on school, work and VPN connections), which is not packet loss.
    replied = [t for t in net.get("targets") or [] if t.get("avg_ms") is not None]
    worst_loss = max([t.get("loss_pct") or 0 for t in replied] or [0])
    internet = [t for t in replied if t.get("kind") == "internet"]
    jitter = max([t.get("jitter_ms") or 0 for t in internet] or [0])
    if ctype == "Wi-Fi":
        wifi = net_hw.get("wifi") or {}
        shaky = worst_loss >= 1 or jitter >= 8
        has_eth = any(a.get("type") == "Ethernet" for a in net_hw.get("adapters") or [])
        add("wifi", "Gaming over Wi-Fi" + (" with unstable ping" if shaky else ""),
            ("An Ethernet cable gives lower, steadier ping than Wi-Fi."
             + (" This PC has an Ethernet port that is not connected." if has_eth else "")
             + (f" Wi-Fi signal is {wifi.get('signal_pct')}%." if wifi.get("signal_pct") is not None else "")
             + (" You are on the slower 2.4 GHz band: switch to the 5 GHz network if your router has one."
                if wifi.get("band") == "2.4 GHz" else "")),
            "High" if shaky else "Low")
    elif ctype == "Ethernet":
        link = net_hw.get("link_mbps")
        if link and link <= 100:
            add("eth_100", f"Ethernet is linked at only {link:.0f} Mbps",
                "Gigabit hardware falls back to 100 Mbps with a damaged or old (Cat5) cable. Try another cable or router port.",
                "Low")
    if worst_loss >= 2:
        add("loss", f"Packet loss detected ({worst_loss:.0f}%)",
            "Lost packets cause rubber-banding and hit-registration problems in online games. Restart the router, "
            "use a cable if possible, and contact your ISP if it continues.", "High")
    if net_hw.get("vpn"):
        add("vpn", "A VPN or virtual adapter is carrying your traffic",
            "VPNs add latency. Turn it off while gaming unless you need it.", "Low")

    fixes.sort(key=lambda f: (IMPACT_ORDER.get(f["impact"], 3), 0 if f["cost"] == "Free" else 1))
    seen, unique = set(), []
    for f in fixes:
        if f["id"] not in seen:
            seen.add(f["id"])
            unique.append(f)
    return unique


# --------------------------------------------------------------------------- #
# Upgrade path
# --------------------------------------------------------------------------- #

def simulate(system: dict, bench: dict, db: dict, *, cpu_key: str | None = None,
             gpu_key: str | None = None, ram_gb: float | None = None, dual_channel: bool = False,
             fix_speed: bool = False, ssd: bool = False, new_ddr: str | None = None) -> Profile:
    """Re-run the profile builder on a copy of the system with parts swapped."""
    s = copy.deepcopy(system)
    b = copy.deepcopy(bench or {})
    if cpu_key:
        e = db["cpus"][cpu_key]
        vendor = "Intel " if cpu_key.startswith(("i", "ultra")) else "AMD "
        s["cpu"] = {"name": vendor + e["name"], "cores": e["cores"], "threads": e["threads"], "socket": e.get("socket")}
        b.pop("cpu", None)
        if (b.get("thermal") or {}).get("throttling"):
            b["thermal"]["throttling"] = False
    if gpu_key:
        e = db["gpus"][gpu_key]
        s["gpus"] = [{"name": e["name"], "type": "discrete", "vram_gb": e.get("vram")}]
    ram = s.setdefault("ram", {})
    if ram_gb:
        ram["total_gb"] = ram_gb
        (b.get("memory") or {}).pop("used_pct", None)
    if dual_channel:
        ram["channel"] = "dual"
    if new_ddr:
        ram["ddr"], ram["speed_mts"], ram["channel"] = new_ddr, 6000 if new_ddr == "DDR5" else 3200, "dual"
    if fix_speed:
        ram["speed_mts"] = 6000 if ram.get("ddr") == "DDR5" else 3200
    if ssd:
        for d in s.get("storage") or []:
            if d.get("is_os"):
                d["type"] = "NVMe SSD"
    return build_profile(s, b, db)


def _gain(db: dict, base_fps: list[dict], new_prof: Profile) -> dict:
    new = estimate_all(db, new_prof)

    def ratio(cat: str, field_name: str) -> float:
        a, bnew = category_mean(base_fps, cat, field_name), category_mean(new, cat, field_name)
        return (bnew / a - 1.0) if a > 0 else 0.0

    return {"aaa": ratio("aaa", "raw"), "esports": ratio("esports", "raw"),
            "aaa_low": ratio("aaa", "low"), "esports_low": ratio("esports", "low")}


def _fmt_gain(v: float) -> str:
    return f"{1 + v:.1f}x the" if v >= 1.0 else _pct(v)


def _gain_text(g: dict, native: str) -> str:
    aaa, es = g.get("aaa", 0.0), g.get("esports", 0.0)
    low = max(g.get("aaa_low", 0.0), g.get("esports_low", 0.0))
    if aaa < 0.03 and es < 0.03:
        text = "Little change in average FPS"
    else:
        text = (f"Estimated {_fmt_gain(aaa)} FPS in demanding AAA games and {_fmt_gain(es)} FPS in esports "
                f"titles at {native}")
    if max(aaa, es) < 0.30 and low >= max(aaa, es) + 0.10:
        text += f", with 1% lows up about {_pct(low)} (much smoother)"
    return text + "."


def _ram_kit(ddr: str | None, laptop: bool, gb: int = 16) -> str:
    form = "SODIMM (laptop) " if laptop else ""
    per = gb // 2
    if ddr == "DDR5":
        return f"{gb}GB (2x{per}GB) {form}DDR5-{'5600' if laptop else '6000 CL30'} kit"
    if ddr == "DDR3":
        return f"{gb}GB (2x{per}GB) {form}DDR3-1600 kit"
    return f"{gb}GB (2x{per}GB) {form}DDR4-3200 CL16 kit"


def build_upgrades(system: dict, bench: dict, prof: Profile, fps: list[dict], db: dict,
                   bottleneck: dict) -> list[dict]:
    tiers: list[dict] = []
    native = bottleneck.get("native") or res_label(*prof.native)
    bal = bottleneck["balance"]
    kind = bottleneck["primary"]["kind"]
    ram = system.get("ram") or {}
    total = float(ram.get("total_gb") or 16.0)
    ddr = ram.get("ddr")
    single = ram.get("channel") == "single"
    osd = _os_drive(system)
    os_hdd = bool(osd and osd.get("type") == "HDD")
    cur_gpu = float(prof.gpu.get("score") or 10)
    cur_cpu = float(prof.cpu.get("game") or 60)
    cur_vram = 0.0 if prof.gpu.get("integrated") else float(prof.vram_gb or prof.gpu.get("vram") or 0)
    board = _board_name(system)
    cpus, gpus = db.get("cpus", {}), db.get("gpus", {})

    def add(tier, title, detail, gain=None):
        tiers.append({"tier": tier, "title": title, "detail": detail, "gain": gain})

    def sim_gain(**kw) -> dict:
        try:
            return _gain(db, fps, simulate(system, bench, db, **kw))
        except Exception:
            return {}

    # ----------------------------------------------------------------- laptop
    if prof.is_laptop:
        if total < 15.5 or single:
            target = 16 if total < 15.5 else int(round(total))
            g = sim_gain(ram_gb=max(total, 16.0), dual_channel=True)
            add("Budget Fix", f"Go to {target}GB of dual-channel RAM: {_ram_kit(ddr, True, 16 if target <= 16 else 32)}",
                "Check first that the memory is not soldered (look up the service manual for your exact model). "
                "If one slot is free, adding a matching stick is enough.", _gain_text(g, native))
        elif os_hdd:
            add("Budget Fix", "Replace the hard drive with an SSD (500GB-1TB)",
                "Clone Windows over or reinstall. The laptop will boot and load games several times faster.",
                "FPS barely changes, but loading and stutter improve dramatically.")
        else:
            add("Budget Fix", "Cooling pad and a dust clean-out",
                "Laptop performance is mostly limited by heat. Clean vents, fresh thermal paste on older machines and a "
                "cooling pad keep clock speeds up in long sessions.", "Up to 5-15% more sustained FPS if it was running hot.")
        if osd and (osd.get("size_gb") or 0) < 400 and not os_hdd:
            add("Best Value Upgrade", "Bigger NVMe SSD (1TB)",
                "Modern games are 50-150GB each, so a small drive fills up fast and slows down when full.",
                "More room for games, no FPS change.")
        lap = [k for k in ("rtx 5050 laptop", "rtx 5060 laptop", "rtx 5070 laptop", "rtx 5070 ti laptop",
                           "rtx 5080 laptop") if k in gpus]
        pick = next((k for k in lap if gpus[k]["score"] >= cur_gpu * 1.6), None)
        if pick:
            g = sim_gain(gpu_key=pick)
            add("High-End Jump", f"A newer gaming laptop with {gpus[pick]['name'].replace(' Laptop GPU', '')}-class graphics",
                "Laptop CPUs and graphics chips are soldered, so the only real jump is a newer machine "
                "(or a desktop for the same money, which is faster and upgradable).",
                _gain_text(g, native) + " (GPU only; a newer CPU adds more.)")
        return tiers

    # ---------------------------------------------------------------- desktop
    socket = prof.cpu.get("socket")
    platform = (db.get("platforms") or {}).get(socket) if socket else None
    cpu_opts = []
    if isinstance(platform, dict):
        cpu_opts = [k for k in platform.get("cpu_upgrades", []) if k in cpus and cpus[k]["game"] >= cur_cpu * 1.15]
    else:
        platform = None
    gpu_cands = sorted(((k, g) for k, g in gpus.items() if g.get("upgrade_tier")), key=lambda kv: kv[1]["score"])
    psu_note = " Check your power supply's wattage and cables before buying."
    high_res = prof.native[0] * prof.native[1] >= 2560 * 1440 * 0.95

    def pick_gpu(min_score: float, used: set, tiers_ok=None, min_vram: float = 0.0) -> str | None:
        need_vram = max(min(cur_vram, 16.0) - 0.5, min_vram)
        for k, g in gpu_cands:
            if k in used or (tiers_ok and g["upgrade_tier"] not in tiers_ok):
                continue
            if g["score"] >= min_score and g["vram"] >= need_vram:
                return k
        return None

    def gpu_label(k: str) -> str:
        g = gpus[k]
        for k2, g2 in gpu_cands:
            if (k2 != k and g2.get("vendor") != g.get("vendor") and abs(g2["score"] / g["score"] - 1) <= 0.08
                    and g2["vram"] >= g["vram"] * 0.7):
                return f"{g['name']} (or {g2['name']})"
        return g["name"]

    used_gpus: set = set()
    cpu_bound = kind == "CPU" or bal["ratio"] <= 0.87
    budget_gpu_score = 0.0

    # Budget Fix
    if total < 15.5:
        gb = 16 if (ddr != "DDR5") else 32
        g = sim_gain(ram_gb=float(gb), dual_channel=True, fix_speed=True)
        add("Budget Fix", f"{_ram_kit(ddr, False, gb)}",
            f"Replaces the current {total:.0f}GB. Install in slots 2 and 4 and turn on XMP/EXPO in the BIOS.",
            _gain_text(g, native))
    elif single:
        g = sim_gain(dual_channel=True)
        add("Budget Fix", "Add a matching second RAM stick (or a 2-stick kit)",
            f"Gets your {board} into dual-channel mode. Match the speed and size of the stick you have, or replace it with a "
            f"{_ram_kit(ddr, False, 32 if total >= 31 else 16)}.", _gain_text(g, native))
    elif os_hdd:
        add("Budget Fix", "NVMe SSD (500GB-1TB) for Windows and your main games",
            f"Use an M.2 slot on your {board} if it has one, otherwise a 2.5-inch SATA SSD. Clone or reinstall Windows onto it.",
            "FPS barely changes, but boot and load times drop from minutes to seconds and streaming stutter goes away.")
    elif cpu_bound and cpu_opts:
        k = cpu_opts[0]
        g = sim_gain(cpu_key=k)
        add("Budget Fix", f"{cpus[k]['name']} drop-in CPU",
            f"Fits your {board} ({platform['label']}). {platform.get('note', '')}", _gain_text(g, native))
        cpu_opts = cpu_opts[1:]
    else:
        k = pick_gpu(cur_gpu * 1.3, used_gpus)
        if k:
            used_gpus.add(k)
            budget_gpu_score = gpus[k]["score"]
            g = sim_gain(gpu_key=k)
            add("Budget Fix", f"{gpu_label(k)} graphics card",
                f"The cheapest current card that is a clear step up from your {prof.gpu.get('name')}." + psu_note,
                _gain_text(g, native))

    # Best Value Upgrade
    np_ = db.get("new_platform") or {}
    if cpu_bound and cpu_opts:
        k = cpu_opts[min(1, len(cpu_opts) - 1)]
        g = sim_gain(cpu_key=k)
        add("Best Value Upgrade", f"{cpus[k]['name']} drop-in CPU",
            f"The best-value gaming chip that still fits your {board} ({platform['label']}), so no new motherboard or RAM. "
            f"{platform.get('note', '')}", _gain_text(g, native))
    elif cpu_bound:
        k = np_.get("cpu_gaming")
        if k in cpus and cpus[k]["game"] >= cur_cpu * 1.12:
            g = sim_gain(cpu_key=k, new_ddr="DDR5")
            add("Best Value Upgrade", f"{cpus[k]['name']} platform swap",
                f"Your {board} has no faster drop-in gaming CPU, so this needs {np_.get('kit')}. "
                f"You keep your graphics card, drives, case and power supply.", _gain_text(g, native))
    else:
        k = pick_gpu(max(cur_gpu * 1.6, budget_gpu_score * 1.2), used_gpus, min_vram=12.0 if high_res else 0.0)
        if k:
            used_gpus.add(k)
            new_prof = simulate(system, bench, db, gpu_key=k)
            g = _gain(db, fps, new_prof)
            new_bal = _balance(estimate_all(db, new_prof))
            detail = f"A solid jump over your {prof.gpu.get('name')} with enough VRAM for current games at {native}." + psu_note
            if new_bal["ratio"] < 0.8 and cpu_opts:
                detail += (f" Your {prof.cpu.get('name')} would then be the limit, so pair it with a "
                           f"{cpus[cpu_opts[-1]]['name']} when you can.")
            add("Best Value Upgrade", f"{gpu_label(k)} graphics card", detail, _gain_text(g, native))

    # High-End Jump
    top_cpu = None
    dead_end = (platform or {}).get("dead_end", True)
    if dead_end:
        k = np_.get("cpu_best")
        if k in cpus and cpus[k]["game"] >= cur_cpu * 1.2:
            top_cpu = (k, True)
    elif cpu_opts:
        top_cpu = (cpu_opts[-1], False)
    top_gpu = (pick_gpu(cur_gpu * 1.4, used_gpus, ("high",), 12.0)
               or pick_gpu(cur_gpu * 1.2, used_gpus, ("extreme",), 12.0))
    already = {t["title"] for t in tiers}
    if top_gpu and top_cpu:
        ck, swap = top_cpu
        g = sim_gain(cpu_key=ck, gpu_key=top_gpu, **({"new_ddr": "DDR5"} if swap else {}))
        how = (f"needs {np_.get('kit')}" if swap else f"drops into your {board}")
        add("High-End Jump", f"{gpu_label(top_gpu)} + {cpus[ck]['name']}",
            f"New graphics card plus a top gaming CPU ({how}). Budget for a quality 750-850W power supply if yours is smaller.",
            _gain_text(g, native))
    elif top_gpu:
        g = sim_gain(gpu_key=top_gpu)
        add("High-End Jump", f"{gpu_label(top_gpu)} graphics card",
            f"Your {prof.cpu.get('name')} is fast enough to keep up." + psu_note, _gain_text(g, native))
    elif top_cpu:
        ck, swap = top_cpu
        title = f"{cpus[ck]['name']}" + (" platform swap" if swap else " drop-in CPU")
        if title not in already:
            g = sim_gain(cpu_key=ck, **({"new_ddr": "DDR5"} if swap else {}))
            add("High-End Jump", title,
                (f"Needs {np_.get('kit')}." if swap else f"Drops into your {board}."), _gain_text(g, native))

    if not tiers:
        add("No upgrade needed", "This PC is already near the top of what you can buy",
            "The parts are well matched and current. Spend on a better monitor or more storage instead.", None)
    disp = _primary_display(system) or {}
    fixable = int(disp.get("max_hz") or 0) > int(disp.get("hz") or 0) + 14
    if bottleneck["primary"]["kind"] == "Display" and not fixable:
        monitor = {"tier": "Best Value Upgrade", "title": "Higher refresh-rate monitor (144-180 Hz)",
                   "detail": "Your PC already renders more frames than the screen can show, so new PC parts would not "
                             "change what you see. A 144-180 Hz monitor at your resolution (or a step up to 1440p) is "
                             "the upgrade you would actually notice.",
                   "gain": "No change in rendered FPS, but you would finally see the frames this PC already makes."}
        tiers = [monitor] + [t for t in tiers if t["tier"] == "High-End Jump"]
    return tiers


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def analyze(system: dict, bench: dict, prof: Profile, fps: list[dict], db: dict) -> dict:
    bench = bench or {}
    bottleneck = find_bottleneck(system, bench, prof, fps)
    try:
        fixes = find_quick_fixes(system, bench, prof, fps)
    except Exception as exc:  # never let one bad field kill the report
        fixes = [{"id": "err", "title": "Quick-fix analysis incomplete", "detail": str(exc),
                  "impact": "Low", "cost": "Free"}]
    try:
        upgrades = build_upgrades(system, bench, prof, fps, db, bottleneck)
    except Exception as exc:
        upgrades = [{"tier": "Unavailable", "title": "Upgrade analysis incomplete", "detail": str(exc), "gain": None}]
    return {**bottleneck, "quick_fixes": fixes, "upgrades": upgrades}
