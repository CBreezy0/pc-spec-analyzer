"""Command-line entry point: prompts, runs the scan, writes the reports, sends the summary."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from . import APP_NAME, __version__

LINE = "-" * 66


def _parse(argv) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="PC-Spec-Analyzer", description="Hardware scan, quick benchmarks, FPS estimates "
                                "and upgrade advice for a Windows gaming PC.")
    p.add_argument("--nickname", help="name shown on the report and in the email subject (skips the prompt)")
    p.add_argument("--no-email", action="store_true", help="never send the summary; keep everything on this PC")
    p.add_argument("--no-open", action="store_true", help="do not open the report in the browser")
    p.add_argument("--no-speedtest", action="store_true", help="skip the internet speed test (saves up to about 350 MB of data)")
    p.add_argument("--skip-bench", action="store_true", help="hardware scan and estimates only, no benchmarks")
    p.add_argument("--quick", action="store_true", help="shorter benchmarks (less accurate)")
    p.add_argument("--game-check", action="store_true", help="after the tests, measure CPU and GPU use while you play a game")
    p.add_argument("--game-wait", type=int, default=120, metavar="SEC",
                   help="seconds you get to reach a match before measuring starts (default 120)")
    p.add_argument("--game-seconds", type=int, default=60, metavar="SEC", help="how long to measure in the game (default 60)")
    p.add_argument("--no-fix", action="store_true", help="do not offer one-click fixes in the report")
    p.add_argument("--fix-demo", action="store_true", help="show the one-click fix buttons but change nothing")
    p.add_argument("--fix-wait", type=int, default=0, metavar="SEC",
                   help="keep the fix buttons live for this many seconds instead of waiting for Enter (for automated runs)")
    p.add_argument("--undo", action="store_true", help="put back every setting this tool changed on this PC, then exit")
    p.add_argument("--out", metavar="DIR", help="folder for the report files (default: next to the program)")
    p.add_argument("--json", action="store_true", help="also save the raw scan data as JSON")
    p.add_argument("--yes", "-y", action="store_true", help="no prompts, no 'press Enter' at the end")
    p.add_argument("--calibrate", action="store_true", help="maintainers: measure this PC to set the benchmark baseline")
    p.add_argument("--version", action="store_true", help="print the version and exit")
    return p.parse_args(argv)


def _say(text: str = "") -> None:
    try:
        print(text, flush=True)
    except Exception:
        try:
            print(text.encode("ascii", "replace").decode("ascii"), flush=True)
        except Exception:
            pass


def _interactive() -> bool:
    try:
        return bool(sys.stdin and sys.stdin.isatty() and sys.stdout and sys.stdout.isatty())
    except Exception:
        return False


def clean_nickname(raw: str | None) -> str:
    """Keep the nickname short and harmless (it goes into a file name-free subject line)."""
    s = re.sub(r"[\x00-\x1f\x7f<>]", " ", raw or "")
    return re.sub(r"\s+", " ", s).strip()[:40]


def _output_dir(arg: str | None) -> Path:
    candidates = []
    if arg:
        candidates.append(Path(arg))
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent)
    candidates += [Path.cwd(), Path.home() / "Desktop", Path(tempfile.gettempdir())]
    for c in candidates:
        try:
            c.mkdir(parents=True, exist_ok=True)
            probe = c / f".pcsa_write_test_{os.getpid()}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return c
        except Exception:
            continue
    return Path(tempfile.gettempdir())


def _pause(args) -> None:
    if args.yes or not _interactive():
        return
    try:
        input("\nPress Enter to close this window.")
    except Exception:
        pass


def _undo_all() -> int:
    from . import fixes
    if not fixes.load_applied():
        _say("Nothing to undo: this tool has not changed any settings on this PC.")
        return 0
    for title, ok in fixes.undo_all():
        _say(f"  [{'ok' if ok else 'XX'}] {'Put back' if ok else 'Could not put back'}: {title}")
    return 0


def _offer_undo() -> None:
    """If an earlier run changed settings here, say so and offer to put them back."""
    from . import fixes
    entries = fixes.load_applied()
    if not entries:
        return
    _say(f" Last time, this tool changed {len(entries)} setting(s) on this PC:")
    for entry in entries[-8:]:
        _say(f"   - {entry.get('title')} ({entry.get('when')})")
    try:
        raw = input(' Type "undo" to put them all back, or press Enter to keep them: ')
    except (EOFError, KeyboardInterrupt):
        raw = ""
    if raw.strip().lower() == "undo":
        for title, ok in fixes.undo_all():
            _say(f"   [{'ok' if ok else 'XX'}] {'Put back' if ok else 'Could not put back'}: {title}")
    _say()


def _calibrate(db: dict) -> int:
    from . import benchmarks, hardware
    from .hwdb import match_cpu
    system = {"cpu": hardware.detect_cpu(), "system": {"form_factor": "desktop"}}
    entry = match_cpu(system["cpu"].get("name") or "", db, system["cpu"].get("cores"), system["cpu"].get("threads"))
    _say(f"CPU: {system['cpu'].get('name')}  (database: {entry.get('source')}, st={entry.get('st')}, mt={entry.get('mt')})")
    if entry.get("source") != "database":
        _say("This CPU is not in data/hardware_db.json, so it cannot be used as the reference.")
        return 1
    runs = []
    bare = dict(db, calibration={})
    for i in range(3):
        r = benchmarks.cpu_benchmark(system, bare, 5.0)
        if not r.get("ok"):
            _say(f"run {i + 1}: failed ({r.get('error')})")
            continue
        runs.append(r)
        _say(f"run {i + 1}: single {r['single_raw']:.1f}  multi {r['multi_raw']:.1f} units/s")
    if not runs:
        return 1
    st = max(r["single_raw"] for r in runs)
    mt = max(r["multi_raw"] for r in runs)
    _say("\nPut these in the \"calibration\" block of data/hardware_db.json:")
    _say(json.dumps({"reference_cpu": entry.get("db_name") or entry.get("name"),
                     "python": f"{sys.version_info.major}.{sys.version_info.minor}",
                     "st_raw_per_index": round(st / entry["st"], 4), "mt_raw_per_index": round(mt / entry["mt"], 4)}, indent=2))
    return 0


def main(argv=None) -> int:
    args = _parse(argv)
    if args.version:
        _say(f"{APP_NAME} {__version__}")
        return 0
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass

    from . import native
    color = native.enable_ansi()
    from .hwdb import load_db
    db = load_db()
    if args.calibrate:
        return _calibrate(db)
    if args.undo:
        return _undo_all()

    from . import mailer
    key = mailer.get_access_key()
    will_email = bool(key) and not args.no_email

    _say(LINE)
    _say(f" {APP_NAME} {__version__}")
    _say(LINE)
    _say(" Checks this PC's hardware, runs a short benchmark (about 45 seconds),")
    _say(" then builds a report with estimated game FPS and upgrade advice.")
    _say()
    _say(" It reads:   hardware specs, Windows version, benchmark scores, names of")
    _say("             startup and background programs, display and network speeds.")
    _say(" It never reads: your name or user name, IP or MAC address, Wi-Fi name,")
    _say("             serial numbers, files or folder paths.")
    _say(" It changes nothing on this PC unless you press a fix button in the report.")
    if not args.no_speedtest and not args.skip_bench:
        _say(" Heads up: the internet speed test uses up to about 350 MB of data.")
    _say()
    if will_email:
        _say(" When it finishes, a text summary of the results is emailed to the person")
        _say(" who shared this tool with you. The same text is saved next to this")
        _say(" program so you can read exactly what was sent.")
    else:
        _say(" Nothing is sent anywhere: the report is saved on this PC only.")
    _say(LINE)

    if not args.yes and _interactive():
        _offer_undo()

    nickname = clean_nickname(args.nickname)
    if args.nickname is None and not args.yes and _interactive():
        try:
            if will_email:
                raw = input(' Nickname for the report (optional). Type "local" to not send anything: ')
            else:
                raw = input(" Nickname for the report (optional, press Enter to skip): ")
        except (EOFError, KeyboardInterrupt):
            raw = ""
        if will_email and raw.strip().lower() in ("local", "skip", "no", "n", "none"):
            will_email, raw = False, ""
            _say(" OK. Nothing will be sent.")
        nickname = clean_nickname(raw)

    game_check = args.game_check
    if not game_check and not args.yes and _interactive():
        _say()
        _say(" Optional in-game check: after the tests you start a game and play for about")
        _say(" 3 minutes while this measures what is using your CPU and graphics card.")
        try:
            raw = input(" Do the in-game check too? Type y for yes, or press Enter to skip: ")
        except (EOFError, KeyboardInterrupt):
            raw = ""
        game_check = raw.strip().lower() in ("y", "yes")
    _say()

    from . import benchmarks, hardware
    from .analyzer import analyze
    from .estimator import build_profile, estimate_all
    from .progress import Progress
    from .report_html import build_html
    from .report_text import build_subject, build_text

    stages = [("Reading hardware", 4)] + ([] if args.skip_bench else list(benchmarks.STAGES)) + [("Building the report", 1)]
    progress = Progress(stages, enabled=True, color=color)
    started = time.perf_counter()

    # 1. hardware ----------------------------------------------------------------
    progress.start("Reading hardware")
    seen = {"n": 0}

    def step(_label):
        seen["n"] += 1
        progress.tick(min(0.95, seen["n"] / 10))

    system = hardware.detect_all(step)
    gpu = next((g for g in system.get("gpus") or [] if g.get("type") != "virtual"), {})
    progress.done(f"{(system.get('cpu') or {}).get('display', 'CPU')} + {gpu.get('display', 'graphics')}")

    # 2. benchmarks ---------------------------------------------------------------
    bench: dict = {}
    if not args.skip_bench:
        gateway = None
        try:
            from .netinfo import gateway_for_ping
            gateway = gateway_for_ping()
        except Exception:
            gateway = None
        try:
            bench = benchmarks.run_all(system, db, progress, quick=args.quick,
                                       speedtest=not args.no_speedtest, gateway=gateway)
        except KeyboardInterrupt:
            progress.finish()
            _say("\n Stopped. No report was written.")
            return 130
        except Exception as exc:
            progress.finish()
            _say(f"  Benchmarks stopped early ({type(exc).__name__}). The report will use hardware data only.")
            bench = {}
        gateway = None

    # 2b. optional in-game check ------------------------------------------------------
    if game_check:
        progress.finish()
        try:
            from .gamecheck import run_game_check
            bench["game"] = run_game_check(db.get("game_processes"), max(0, args.game_wait), max(4, args.game_seconds),
                                           say=_say, interactive=not args.yes and _interactive())
        except KeyboardInterrupt:
            _say("\n  In-game check stopped. Carrying on with the report.")
        except Exception as exc:
            _say(f"  In-game check failed ({type(exc).__name__}). Carrying on without it.")
        _say()

    # 3. analysis and reports -------------------------------------------------------
    progress.start("Building the report")
    now = datetime.now()
    prof = build_profile(system, bench, db)
    fps = estimate_all(db, prof)
    analysis = analyze(system, bench, prof, fps, db)
    ctx = {"system": system, "bench": bench, "profile": prof, "fps": fps, "analysis": analysis,
           "nickname": nickname, "date": now.strftime("%Y-%m-%d"), "time": now.strftime("%H:%M")}
    text = build_text(ctx)

    # One-click fixes: work out what can be offered. Nothing is changed here.
    actions: list[dict] = []
    if not args.no_fix:
        try:
            from . import fixes
            from .startup import detect_startup
            _, startup_refs = detect_startup(db, with_refs=True)
            actions = fixes.plan(system, analysis, startup_refs)
        except Exception:
            actions = []
    live_fixes = bool(actions) and not args.no_open and (bool(args.fix_wait) or (not args.yes and _interactive()))
    html = build_html(ctx, text, fixable=bool(actions))
    out_dir = _output_dir(args.out)
    html_path = out_dir / f"PC_Report_{ctx['date']}.html"
    txt_path = out_dir / f"PC_Summary_{ctx['date']}.txt"
    html_path.write_text(html, encoding="utf-8")
    txt_path.write_text(text, encoding="utf-8")
    if args.json:
        raw = {"system": system, "bench": bench, "analysis": analysis, "fps": fps,
               "profile": {"cpu": prof.cpu, "gpu": prof.gpu, "adjustments": prof.adjustments}}
        (out_dir / f"PC_Data_{ctx['date']}.json").write_text(json.dumps(raw, indent=1, default=str), encoding="utf-8")
    progress.done(f"done in {time.perf_counter() - started:.0f} s")
    progress.finish()

    # 3b. live report with working fix buttons ---------------------------------------
    server = None
    if live_fixes:
        try:
            from . import fixes
            from .fixserver import FixServer
            live = {"actions": fixes.public(actions), "demo": args.fix_demo}
            server = FixServer(build_html(ctx, text, live=live), actions, dry_run=args.fix_demo).start()
        except Exception:
            server = None

    # 4. email ----------------------------------------------------------------------
    sender_page = None
    mail_note = "Not sent (local only)."
    if will_email:
        subject = build_subject(nickname, ctx["date"])
        result = mailer.send_summary(subject, text, nickname, key=key)
        if result["sent"]:
            mail_note = "Summary emailed."
        elif result["status"] == "blocked" and not args.no_open:
            sender_page = mailer.write_browser_sender(subject, text, nickname, str(html_path), key=key,
                                                      next_url=server.url if server else None)
            mail_note = ("Summary is being sent through your browser." if sender_page
                         else "Summary could not be sent. The report is saved on this PC.")
        else:
            mail_note = "Summary could not be sent (offline or blocked). The report is saved on this PC."

    # 5. show ------------------------------------------------------------------------
    primary = analysis.get("primary") or {}
    _say()
    _say(LINE)
    _say(f" Verdict: {primary.get('title', 'see the report')}")
    for i, fix in enumerate((analysis.get("quick_fixes") or [])[:3], 1):
        _say(f"   Fix {i}: {fix['title']}")
    _say(LINE)
    _say(f" Report:  {html_path}")
    _say(f" Summary: {txt_path}")
    _say(f" Email:   {mail_note}")
    if server:
        ready = sum(1 for a in actions if a["kind"] == "apply")
        _say(f" Fixes:   {ready} one-click fix(es) ready in the report." + (" Demo mode: nothing will change." if args.fix_demo else ""))
        _say("          Nothing changes until you press a button there. Keep this window open.")
    if not args.no_open:
        try:
            import webbrowser
            if sender_page:
                webbrowser.open(Path(sender_page).resolve().as_uri())
            else:
                webbrowser.open(server.url if server else Path(html_path).resolve().as_uri())
        except Exception:
            _say(" Could not open the browser. Open the report file above by hand.")
    if server:
        try:
            if args.fix_wait:
                time.sleep(args.fix_wait)
            else:
                input("\n Press Enter here when you are finished with the report. ")
        except (EOFError, KeyboardInterrupt):
            pass
        server.stop()
        if server.changed:
            _say()
            _say(" Changed on this PC:")
            for line in server.changed:
                _say(f"   - {line}")
            _say(" To undo later, run this program again. It will offer to put everything back.")
    else:
        _pause(args)
    if sender_page:
        try:
            if args.yes or not _interactive():
                time.sleep(12)   # give the browser time to read the page before it is removed
            os.remove(sender_page)
        except OSError:
            pass
    return 0
