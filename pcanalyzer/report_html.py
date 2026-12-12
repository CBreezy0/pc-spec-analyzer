"""Self-contained dark HTML report (PC_Report_[Date].html). No external CSS, JS, fonts or images."""

from __future__ import annotations

from html import escape as e

from . import APP_NAME, __version__
from .facts import bench_cards, fps_tables, game_facts, spec_cards, startup_groups, storage_rows

_ICON = {"pass": "✓", "warn": "!", "fail": "✕", "info": "i"}
_BADGE_TEXT = {"pass": "PASS", "warn": "WARN", "fail": "FAIL", "info": "INFO"}
_LIMITER = {"GPU": "GPU", "CPU": "CPU", "Both": "CPU + GPU", "Cap": "Game's FPS cap"}

CSS = """
:root{--page:#0b0b0b;--surface:#191919;--surface-2:#222;--ink:#efefef;--ink-2:#9c9c9c;--grid:#303030;--axis:#474747;
--border:rgba(255,255,255,.10);--s1:#338ced;--s2:#e76624;--good:#0aac23;--warn:#fbb315;--crit:#dc3c3d}
*{box-sizing:border-box}html{color-scheme:dark}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
.wrap{max-width:1120px;margin:0 auto;padding:28px 20px 64px}
.top{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;flex-wrap:wrap;margin-bottom:18px}
h1{font-size:26px;margin:0;font-weight:650;letter-spacing:-.01em}
h2{font-size:17px;margin:36px 0 12px;font-weight:600}
h3{font-size:14px;margin:0 0 10px;font-weight:600}
p{margin:0}.sub{color:var(--ink-2);font-size:13px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:16px 18px;min-width:0}
.grid{display:grid;gap:12px}.g3{grid-template-columns:repeat(auto-fill,minmax(300px,1fr))}
.g4{grid-template-columns:repeat(auto-fill,minmax(250px,1fr))}.g2{grid-template-columns:repeat(auto-fill,minmax(420px,1fr))}
.eyebrow{font-size:12px;letter-spacing:.05em;text-transform:uppercase;color:var(--ink-2)}
.headline{font-size:18px;font-weight:600;margin:2px 0 6px;overflow-wrap:anywhere}
ul.lines{margin:0;padding:0;list-style:none;color:var(--ink-2);font-size:13.5px}
.flag{display:flex;gap:8px;align-items:flex-start;margin-top:8px;font-size:13px}
.ico{flex:none;width:18px;height:18px;border-radius:50%;display:inline-grid;place-items:center;font-size:11px;font-weight:700;
color:#0b0b0b;line-height:1;margin-top:1px}
.ico.pass{background:var(--good)}.ico.warn{background:var(--warn)}.ico.fail{background:var(--crit);color:#fff}
.ico.info{background:#5a5a5a;color:#fff}
.badge{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--border);border-radius:999px;
padding:2px 10px 2px 3px;font-size:11.5px;font-weight:650;letter-spacing:.05em;white-space:nowrap}
.badge .ico{margin:0}.badge.pass{border-color:rgba(10,172,35,.6)}.badge.warn{border-color:rgba(251,179,21,.6)}
.badge.fail{border-color:rgba(220,60,61,.7)}
.verdict{border-left:4px solid var(--s1);padding:20px 22px}
.verdict .title{font-size:24px;font-weight:650;margin:4px 0 8px;letter-spacing:-.01em}
.verdict p.why{max-width:78ch}
.also{margin-top:12px;display:flex;flex-direction:column;gap:6px}
.duel{margin-top:18px;max-width:640px}
.duel .row{display:grid;grid-template-columns:150px 1fr 96px;align-items:center;gap:10px;margin:7px 0;font-size:13.5px}
.plot{border-left:1px solid var(--axis);height:14px;display:flex;align-items:center}
.bar{height:10px;border-radius:0 4px 4px 0;background:var(--s1);min-width:2px}.bar.s2{background:var(--s2)}
.val{font-variant-numeric:tabular-nums;text-align:right;white-space:nowrap}
.bhead{display:flex;justify-content:space-between;align-items:center;gap:8px}
.big{font-size:30px;font-weight:650;letter-spacing:-.02em;margin-top:6px;line-height:1.15}
.big small{font-size:13px;font-weight:400;color:var(--ink-2);letter-spacing:0;margin-left:6px}
.big small.wide{display:block;margin:2px 0 0}
.meter{position:relative;height:16px;margin:10px 0 4px;border-left:1px solid var(--axis)}
.meter .bar{position:absolute;left:0;top:4px;height:8px}
.meter .tick{position:absolute;top:0;bottom:0;width:2px;background:var(--ink);border-radius:1px}
.meter-cap{display:flex;justify-content:space-between;font-size:11.5px;color:var(--ink-2)}
.detail{color:var(--ink-2);font-size:13px;margin-top:8px}
table{width:100%;border-collapse:collapse;font-size:14px}
th{font-size:12px;font-weight:600;color:var(--ink-2);text-align:left;padding:8px 10px;border-bottom:1px solid var(--axis)}
td{padding:9px 10px;border-bottom:1px solid var(--grid);vertical-align:middle}
tr:last-child td{border-bottom:0}td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
tr.group td{font-size:12px;letter-spacing:.05em;text-transform:uppercase;color:var(--ink-2);padding-top:16px;border-bottom:1px solid var(--axis)}
.fpsbar{position:relative;height:16px;min-width:150px;border-left:1px solid var(--axis)}
.fpsbar .bar{position:absolute;left:0;top:4px;height:8px}
.fpsbar .tick{position:absolute;top:0;bottom:0;width:2px;background:var(--ink);opacity:.85;border-radius:1px}
.note{font-size:12px;color:var(--ink-2)}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px}
.tabs label{border:1px solid var(--border);border-radius:999px;padding:5px 14px;font-size:13px;cursor:pointer;color:var(--ink-2)}
.tabs label:hover{background:var(--surface-2)}
input.tab{position:absolute;opacity:0;pointer-events:none}
.panel{display:none}
TABRULES
.scroll{overflow-x:auto}
.fix{display:grid;grid-template-columns:28px 1fr;gap:10px;padding:12px 0;border-bottom:1px solid var(--grid)}
.fix:last-child{border-bottom:0}.fix .n{width:26px;height:26px;border-radius:50%;border:1px solid var(--axis);display:grid;
place-items:center;font-size:12.5px;color:var(--ink-2)}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:4px 0}
.chip{border:1px solid var(--border);border-radius:6px;padding:1px 8px;font-size:12px;color:var(--ink-2);white-space:nowrap}
.chip.hi{color:var(--ink);border-color:var(--axis)}
.tier .gain{margin-top:10px;font-size:13px}
.rank .row{display:grid;grid-template-columns:minmax(0,1.1fr) 1fr 72px;gap:10px;align-items:center;font-size:13px;margin:6px 0}
.rank .name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.usage{display:grid;grid-template-columns:1fr 64px;gap:8px;align-items:center;min-width:170px}
.track{height:8px;background:var(--grid);border-radius:4px;overflow:hidden}.track .fill{height:100%;background:var(--s1);border-radius:4px 0 0 4px}
details{margin-top:8px}summary{cursor:pointer;font-weight:600;padding:4px 0}
textarea{width:100%;height:340px;background:#101010;color:var(--ink);border:1px solid var(--border);border-radius:8px;
padding:12px;font:12.5px/1.45 ui-monospace,Consolas,monospace;resize:vertical;margin-top:8px}
button{background:var(--s1);color:#fff;border:0;border-radius:8px;padding:8px 16px;font:inherit;font-weight:600;cursor:pointer;margin-top:8px}
button:hover{filter:brightness(1.08)}
footer{margin-top:36px;color:var(--ink-2);font-size:12.5px;display:grid;gap:6px}
.act{margin-top:10px;padding:12px 14px;border:1px solid var(--border);border-radius:10px;background:var(--surface-2)}
.actrow{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
button.ghost{background:transparent;border:1px solid var(--axis);color:var(--ink)}
button:disabled{opacity:.55;cursor:default;filter:none}
.actmsg{display:flex;gap:8px;align-items:flex-start;margin-top:10px;font-size:13px}.actmsg:empty{display:none}
.picks{display:grid;gap:7px;margin-top:10px}
.pick{display:grid;grid-template-columns:20px minmax(120px,230px) 76px 1fr;gap:8px;align-items:center;font-size:13.5px;cursor:pointer}
.pick .chip{justify-self:start}.pick.off{opacity:.6;cursor:default}.pick.done .pname{text-decoration:line-through;color:var(--ink-2)}
.pick input{width:16px;height:16px;margin:0;accent-color:var(--s1)}
.live{border-left:4px solid var(--good);margin-bottom:12px;display:flex;gap:14px;align-items:center;justify-content:space-between;flex-wrap:wrap}
.live button{margin-top:0}
@media(max-width:640px){.pick{grid-template-columns:20px 1fr auto}.pick .sub{grid-column:2/-1}}
@media(max-width:640px){.duel .row{grid-template-columns:110px 1fr 80px}.g2{grid-template-columns:1fr}.big{font-size:26px}}
@media print{body{background:#fff;color:#111}.card{border-color:#ccc;background:#fff}.sub,.detail,ul.lines,th,.note{color:#444}}
"""


def _ico(level: str) -> str:
    return f'<span class="ico {level}" aria-hidden="true">{_ICON.get(level, "i")}</span>'


def _badge(level: str) -> str:
    return f'<span class="badge {level}">{_ico(level)}{_BADGE_TEXT.get(level, "INFO")}</span>'


def _flag(level: str, text: str) -> str:
    return f'<div class="flag">{_ico(level)}<span>{e(text)}</span></div>'


def _spec_card(card: dict) -> str:
    lines = "".join(f"<li>{e(l)}</li>" for l in card["lines"])
    flags = "".join(_flag(lv, tx) for lv, tx in card["flags"])
    return (f'<div class="card"><div class="eyebrow">{e(card["title"])}</div>'
            f'<div class="headline">{e(str(card["headline"]))}</div><ul class="lines">{lines}</ul>{flags}</div>')


def _bench_card(c: dict) -> str:
    meter = ""
    if c.get("pct"):
        scale = 1.3
        width = max(1.0, min(100.0, c["pct"] / scale * 100))
        meter = (f'<div class="meter" title="{c["pct"] * 100:.0f}% of the expected score">'
                 f'<div class="bar" style="width:{width:.1f}%"></div>'
                 f'<div class="tick" style="left:{100 / scale:.1f}%"></div></div>'
                 f'<div class="meter-cap"><span>{c["pct"] * 100:.0f}% of expected</span><span>white line = expected score</span></div>')
    wide = ' class="wide"' if "/" in str(c["value"]) else ""
    unit = f'<small{wide}>{e(c["unit"])}</small>' if c.get("unit") else ""
    return (f'<div class="card"><div class="bhead"><span class="eyebrow">{e(c["title"])}</span>{_badge(c["badge"])}</div>'
            f'<div class="big">{e(str(c["value"]))}{unit}</div>{meter}<div class="detail">{e(c["detail"])}</div></div>')


def _verdict(ctx: dict) -> str:
    a = ctx["analysis"]
    primary = a.get("primary") or {}
    bal = a.get("balance") or {}
    also = "".join(_flag("warn", f'{s.get("title")}: {s.get("explanation")}') for s in a.get("secondary") or [])
    duel = ""
    cpu_l, gpu_l = bal.get("cpu_limit"), bal.get("gpu_limit")
    if cpu_l and gpu_l:
        top = max(cpu_l, gpu_l)
        prof = ctx["profile"]
        duel = (f'<div class="duel" role="img" aria-label="CPU can prepare about {cpu_l:.0f} FPS, GPU can draw about {gpu_l:.0f} FPS">'
                f'<div class="row"><span>CPU can prepare</span><div class="plot"><div class="bar" style="width:{cpu_l / top * 100:.1f}%" '
                f'title="{e(str(prof.cpu.get("name", "CPU")))}: about {cpu_l:.0f} FPS"></div></div><span class="val">~{cpu_l:.0f} FPS</span></div>'
                f'<div class="row"><span>GPU can draw</span><div class="plot"><div class="bar s2" style="width:{gpu_l / top * 100:.1f}%" '
                f'title="{e(str(prof.gpu.get("name", "GPU")))}: about {gpu_l:.0f} FPS"></div></div><span class="val">~{gpu_l:.0f} FPS</span></div>'
                f'<p class="sub">Typical demanding game at High settings, {e(str(a.get("native", "native resolution")))}. '
                f'Whichever bar is shorter sets your frame rate.</p></div>')
    return (f'<div class="card verdict"><div class="eyebrow">Primary bottleneck</div>'
            f'<div class="title">{e(primary.get("title", "Unknown"))}</div>'
            f'<p class="why">{e(primary.get("explanation", ""))}</p>{duel}'
            f'{"<div class=also>" + also + "</div>" if also else ""}</div>')


def _fps_section(ctx: dict) -> str:
    t = fps_tables(ctx)
    if not t["games"]:
        return '<div class="card">FPS could not be estimated for this hardware.</div>'
    n = len(t["labels"])
    inputs = "".join(f'<input class="tab" type="radio" name="res" id="res{i}"{" checked" if i == 0 else ""}>' for i in range(n))
    labels = "".join(f'<label for="res{i}">{e(lbl)}</label>' for i, lbl in enumerate(t["labels"]))
    panels = []
    for i in range(n):
        rows = []
        for cat, title in (("esports", "Esports, target 144+ FPS"), ("aaa", "AAA, target 60+ FPS")):
            games = [g for g in t["games"] if g["category"] == cat]
            if not games:
                continue
            scale = max(max(g["cells"][i]["avg"] for g in games), games[0]["target"] * 1.25) * 1.04
            rows.append(f'<tr class="group"><td colspan="5">{e(title)}</td></tr>')
            for g in games:
                c = g["cells"][i]
                width = max(0.8, c["avg"] / scale * 100)
                tick = g["target"] / scale * 100
                vram = "" if c["vram_ok"] else ' <span class="note">(short on VRAM)</span>'
                rows.append(
                    f'<tr><td>{e(g["name"])}<div class="note">{e(g["preset"])} preset</div></td>'
                    f'<td><div class="fpsbar" title="{e(g["name"])}: {c["avg"]} FPS average, {c["low"]} FPS 1% low, target {g["target"]}">'
                    f'<div class="bar" style="width:{width:.1f}%"></div><div class="tick" style="left:{tick:.1f}%"></div></div></td>'
                    f'<td class="num"><strong>{c["avg"]}</strong></td><td class="num">{c["low"]}</td>'
                    f'<td>{e(_LIMITER.get(c["limiter"], str(c["limiter"] or "")))}{vram}</td></tr>')
        panels.append(f'<div class="panel p{i}"><div class="scroll"><table><thead><tr><th>Game</th>'
                      f'<th>Average FPS (white line = target)</th><th class="num">Average</th><th class="num">1% low</th>'
                      f'<th>Limited by</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div></div>')
    rec_rows = "".join(
        f'<tr><td>{e(g["name"])}</td><td>{_ico("pass" if g["meets"] else "warn")} {e(g["recommended"])}'
        f'{("<div class=note>" + e(g["note"]) + "</div>") if g.get("note") else ""}</td></tr>' for g in t["games"])
    adjustments = getattr(ctx["profile"], "adjustments", None) or []
    adj = ""
    if adjustments:
        adj = ('<div class="detail">Estimates were adjusted for what the scan found: '
               + "; ".join(f'{e(a["label"])} ({e(a["detail"])})' for a in adjustments) + ".</div>")
    return (f'<div class="card">{inputs}<div class="tabs">{labels}</div>{"".join(panels)}{adj}</div>'
            f'<h2>Best settings for this PC</h2><div class="card"><div class="scroll"><table><thead><tr><th>Game</th>'
            f'<th>Highest quality that still hits the target</th></tr></thead><tbody>{rec_rows}</tbody></table></div></div>')


def _tab_rules(n: int) -> str:
    rules = []
    for i in range(n):
        rules.append(f"#res{i}:checked~.panel.p{i}{{display:block}}")
        rules.append(f"#res{i}:checked~.tabs label[for=res{i}]{{background:var(--s1);border-color:var(--s1);color:#fff}}")
        rules.append(f"#res{i}:focus-visible~.tabs label[for=res{i}]{{outline:2px solid var(--ink);outline-offset:2px}}")
    return "".join(rules)


def _action(a: dict) -> str:
    """One fix button with its plain-English "what this changes" line. Live report only."""
    if a["kind"] == "open":
        return (f'<div class="act" data-id="{e(a["id"])}" data-kind="open"><div class="actrow">'
                f'<button type="button" class="ghost" data-act="apply">{e(a["button"])}</button></div>'
                f'<span class="actmsg" role="status"></span></div>')
    picks = ""
    if a.get("items"):
        rows = "".join(
            f'<label class="pick{" off" if i["locked"] else ""}"><input type="checkbox" value="{e(i["key"])}"'
            f'{" checked" if i["checked"] else ""}{" disabled" if i["locked"] else ""}>'
            f'<span class="pname">{e(i["name"])}</span><span class="chip{" hi" if i["impact"] == "High" else ""}">{e(i["impact"])}</span>'
            f'<span class="sub">{e("Needs administrator rights. Use the Windows button below instead." if i["locked"] else i["note"])}</span></label>'
            for i in a["items"])
        picks = f'<div class="picks">{rows}</div>'
    confirm = ' data-confirm="1"' if a.get("confirm") else ""
    return (f'<div class="act" data-id="{e(a["id"])}" data-kind="apply"{confirm}>'
            f'<p class="sub">What this changes: {e(a["changes"])}</p>{picks}<div class="actrow">'
            f'<button type="button" data-act="apply">{e(a["button"])}</button>'
            f'<button type="button" class="ghost" data-act="keep" hidden>Keep it</button>'
            f'<button type="button" class="ghost" data-act="undo" hidden>Undo</button></div>'
            f'<span class="actmsg" role="status"></span></div>')


def _fixes(ctx: dict, live: dict | None = None, fixable: bool = False) -> str:
    fixes = ctx["analysis"].get("quick_fixes") or []
    if not fixes:
        return f'<div class="card">{_flag("pass", "Nothing obvious to fix. This PC is set up well.")}</div>'
    actions = (live or {}).get("actions") or []
    items = "".join(
        f'<div class="fix"><div class="n">{i}</div><div><strong>{e(f["title"])}</strong>'
        f'<div class="chips"><span class="chip{" hi" if f["impact"] == "High" else ""}">{e(f["impact"])} impact</span>'
        f'<span class="chip">{e(f["cost"])}</span></div><div class="detail" style="margin-top:2px">{e(f["detail"])}</div>'
        + "".join(_action(a) for a in actions if a.get("fix_id") == f.get("id")) + '</div></div>'
        for i, f in enumerate(fixes, 1))
    head = ""
    if actions:
        several = sum(1 for a in actions if a["kind"] == "apply" and not a.get("confirm")) >= 2
        demo = " Demo mode: the buttons work but change nothing." if live.get("demo") else ""
        head = ('<div class="card live"><div><strong>One-click fixes are on.</strong> <span class="sub">Nothing changes until you press '
                'a button. Each one says what it changes and has an Undo. Keep the PC Spec Analyzer window open while you '
                f'use them.{e(demo)}</span></div>'
                + ('<button type="button" id="applyall">Apply all one-click fixes</button>' if several else "") + '</div>')
    elif fixable:
        head = ('<p class="sub" style="margin-bottom:10px">Some of these can be done for you. Run PC Spec Analyzer again and '
                'use the fix buttons in the report it opens.</p>')
    return f'{head}<div class="card">{items}</div>'


def _upgrades(ctx: dict) -> str:
    cards = "".join(
        f'<div class="card tier"><div class="eyebrow">{e(u["tier"])}</div><div class="headline">{e(u["title"])}</div>'
        f'<div class="detail" style="margin-top:0">{e(u["detail"])}</div>'
        f'{("<div class=gain><strong>Expected:</strong> " + e(u["gain"]) + "</div>") if u.get("gain") else ""}</div>'
        for u in ctx["analysis"].get("upgrades") or [])
    return f'<div class="grid g3">{cards}</div>'


def _rank(title: str, rows: list[dict], key: str, unit: str, digits: int = 0, s2: bool = False) -> str:
    if not rows:
        return f'<div class="card rank"><h3>{e(title)}</h3><p class="sub">Nothing notable.</p></div>'
    top = max(r[key] for r in rows) or 1
    body = "".join(
        f'<div class="row"><span class="name" title="{e(r["name"])}">{e(r["name"])}</span>'
        f'<div class="plot"><div class="bar" style="width:{max(1.0, r[key] / top * 100):.1f}%" '
        f'title="{e(r["name"])}: {r[key]:.{digits}f} {unit}"></div></div>'
        f'<span class="val">{r[key]:,.{digits}f} {unit}</span></div>' for r in rows)
    return f'<div class="card rank"><h3>{e(title)}</h3>{body}</div>'


def _background(ctx: dict) -> str:
    procs = ctx["bench"].get("processes") or {}
    if not procs.get("count"):
        return '<div class="card">The process list could not be read.</div>'
    gpu = f', GPU {procs["gpu_total_pct"]:.0f}% busy' if procs.get("gpu_total_pct") is not None else ""
    vram = f', {procs["vram_used_gb"]:.1f} GB of VRAM in use' if procs.get("vram_used_gb") is not None else ""
    intro = (f'<p class="sub" style="margin-bottom:12px">Snapshot taken before the tests: {procs["count"]} processes running, '
             f'CPU {procs.get("cpu_total_pct", 0):.0f}% busy{gpu}{vram}. Anything using CPU or GPU here keeps using it while a game runs. '
             f'Names only, no file paths.</p>')
    cards = (_rank("Most RAM", procs.get("top_ram") or [], "mem_mb", "MB")
             + _rank("Most CPU", procs.get("top_cpu") or [], "cpu_pct", "%", 1)
             + _rank("Most GPU", procs.get("top_gpu") or [], "gpu_pct", "%", 1)
             + _rank("Most VRAM", procs.get("top_vram") or [], "vram_mb", "MB"))
    return intro + f'<div class="grid g2">{cards}</div>'


def _game(ctx: dict) -> str:
    """The optional in-game check: the game against everything else. Empty string when it was not run."""
    gf = game_facts(ctx)
    if not gf:
        return ""
    read = f'<p class="why" style="margin-top:8px">{e(gf["read"])}</p>' if gf["read"] else ""
    head = (f'<div class="card verdict"><div class="eyebrow">Measured in a real game</div>'
            f'<div class="headline">{e(gf["headline"])}</div><p class="sub">{e(gf["intro"])}</p>{read}</div>')
    tiles = ""
    for t in gf["tiles"]:
        wide = ' class="wide"' if "/" in str(t["value"]) else ""
        unit = f'<small{wide}>{e(t["unit"])}</small>' if t.get("unit") else ""
        tiles += (f'<div class="card"><span class="eyebrow">{e(t["title"])}</span>'
                  f'<div class="big">{e(str(t["value"]))}{unit}</div><div class="detail">{e(t["detail"])}</div></div>')
    who = "while the game ran" if gf["detected"] else "during the check"
    ranks = (_rank(f"Background CPU {who}", gf["top_cpu"], "cpu_pct", "%", 1)
             + _rank(f"Background GPU {who}", gf["top_gpu"], "gpu_pct", "%", 1)
             + _rank("Background RAM", gf["top_ram"], "mem_mb", "MB")
             + _rank("Background VRAM", gf["top_vram"], "vram_mb", "MB"))
    note = ('<p class="sub" style="margin:12px 0">Everything below is the load from other programs, with the game left out. '
            'This is what the game was competing with. Names only, no file paths.</p>')
    return (f'<h2>During a game</h2>{head}<div class="grid g4" style="margin-top:12px">{tiles}</div>'
            f'{note}<div class="grid g2">{ranks}</div>')


def _startup(ctx: dict) -> str:
    g = startup_groups(ctx)
    if not g["enabled"] and not g["disabled"]:
        return '<div class="card">No startup entries were found.</div>'
    heavy = g["high"] + g["medium"]
    rows = "".join(f'<tr><td>{e(s["name"])}</td><td><span class="chip{" hi" if s["impact"] == "High" else ""}">{e(s["impact"])}</span></td>'
                   f'<td class="sub">{e(s.get("note") or "")}</td></tr>' for s in heavy)
    table = (f'<div class="scroll"><table><thead><tr><th>Starts with Windows</th><th>Impact</th><th>What it is</th></tr></thead>'
             f'<tbody>{rows}</tbody></table></div>') if heavy else ""
    other = ("<div class=detail><strong>Low impact or not recognised:</strong> " + e(", ".join(s["name"] for s in g["other"])) + "</div>") if g["other"] else ""
    off = ("<div class=detail><strong>Already switched off:</strong> " + e(", ".join(s["name"] for s in g["disabled"])) + "</div>") if g["disabled"] else ""
    how = ('<div class="detail">To switch one off: Ctrl+Shift+Esc, open Startup apps, right-click the program, Disable. '
           'This does not uninstall anything.</div>')
    return (f'<div class="card"><p class="sub" style="margin-bottom:8px">{len(g["enabled"])} programs launch every time this PC turns on '
            f'({len(g["high"])} high impact, {len(g["medium"])} medium).</p>{table}{other}{off}{how}</div>')


def _storage(ctx: dict) -> str:
    rows = []
    for d in storage_rows(ctx):
        if d["used_pct"] is not None:
            usage = (f'<div class="usage" title="{d["used_pct"]:.0f}% full, {e(d["free"])}"><div class="track">'
                     f'<div class="fill" style="width:{min(100, d["used_pct"]):.0f}%"></div></div>'
                     f'<span class="val">{d["used_pct"]:.0f}%</span></div><div class="note">{e(d["free"])}</div>')
        else:
            usage = '<span class="sub">no drive letter</span>'
        tag = ' <span class="chip hi">Windows</span>' if d["is_os"] else (' <span class="chip">external</span>' if d["external"] else "")
        status = {"pass": "OK", "warn": "Check", "fail": d["health"], "info": d["health"]}[d["level"]]
        if d["level"] == "warn":
            status = "Nearly full" if (d["used_pct"] or 0) >= 90 else "Slow for Windows"
        rows.append(f'<tr><td>{e(d["model"])}{tag}</td><td>{e(d["type"])}</td><td class="num">{e(d["size"])}</td>'
                    f'<td>{usage}</td><td>{_ico(d["level"])} {e(status)}<div class="note">Health: {e(d["health"])}</div></td></tr>')
    if not rows:
        return '<div class="card">No drives were detected.</div>'
    return (f'<div class="card"><div class="scroll"><table><thead><tr><th>Drive</th><th>Type</th><th class="num">Size</th>'
            f'<th>Used</th><th>Status</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div></div>')


_LIVE_JS = r"""
(function(){
var base=location.pathname.replace(/[^\/]*$/,"")+"api/",timers={},marks={pass:"\u2713",fail:"\u2715",warn:"!",info:"i"};
function post(p,b){return fetch(base+p,{method:"POST",headers:{"Content-Type":"application/json","X-PCSA":"1"},body:JSON.stringify(b)}).then(function(r){return r.json()})}
function btn(box,act){return box.querySelector('button[data-act="'+act+'"]')}
function say(box,text,level){var m=box.querySelector(".actmsg");m.textContent="";if(!text)return;level=level||"info";
 var i=document.createElement("span");i.className="ico "+level;i.textContent=marks[level];m.appendChild(i);
 var t=document.createElement("span");t.textContent=text;m.appendChild(t)}
function closed(box){say(box,"The PC Spec Analyzer window was closed. Run it again to use the buttons.","fail")}
function reset(box){var a=btn(box,"apply"),u=btn(box,"undo"),k=btn(box,"keep");a.disabled=false;a.textContent=a.dataset.label;
 if(u)u.hidden=true;if(k)k.hidden=true;
 box.querySelectorAll("label.done").forEach(function(l){l.classList.remove("done");var c=l.querySelector("input");c.disabled=false;c.checked=true})}
function done(box,res){var a=btn(box,"apply"),u=btn(box,"undo"),k=btn(box,"keep"),id=box.dataset.id;
 if(box.dataset.kind==="open"){a.disabled=false;say(box,res.message,"pass");return}
 (res.done||[]).forEach(function(key){var c=box.querySelector('input[value="'+key+'"]');if(c){c.checked=false;c.disabled=true;c.parentNode.classList.add("done")}});
 u.hidden=false;var more=box.querySelector("input[type=checkbox]:not(:disabled)");a.disabled=!more;if(!more)a.textContent="Done";
 if(res.confirm_seconds){k.hidden=false;var left=res.confirm_seconds,line=function(){return res.message+" Keep it? It goes back by itself in "+left+" s."};
  say(box,line(),"warn");timers[id]=setInterval(function(){left--;if(left<=0){clearInterval(timers[id]);reset(box);say(box,"Put back, because it was not confirmed.","info")}else say(box,line(),"warn")},1000)}
 else say(box,res.message,"pass")}
document.querySelectorAll(".act").forEach(function(box){var a=btn(box,"apply"),id=box.dataset.id;a.dataset.label=a.textContent;
 box.addEventListener("click",function(ev){var b=ev.target.closest("button");if(!b||b.disabled)return;var act=b.dataset.act;
  if(act==="apply"){var items=[].map.call(box.querySelectorAll("input[type=checkbox]:checked:not(:disabled)"),function(c){return c.value});
   b.disabled=true;say(box,"Working...","info");
   post("apply",{id:id,items:items}).then(function(res){if(res.ok)done(box,res);else{b.disabled=false;say(box,res.message,"fail")}}).catch(function(){b.disabled=false;closed(box)})}
  else if(act==="undo"){clearInterval(timers[id]);b.disabled=true;
   post("undo",{id:id}).then(function(res){b.disabled=false;if(res.ok){reset(box);say(box,res.message,"info")}else say(box,res.message,"fail")}).catch(function(){b.disabled=false;closed(box)})}
  else if(act==="keep"){clearInterval(timers[id]);
   post("keep",{id:id}).then(function(res){if(res.ok){b.hidden=true;say(box,"Kept. Undo is still here if you change your mind.","pass")}else{reset(box);say(box,res.message,"info")}}).catch(function(){closed(box)})}})});
var all=document.getElementById("applyall");
if(all)all.addEventListener("click",function(){all.disabled=true;all.textContent="Applied";
 document.querySelectorAll('.act[data-kind="apply"]:not([data-confirm])').forEach(function(box){var a=btn(box,"apply");if(!a.disabled)a.click()})});
fetch(base+"state").then(function(r){return r.json()}).then(function(st){(st.applied||[]).forEach(function(id){
 var box=document.querySelector('.act[data-id="'+id+'"]');if(box&&!box.querySelector(".picks")){var a=btn(box,"apply");a.disabled=true;a.textContent="Done";btn(box,"undo").hidden=false;say(box,"Already applied.","pass")}})}).catch(function(){});
})();
"""


def build_html(ctx: dict, text_summary: str, live: dict | None = None, fixable: bool = False) -> str:
    """The report. ``live`` (from the fix server) adds working fix buttons. The saved file has none."""
    nick = (ctx.get("nickname") or "").strip()
    title = "PC Spec Report" + (f" - {nick}" if nick else "") + f" - {ctx['date']}"
    n_res = len(ctx["fps"][0]["resolutions"]) if ctx.get("fps") else 0
    css = CSS.replace("TABRULES", _tab_rules(n_res))
    specs = "".join(_spec_card(c) for c in spec_cards(ctx))
    benches = "".join(_bench_card(c) for c in bench_cards(ctx))
    script = ("function pcsaCopy(b){var t=document.getElementById('summary');t.select();"
              "var done=function(){b.textContent='Copied';setTimeout(function(){b.textContent='Copy summary'},1600)};"
              "if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(t.value).then(done,"
              "function(){document.execCommand('copy');done()})}else{document.execCommand('copy');done()}}")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)}</title><style>{css}</style></head><body><div class="wrap">
<div class="top"><div><h1>PC Spec Report{(" <span style='color:var(--ink-2);font-weight:400'>" + e(nick) + "</span>") if nick else ""}</h1>
<div class="sub">{e(ctx["date"])} {e(ctx.get("time", ""))} | {e(APP_NAME)} {e(__version__)}</div></div>
<div class="sub">Hardware, live benchmarks, estimated FPS and upgrade advice</div></div>
{_verdict(ctx)}
<h2>Free fixes to try first</h2>{_fixes(ctx, live, fixable)}
<h2>Upgrade path</h2>{_upgrades(ctx)}
<h2>Estimated FPS</h2>
<p class="sub" style="margin-bottom:10px">Estimates from a hardware database, tuned by this PC's live results. No games were run. Pick a resolution:</p>
{_fps_section(ctx)}
<h2>Benchmarks and health</h2><div class="grid g4">{benches}</div>
{_game(ctx)}
<h2>What is in this PC</h2><div class="grid g3">{specs}</div>
<h2>Storage drives</h2>{_storage(ctx)}
<h2>Running in the background</h2>{_background(ctx)}
<h2>Starts with Windows</h2>{_startup(ctx)}
<h2>Text summary</h2><div class="card"><p class="sub">The same results as plain text, easy to paste into a chat or email.</p>
<button type="button" onclick="pcsaCopy(this)">Copy summary</button>
<details><summary>Show the text</summary><textarea id="summary" readonly>{e(text_summary)}</textarea></details></div>
<footer><div>FPS numbers are estimates. Expect real results within roughly 15-25% depending on the scene, drivers and game patches.</div>
<div>Privacy: this report holds hardware, Windows version, benchmark scores, program names and network speed numbers only.
No user name, IP or MAC address, Wi-Fi name, serial number or file path was collected.</div></footer>
</div><script>{script}{_LIVE_JS if live else ''}</script></body></html>
"""
