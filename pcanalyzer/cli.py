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

    # 3. analysis and reports -------------------------------------------------------
    progress.start("Building the report")
    now = datetime.now()
    prof = build_profile(system, bench, db)
    fps = estimate_all(db, prof)
    analysis = analyze(system, bench, prof, fps, db)
    ctx = {"system": system, "bench": bench, "profile": prof, "fps": fps, "analysis": analysis,
           "nickname": nickname, "date": now.strftime("%Y-%m-%d"), "time": now.strftime("%H:%M")}
    text = build_text(ctx)
    html = build_html(ctx, text)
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

    # 4. email ----------------------------------------------------------------------
    sender_page = None
    mail_note = "Not sent (local only)."
    if will_email:
        subject = build_subject(nickname, ctx["date"])
        result = mailer.send_summary(subject, text, nickname, key=key)
        if result["sent"]:
            mail_note = "Summary emailed."
        elif result["status"] == "blocked" and not args.no_open:
            sender_page = mailer.write_browser_sender(subject, text, nickname, str(html_path), key=key)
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
    if not args.no_open:
        try:
            import webbrowser
            webbrowser.open(Path(sender_page or html_path).resolve().as_uri())
        except Exception:
            _say(" Could not open the browser. Open the report file above by hand.")
    _pause(args)
    if sender_page:
        try:
            if args.yes or not _interactive():
                time.sleep(12)   # give the browser time to read the page before it is removed
            os.remove(sender_page)
        except OSError:
            pass
    return 0
