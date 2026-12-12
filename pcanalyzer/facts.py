"""Turns raw scan data into display-ready rows shared by the HTML report and the text summary."""

from __future__ import annotations


def _fmt_gb(v) -> str:
    if v is None:
        return "?"
    return f"{v:.0f}" if float(v) == int(v) else f"{v:g}"


def _join(parts) -> str:
    return " | ".join(str(p) for p in parts if p)


# --------------------------------------------------------------------------- #
# Specs
# --------------------------------------------------------------------------- #

def spec_cards(ctx: dict) -> list[dict]:
    """[{key, title, headline, lines: [str], flags: [(level, text)]}]"""
    system, prof = ctx["system"], ctx["profile"]
    cards: list[dict] = []

    # CPU
    cpu = system.get("cpu") or {}
    pc = prof.cpu or {}
    lines = []
    if cpu.get("cores"):
        lines.append(f"{cpu['cores']} cores / {cpu.get('threads') or cpu['cores']} threads")
    clocks = []
    if cpu.get("base_ghz"):
        clocks.append(f"{cpu['base_ghz']:.1f} GHz base")
    if pc.get("boost"):
        clocks.append(f"{pc['boost']:.1f} GHz boost")
    if clocks:
        lines.append(", ".join(clocks))
    lines.append(_join([f"Socket {pc.get('socket')}" if pc.get("socket") and pc.get("socket") != "BGA" else
                        ("Laptop chip (soldered)" if pc.get("socket") == "BGA" else ""), cpu.get("arch")]))
    flags = []
    if pc.get("source") != "database":
        flags.append(("info", "Not in the hardware database: performance was estimated from the live benchmark."))
    cards.append({"key": "cpu", "title": "Processor", "headline": cpu.get("display") or cpu.get("name") or "Unknown CPU",
                  "lines": [l for l in lines if l], "flags": flags})

    # GPU
    gpus = [g for g in system.get("gpus") or [] if g.get("type") != "virtual"]
    if not gpus:
        cards.append({"key": "gpu", "title": "Graphics", "headline": "No graphics adapter detected", "lines": [], "flags": []})
    for i, g in enumerate(gpus):
        lines = []
        if g.get("type") == "integrated":
            lines.append("Integrated graphics (shares system RAM"
                         + (f", up to {_fmt_gb(g.get('shared_gb'))} GB)" if g.get("shared_gb") else ")"))
        else:
            lines.append(f"Discrete card, {_fmt_gb(g.get('vram_gb'))} GB VRAM" if g.get("vram_gb") else "Discrete card")
        if g.get("driver_version"):
            lines.append(f"Driver {g['driver_version']}" + (f" ({g['driver_date']})" if g.get("driver_date") else ""))
        if g.get("is_display_adapter"):
            lines.append("Monitor is plugged into this adapter")
        flags = []
        if i == 0 and (prof.gpu or {}).get("source") != "database":
            flags.append(("info", "Not in the hardware database: performance was estimated from its name and VRAM."))
        cards.append({"key": "gpu", "title": "Graphics" if i == 0 else "Graphics (second adapter)",
                      "headline": g.get("display") or g.get("name"), "lines": lines, "flags": flags})

    # RAM
    ram = system.get("ram") or {}
    head = f"{_fmt_gb(ram.get('total_gb'))} GB" + (f" {ram['ddr']}" if ram.get("ddr") else "")
    lines = []
    if ram.get("speed_mts"):
        lines.append(f"Running at {ram['speed_mts']} MT/s" + (f" (kit rated {ram['rated_mts']})" if ram.get("rated_mts") and ram["rated_mts"] != ram["speed_mts"] else ""))
    if ram.get("stick_count"):
        slots = f" in {ram['slots_total']} slots" if ram.get("slots_total") else ""
        lines.append(f"{ram['stick_count']} stick{'s' if ram['stick_count'] != 1 else ''}{slots}")
    ch = ram.get("channel")
    if ch and ch != "unknown":
        lines.append(f"{ch.capitalize()} channel" + ("" if ram.get("channel_confident") else " (assumed)"))
    kits = sorted({_join([s.get("maker"), s.get("part")]).replace(" | ", " ") for s in ram.get("sticks") or [] if s.get("part")})
    if kits:
        lines.append("Kit: " + "; ".join(kits[:2]))
    flags = []
    if ram.get("xmp_suspect"):
        flags.append(("warn", "XMP / EXPO / DOCP looks disabled: " + (ram.get("xmp_note") or "")))
    elif ram.get("speed_mts") and ram.get("ddr") in ("DDR4", "DDR5"):
        flags.append(("pass", "Memory profile looks fine: running at full speed."))
    if ch == "single":
        flags.append(("warn", ram.get("channel_note") or "Single-channel memory."))
    cards.append({"key": "ram", "title": "Memory", "headline": head, "lines": lines, "flags": flags})

    # Motherboard
    mb = system.get("motherboard") or {}
    sysinfo = system.get("system") or {}
    head = " ".join(p for p in (mb.get("manufacturer"), mb.get("model")) if p) or "Unknown motherboard"
    lines = []
    if mb.get("bios_version"):
        lines.append(f"BIOS {mb['bios_version']}" + (f" ({mb['bios_date']})" if mb.get("bios_date") else ""))
    model = " ".join(p for p in (sysinfo.get("manufacturer"), sysinfo.get("model")) if p)
    if sysinfo.get("model"):
        lines.append(f"System: {model}")
    lines.append("Laptop" + (" (running on battery)" if sysinfo.get("on_battery") else "") if sysinfo.get("form_factor") == "laptop" else "Desktop")
    cards.append({"key": "board", "title": "Motherboard and BIOS", "headline": head, "lines": lines, "flags": []})

    # Displays
    displays = system.get("displays") or []
    lines, flags = [], []
    for d in displays:
        hz = f" @ {d['hz']} Hz" if d.get("hz") else ""
        lines.append(f"{d.get('name')}: {d.get('width')}x{d.get('height')}{hz}" + (" (main)" if d.get("primary") and len(displays) > 1 else ""))
        if d.get("hz") and d.get("max_hz") and d["max_hz"] >= d["hz"] * 1.2 and d["max_hz"] >= d["hz"] + 15:
            flags.append(("warn", f"{d.get('name')} supports {d['max_hz']} Hz but is set to {d['hz']} Hz."))
    main = next((d for d in displays if d.get("primary")), displays[0] if displays else None)
    head = (f"{main['width']}x{main['height']}" + (f" @ {main['hz']} Hz" if main.get("hz") else "")) if main else "No display detected"
    if main and not flags and (main.get("hz") or 0) >= 100:
        flags.append(("pass", "High refresh rate is switched on."))
    cards.append({"key": "display", "title": "Display" if len(displays) <= 1 else f"Displays ({len(displays)})",
                  "headline": head, "lines": lines, "flags": flags})

    # OS
    osi = system.get("os") or {}
    head = " ".join(p for p in (osi.get("name"), osi.get("version")) if p) or "Windows"
    lines = [_join([f"Build {osi['build']}" if osi.get("build") else "", osi.get("arch")])]
    lines.append(f"Power plan: {osi.get('power_plan') or 'Unknown'}" + (f" (mode: {osi['power_mode']})" if osi.get("power_mode") else ""))
    extras = []
    if osi.get("game_mode") is not None:
        extras.append(f"Game Mode {'on' if osi['game_mode'] else 'off'}")
    if osi.get("gpu_scheduling") is not None:
        extras.append(f"GPU scheduling {'on' if osi['gpu_scheduling'] else 'off'}")
    if extras:
        lines.append(", ".join(extras))
    flags = [("warn", "Power saver plan is active.")] if "saver" in str(osi.get("power_plan") or "").lower() else []
    cards.append({"key": "os", "title": "Windows and power", "headline": head, "lines": [l for l in lines if l], "flags": flags})

    # Network
    net = system.get("network") or {}
    wifi = net.get("wifi") or {}
    ctype = net.get("type") or "Unknown"
    lines, flags = [], []
    if ctype == "Wi-Fi":
        head = "Wi-Fi (no cable)"
        lines.append(_join([wifi.get("standard"), wifi.get("band"),
                            f"signal {wifi['signal_pct']}%" if wifi.get("signal_pct") is not None else ""]))
        if net.get("link_mbps"):
            lines.append(f"Link speed {net['link_mbps']:.0f} Mbps")
        if any(a.get("type") == "Ethernet" for a in net.get("adapters") or []):
            flags.append(("info", "This PC has an Ethernet port that is not plugged in."))
    elif ctype == "Ethernet":
        head = "Ethernet cable"
        if net.get("link_mbps"):
            lines.append(f"Link speed {net['link_mbps']:.0f} Mbps")
        flags.append(("pass", "Wired connection: the best choice for online games."))
    else:
        head = {"Offline": "Not connected", "Cellular": "Mobile data"}.get(ctype, ctype)
    if net.get("adapter"):
        lines.append(f"Adapter: {net['adapter']}")
    if net.get("vpn"):
        flags.append(("warn", "A VPN or virtual adapter is active."))
    cards.append({"key": "net", "title": "Network connection", "headline": head, "lines": [l for l in lines if l], "flags": flags})
    return cards


def storage_rows(ctx: dict) -> list[dict]:
    rows = []
    for d in ctx["system"].get("storage") or []:
        used = d.get("used_pct")
        level = "info"
        if d.get("health") not in (None, "Healthy", "Unknown"):
            level = "fail"
        elif used is not None and (used >= 95 or (used >= 90 and "SSD" in str(d.get("type")))):
            level = "warn"
        elif d.get("is_os") and d.get("type") == "HDD":
            level = "warn"
        elif used is not None:
            level = "pass"
        rows.append({
            "model": d.get("model") or "Drive", "type": d.get("type") or "Unknown",
            "size": f"{d['size_gb']} GB" if d.get("size_gb") else "", "used_pct": used,
            "free": f"{d['free_gb']:.0f} GB free" if d.get("free_gb") is not None else "",
            "health": d.get("health") or "Unknown", "is_os": bool(d.get("is_os")), "level": level,
            "external": bool(d.get("external")),
        })
    return rows


# --------------------------------------------------------------------------- #
# Benchmarks
# --------------------------------------------------------------------------- #

def bench_cards(ctx: dict) -> list[dict]:
    """[{key, title, badge, value, unit, detail, pct (optional fraction of expected)}]"""
    bench, system, prof = ctx["bench"], ctx["system"], ctx["profile"]
    cards: list[dict] = []
    cpu = bench.get("cpu") or {}
    cpu_name = (prof.cpu or {}).get("name") or "this CPU"

    if cpu.get("ok"):
        for which, label in (("single", "CPU single-core"), ("multi", "CPU multi-core")):
            pts, pct, exp = cpu.get(f"{which}_points"), cpu.get(f"{which}_pct"), cpu.get(f"expected_{which}_points")
            if pts:
                detail = (f"{pct * 100:.0f}% of the {exp} pts expected from a healthy {cpu_name}." if pct
                          else "No baseline for this CPU model, so the score is shown without a pass/fail.")
            else:
                pts, detail = f"{cpu.get(f'{which}_raw', 0):.0f}", "Raw work rate (the tool has not been calibrated yet)."
            extra = (f" Peak clock {cpu['peak_ghz_single']:.2f} GHz." if which == "single" and cpu.get("peak_ghz_single")
                     else f" {cpu.get('threads_used')} threads, {cpu.get('scaling')}x the single-core score." if which == "multi" and cpu.get("scaling") else "")
            cards.append({"key": f"cpu_{which}", "title": label, "badge": cpu.get(f"{which}_badge", "info"),
                          "value": str(pts), "unit": "pts" if cpu.get(f"{which}_points") else "units/s",
                          "detail": detail + extra, "pct": pct})
    else:
        cards.append({"key": "cpu_single", "title": "CPU benchmark", "badge": "info", "value": "n/a", "unit": "",
                      "detail": cpu.get("error") or "The CPU benchmark was skipped.", "pct": None})

    th = bench.get("thermal") or {}
    temps = []
    if th.get("cpu_load_c") is not None:
        temps.append(f"CPU {th['cpu_load_c']:.0f}°C after load" + (f" (idle {th['cpu_idle_c']:.0f}°C)" if th.get("cpu_idle_c") is not None else ""))
    if th.get("gpu_c") is not None:
        temps.append(f"GPU {th['gpu_c']:.0f}°C (not under load in this test)")
    clock = ""
    if th.get("clock_start_ghz") and th.get("clock_end_ghz"):
        clock = f"Clock went from {th['clock_start_ghz']:.2f} to {th['clock_end_ghz']:.2f} GHz across the full-load test. "
    if th.get("throttling"):
        value, detail = "Throttling", (th.get("reason") or "The CPU slowed down under load").capitalize() + ". "
    else:
        value, detail = ("No throttling" if (clock or th.get("cpu_load_c") is not None) else "n/a"), clock
    detail += " ".join(t + "." for t in temps)
    if th.get("cpu_load_c") is None:
        detail += " Windows does not expose this CPU's temperature sensor to normal programs, so throttling is judged from clock speed and sustained score."
    cards.append({"key": "thermal", "title": "Heat and throttling", "badge": th.get("badge", "info"), "value": value,
                  "unit": "", "detail": detail.strip(), "pct": None})

    ram, mem = bench.get("ram") or {}, bench.get("memory") or {}
    in_use = (f" {mem['used_pct']:.0f}% of {mem['total_gb']:.0f} GB was in use before the tests ({mem['available_gb']:.0f} GB free)."
              if mem.get("used_pct") is not None and mem.get("total_gb") else "")
    if ram.get("ok"):
        cards.append({"key": "ram", "title": "Memory speed", "badge": ram.get("badge", "info"), "value": f"{ram['copy_gbps']:g}",
                      "unit": "GB/s", "detail": "Copy bandwidth between two large blocks of RAM." + in_use, "pct": None})
    else:
        cards.append({"key": "ram", "title": "Memory speed", "badge": "info", "value": "n/a", "unit": "",
                      "detail": (ram.get("error") or "Skipped.") + in_use, "pct": None})

    sto = bench.get("storage") or {}
    if sto.get("ok"):
        cards.append({"key": "storage", "title": "Windows drive speed", "badge": sto.get("badge", "info"),
                      "value": f"{sto['seq_read_mbps']:.0f} / {sto['seq_write_mbps']:.0f}", "unit": "MB/s read / write",
                      "detail": (f"{sto.get('drive') or 'Windows drive'} ({sto.get('drive_type') or 'drive'}). "
                                 f"Random 4K: {sto['rand_read_mbps']:g} MB/s read, {sto['rand_write_mbps']:g} MB/s write "
                                 f"({sto['rand_read_iops']:,} / {sto['rand_write_iops']:,} IOPS). "
                                 f"The {sto['size_mb']} MB test file was deleted right after."), "pct": None})
    else:
        cards.append({"key": "storage", "title": "Windows drive speed", "badge": "info", "value": "n/a", "unit": "",
                      "detail": sto.get("error") or "Skipped.", "pct": None})

    net = bench.get("network") or {}
    targets = net.get("targets") or []
    internet = [t for t in targets if t.get("kind") == "internet" and t.get("avg_ms") is not None]
    router = next((t for t in targets if t.get("kind") == "router" and t.get("avg_ms") is not None), None)
    if internet:
        best = min(internet, key=lambda t: t["avg_ms"])
        order = {"fail": 0, "warn": 1, "pass": 2, "info": 3}
        badge = min((t.get("badge", "info") for t in internet), key=lambda b: order.get(b, 3))
        parts = [f"{t['name']}: {t['avg_ms']:.0f} ms, jitter {t['jitter_ms']:.1f} ms, loss {t['loss_pct']:.0f}%" for t in internet]
        if router:
            parts.append(f"Your router: {router['avg_ms']:.0f} ms")
        cards.append({"key": "ping", "title": "Ping, jitter, packet loss", "badge": badge, "value": f"{best['avg_ms']:.0f}",
                      "unit": "ms", "detail": ". ".join(parts) + ".", "pct": None})
    else:
        cards.append({"key": "ping", "title": "Ping, jitter, packet loss", "badge": "info", "value": "n/a", "unit": "",
                      "detail": "No reply from 1.1.1.1 or 8.8.8.8. The PC is offline or pings are blocked.", "pct": None})

    spd = bench.get("speed") or {}
    hw_net = system.get("network") or {}
    if spd.get("ok"):
        up = f" / {spd['upload_mbps']:.0f}" if spd.get("upload_mbps") is not None else ""
        link = f" The {hw_net.get('type', 'network')} link itself is {hw_net['link_mbps']:.0f} Mbps." if hw_net.get("link_mbps") else ""
        used = (spd.get("download_mb") or 0) + (spd.get("upload_mb") or 0)
        cards.append({"key": "speed", "title": "Internet speed", "badge": spd.get("download_badge", "info"),
                      "value": f"{spd['download_mbps']:.0f}{up}", "unit": "Mbps down / up" if up else "Mbps down",
                      "detail": f"Measured against Cloudflare over {hw_net.get('type') or 'the active connection'}.{link} The test used about {used} MB of data.",
                      "pct": None})
    else:
        cards.append({"key": "speed", "title": "Internet speed", "badge": "info", "value": "n/a", "unit": "",
                      "detail": spd.get("error") or "Skipped.", "pct": None})
    return cards


# --------------------------------------------------------------------------- #
# FPS
# --------------------------------------------------------------------------- #

def fps_tables(ctx: dict) -> dict:
    """{'labels': [res labels, native first], 'games': [{name, category, target, cells: [{avg, low, limiter, vram_ok}], recommended, note}]}"""
    from .estimator import round_fps
    fps = ctx["fps"]
    labels = [r["label"] + (" (native)" if r.get("native") else "") for r in fps[0]["resolutions"]] if fps else []
    games = []
    for g in fps:
        cells = [{"avg": round_fps(r["avg"]), "low": round_fps(r["low"]), "limiter": r.get("limiter"),
                  "vram_ok": r.get("vram_ok", True)} for r in g["resolutions"]]
        games.append({"name": g["name"], "category": g["category"], "target": g["target"], "preset": g["compare_preset"],
                      "cells": cells, "recommended": g["recommended"]["text"], "meets": g["recommended"].get("meets", True),
                      "note": g.get("note")})
    return {"labels": labels, "games": games}


def startup_groups(ctx: dict) -> dict:
    items = ctx["system"].get("startup") or []
    on = [s for s in items if s.get("enabled") is not False]
    return {"enabled": on, "disabled": [s for s in items if s.get("enabled") is False],
            "high": [s for s in on if s.get("impact") == "High"],
            "medium": [s for s in on if s.get("impact") == "Medium"],
            "other": [s for s in on if s.get("impact") not in ("High", "Medium")]}


def game_facts(ctx: dict) -> dict | None:
    """The optional in-game check, shaped for both reports. None when it was not run."""
    g = (ctx.get("bench") or {}).get("game") or {}
    if not g.get("ok"):
        return None
    game = g.get("game") or {}
    bgd = g.get("background") or {}
    gpu, core = g.get("gpu_total_pct"), g.get("cpu_busiest_core_pct")
    vram_total = max([x.get("vram_gb") or 0 for x in (ctx.get("system") or {}).get("gpus") or []
                      if x.get("type") != "virtual"] or [0])

    gpu_bits = []
    if g.get("gpu_peak_pct") is not None:
        gpu_bits.append(f"Peak {g['gpu_peak_pct']:.0f}%")
    if g.get("vram_used_gb"):
        gpu_bits.append(f"{g['vram_used_gb']:.1f}" + (f" of {vram_total:.0f}" if vram_total else "") + " GB of VRAM in use")
    if g.get("gpu_temp_max_c"):
        gpu_bits.append(f"hottest {g['gpu_temp_max_c']:.0f}°C")
    tiles = [
        {"title": "Graphics card", "value": f"{gpu:.0f}" if gpu is not None else "n/a", "unit": "% busy" if gpu is not None else "",
         "detail": ", ".join(gpu_bits) or "Windows did not report GPU usage."},
        {"title": "Processor", "value": f"{g.get('cpu_total_pct') or 0:.0f}", "unit": "% busy",
         "detail": (f"Busiest core {core:.0f}%. " if core is not None else "") + "One maxed core can hold a game back even when the total looks low."},
    ]
    if game:
        tiles.append({"title": "The game itself", "value": f"{game['cpu_pct']:.0f} / {game['gpu_pct']:.0f}", "unit": "% CPU / % GPU",
                      "detail": f"{game['name']}: {game.get('mem_mb') or 0:,.0f} MB RAM, {game.get('vram_mb') or 0:,.0f} MB VRAM."})
    tiles.append({"title": "Everything else", "value": f"{bgd.get('cpu_pct') or 0:.0f} / {bgd.get('gpu_pct') or 0:.0f}", "unit": "% CPU / % GPU",
                  "detail": f"{bgd.get('active') or 0} background programs were busy while "
                            + ("the game ran." if game else "the check ran.")})
    seconds = g.get("seconds") or 0
    if game:
        headline = game["name"]
        intro = f"Measured for {seconds:.0f} seconds while {game['name']} was running."
    else:
        headline = "No game detected"
        intro = (f"Nothing used much of the graphics card during the {seconds:.0f} second check, so no game was found. "
                 "The numbers show what was running anyway.")
    return {"detected": bool(game), "name": game.get("name"), "seconds": seconds, "headline": headline, "intro": intro,
            "read": g.get("limit_text") or "", "limit": g.get("limit"), "tiles": tiles, "game": game, "background": bgd,
            "totals": {"cpu": g.get("cpu_total_pct"), "core": core, "gpu": gpu, "gpu_peak": g.get("gpu_peak_pct"),
                       "vram_gb": g.get("vram_used_gb"), "temp": g.get("gpu_temp_max_c")},
            "top_cpu": g.get("top_cpu") or [], "top_gpu": g.get("top_gpu") or [],
            "top_ram": g.get("top_ram") or [], "top_vram": g.get("top_vram") or []}
