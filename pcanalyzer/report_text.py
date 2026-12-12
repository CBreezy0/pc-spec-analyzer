"""Plain-text summary: saved as PC_Summary_[Date].txt and shown in the report for copying."""

from __future__ import annotations

import textwrap

from . import APP_NAME, __version__
from .facts import bench_cards, fps_tables, spec_cards, startup_groups, storage_rows, game_facts

WIDTH = 96
_BADGE = {"pass": "[PASS]", "warn": "[WARN]", "fail": "[FAIL]", "info": "[INFO]"}


def _wrap(text: str, indent: str = "  ") -> list[str]:
    return textwrap.wrap(text or "", width=WIDTH, initial_indent=indent, subsequent_indent=indent) or [indent]


def _section(title: str) -> list[str]:
    return ["", title, "-" * len(title)]


def build_title(nickname: str | None, date: str) -> str:
    nick = (nickname or "").strip() or "Anonymous"
    return f"PC Spec Report - {nick} - {date}"


def build_text(ctx: dict) -> str:
    system, bench, analysis = ctx["system"], ctx["bench"], ctx["analysis"]
    out: list[str] = []
    out.append(build_title(ctx.get("nickname"), ctx["date"]).upper())
    out.append(f"Made with {APP_NAME} {__version__} at {ctx.get('time', '')}".rstrip())
    out.append("=" * WIDTH)

    # Verdict ---------------------------------------------------------------
    primary = analysis.get("primary") or {}
    out += _section("VERDICT")
    out.append(f"  Primary bottleneck: {primary.get('title', 'Unknown')}")
    out += _wrap(primary.get("explanation", ""))
    for sec in analysis.get("secondary") or []:
        out.append(f"  Also: {sec.get('title')}")

    # System ----------------------------------------------------------------
    out += _section("SYSTEM")
    for card in spec_cards(ctx):
        label = f"  {card['title']:<22}"
        out.append(f"{label}{card['headline']}")
        for line in card["lines"]:
            out.append(" " * 24 + line)
        for level, text in card["flags"]:
            if level in ("warn", "fail"):
                out += _wrap(f"{_BADGE[level]} {text}", " " * 24)
    out.append("  Storage")
    for d in storage_rows(ctx):
        used = f", {d['used_pct']:.0f}% full" if d["used_pct"] is not None else ""
        tag = " [Windows drive]" if d["is_os"] else ""
        flag = "  <-- " + ("nearly full" if d["level"] == "warn" and d["used_pct"] and d["used_pct"] >= 90 else
                           "check this drive") if d["level"] in ("warn", "fail") else ""
        out.append(f"    {d['model']} | {d['type']} | {d['size']}{used} | health {d['health']}{tag}{flag}")

    # Benchmarks ------------------------------------------------------------
    out += _section("BENCHMARKS")
    for c in bench_cards(ctx):
        value = f"{c['value']} {c['unit']}".strip()
        out.append(f"  {_BADGE.get(c['badge'], '[INFO]')} {c['title']:<26} {value}")
        out += _wrap(c["detail"], " " * 10)

    # FPS -------------------------------------------------------------------
    tables = fps_tables(ctx)
    out += _section("ESTIMATED FPS  (average / 1% low, no games were run)")
    if tables["games"]:
        head = f"  {'Game':<30}" + "".join(f"{lbl:<17}" for lbl in tables["labels"])
        out.append(head)
        for g in tables["games"]:
            row = f"  {g['name'][:29]:<30}" + "".join(f"{str(c['avg']) + ' / ' + str(c['low']):<17}" for c in g["cells"])
            out.append(row.rstrip())
        out.append("")
        out.append("  Best settings for this PC (targets: 144+ FPS esports, 60+ FPS AAA)")
        for g in tables["games"]:
            out.append(f"    {g['name'][:29]:<30}{g['recommended']}")
    adjustments = getattr(ctx["profile"], "adjustments", None) or []
    if adjustments:
        out.append("")
        out.append("  Estimates were adjusted for what the scan found:")
        for a in adjustments:
            out.append(f"    - {a['label']}: {a['detail']}")

    # Fixes -----------------------------------------------------------------
    fixes = analysis.get("quick_fixes") or []
    out += _section(f"QUICK FIXES ({len(fixes)})")
    if not fixes:
        out.append("  Nothing obvious to fix. This PC is set up well.")
    for i, f in enumerate(fixes, 1):
        out.append(f"  {i}. [{f['impact']} impact, {f['cost']}] {f['title']}")
        out += _wrap(f["detail"], "     ")

    # Upgrades --------------------------------------------------------------
    out += _section("UPGRADE PATH")
    for u in analysis.get("upgrades") or []:
        out.append(f"  {u['tier']}: {u['title']}")
        out += _wrap(u["detail"], "     ")
        if u.get("gain"):
            out += _wrap("Expected: " + u["gain"], "     ")

    # In-game check (optional) ------------------------------------------------
    gf = game_facts(ctx)
    if gf:
        out += _section(f"DURING A GAME (measured for {gf['seconds']:.0f} s)")
        t, bgd = gf["totals"], gf["background"]
        if gf["detected"]:
            g = gf["game"]
            out += _wrap(f"Game: {g['name']} (CPU {g['cpu_pct']:.0f}%, GPU {g['gpu_pct']:.0f}%, RAM {g.get('mem_mb') or 0:,.0f} MB, "
                         f"VRAM {g.get('vram_mb') or 0:,.0f} MB)")
        else:
            out += _wrap(gf["intro"])
        whole = [f"CPU {t['cpu'] or 0:.0f}% busy" + (f" (busiest core {t['core']:.0f}%)" if t.get("core") is not None else "")]
        if t.get("gpu") is not None:
            whole.append(f"GPU {t['gpu']:.0f}% busy" + (f" (peak {t['gpu_peak']:.0f}%)" if t.get("gpu_peak") is not None else ""))
        if t.get("vram_gb"):
            whole.append(f"{t['vram_gb']:.1f} GB VRAM in use")
        if t.get("temp"):
            whole.append(f"GPU hottest {t['temp']:.0f}°C")
        out += _wrap("Whole PC: " + ", ".join(whole))
        if gf["read"]:
            out += _wrap("Read: " + gf["read"])
        out += _wrap(f"Everything else: CPU {bgd.get('cpu_pct') or 0:.0f}%, GPU {bgd.get('gpu_pct') or 0:.0f}% "
                     f"across {bgd.get('active') or 0} busy background programs")
        for label, key, field, unit, digits in (("Background CPU", "top_cpu", "cpu_pct", "%", 1), ("Background GPU", "top_gpu", "gpu_pct", "%", 1),
                                                ("Background RAM", "top_ram", "mem_mb", " MB", 0), ("Background VRAM", "top_vram", "vram_mb", " MB", 0)):
            rows = gf.get(key) or []
            if rows:
                line = f"{label}: " + ", ".join(f"{p['name']} {p[field]:.{digits}f}{unit}" for p in rows)
                out += textwrap.wrap(line, width=WIDTH, initial_indent="  ", subsequent_indent="      ")

    # Background ------------------------------------------------------------
    procs = bench.get("processes") or {}
    out += _section("RUNNING IN THE BACKGROUND (snapshot before the tests)")
    if procs.get("count"):
        gpu = f", GPU {procs['gpu_total_pct']:.0f}% busy" if procs.get("gpu_total_pct") is not None else ""
        vram = f", {procs['vram_used_gb']:.1f} GB VRAM in use" if procs.get("vram_used_gb") is not None else ""
        out.append(f"  {procs['count']} processes, CPU {procs.get('cpu_total_pct', 0):.0f}% busy{gpu}{vram}")
        for label, key, field, unit, digits in (("Most RAM", "top_ram", "mem_mb", " MB", 0), ("Most CPU", "top_cpu", "cpu_pct", "%", 1),
                                                ("Most GPU", "top_gpu", "gpu_pct", "%", 1), ("Most VRAM", "top_vram", "vram_mb", " MB", 0)):
            rows = procs.get(key) or []
            if rows:
                line = f"{label}: " + ", ".join(f"{p['name']} {p[field]:.{digits}f}{unit}" for p in rows)
                out += textwrap.wrap(line, width=WIDTH, initial_indent="  ", subsequent_indent="      ")
    else:
        out.append("  Could not read the process list.")

    groups = startup_groups(ctx)
    out += _section(f"STARTS WITH WINDOWS ({len(groups['enabled'])} switched on)")
    for label, key in (("High impact", "high"), ("Medium impact", "medium"), ("Low or unknown", "other")):
        names = [s["name"] for s in groups[key]]
        if names:
            out += _wrap(f"{label}: " + ", ".join(names), "  ")
    if groups["disabled"]:
        out += _wrap("Already switched off: " + ", ".join(s["name"] for s in groups["disabled"]), "  ")
    if not groups["enabled"] and not groups["disabled"]:
        out.append("  No startup entries found.")

    # Notes -----------------------------------------------------------------
    out += _section("NOTES")
    out += _wrap("FPS numbers are estimates from a hardware database and this PC's live benchmark results. "
                 "Expect real results within roughly 15-25% depending on the scene, drivers and game patches.")
    out += _wrap("Privacy: this report holds hardware, Windows version, benchmark scores, program names and network "
                 "speed numbers only. No user name, IP or MAC address, Wi-Fi name, serial number or file path was collected.")
    return "\n".join(out) + "\n"
