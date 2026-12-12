"""Tests for detection helpers, benchmarks maths, reports, the mailer and privacy."""

import io
import json
import os
import re
import sys
import urllib.error

import pytest

from pcanalyzer import benchmarks, cli, facts, hardware, hwdb, mailer, netinfo, startup
from pcanalyzer.analyzer import analyze
from pcanalyzer.estimator import build_profile, estimate_all
from pcanalyzer.report_html import build_html
from pcanalyzer.report_text import build_subject, build_text

from .rigs import HIGH_END, LOW_END, MID_RANGE, rig

DB = hwdb.load_db()

FAKE_BENCH = {
    "processes": {"count": 180, "cpu_total_pct": 6.0, "gpu_total_pct": 12.0, "vram_used_gb": 1.4, "gpu_counters": True,
                  "top_ram": [{"name": "Google Chrome", "mem_mb": 2100}, {"name": "Discord", "mem_mb": 640}],
                  "top_cpu": [{"name": "Google Chrome", "cpu_pct": 9.5}],
                  "top_gpu": [{"name": "Wallpaper Engine", "gpu_pct": 11.0, "vram_mb": 300}],
                  "top_vram": [{"name": "Wallpaper Engine", "vram_mb": 300}]},
    "memory": {"total_gb": 15.9, "available_gb": 3.1, "used_pct": 80.5},
    "cpu": {"ok": True, "seconds": 5.0, "threads_used": 12, "single_raw": 480.0, "multi_raw": 2800.0, "scaling": 5.8,
            "sustain_ratio": 0.99, "single_index": 94.7, "multi_index": 94.8, "single_points": 947, "multi_points": 948,
            "expected_single_points": 980, "expected_multi_points": 980, "single_pct": 0.966, "multi_pct": 0.967,
            "single_badge": "pass", "multi_badge": "pass", "peak_ghz_single": 4.4, "clock_start_ghz": 4.2, "clock_end_ghz": 4.1},
    "thermal": {"cpu_idle_c": 41.0, "cpu_load_c": 78.0, "gpu_c": 52.0, "gpu_load_c": None, "throttling": False, "reason": "",
                "clock_start_ghz": 4.2, "clock_end_ghz": 4.1, "sustain_ratio": 0.99, "badge": "pass"},
    "ram": {"ok": True, "copy_gbps": 11.2, "peak_gbps": 12.0, "block_mb": 128, "badge": "pass"},
    "storage": {"ok": True, "size_mb": 256, "drive": "Test SSD", "drive_type": "NVMe SSD", "seq_write_mbps": 1800.0,
                "seq_read_mbps": 2400.0, "rand_read_iops": 11000, "rand_read_mbps": 43.0, "rand_write_iops": 20000,
                "rand_write_mbps": 78.1, "file_deleted": True, "badges": {}, "badge": "pass"},
    "network": {"ok": True, "online": True, "targets": [
        {"name": "Cloudflare DNS (1.1.1.1)", "kind": "internet", "host": "1.1.1.1", "sent": 10, "received": 10, "ok": True,
         "loss_pct": 0.0, "avg_ms": 18.0, "min_ms": 16.0, "max_ms": 22.0, "jitter_ms": 1.2, "badge": "pass"},
        {"name": "Your router", "kind": "router", "sent": 10, "received": 10, "ok": True, "loss_pct": 0.0, "avg_ms": 1.0,
         "jitter_ms": 0.2, "badge": "pass"}]},
    "speed": {"ok": True, "server": "Cloudflare", "download_mbps": 240.0, "download_mb": 180, "upload_mbps": 22.0,
              "upload_mb": 14, "download_badge": "pass", "upload_badge": "pass"},
}


def make_ctx(system, bench, nickname="Tester"):
    prof = build_profile(system, bench or {}, DB)
    fps = estimate_all(DB, prof)
    return {"system": system, "bench": bench or {}, "profile": prof, "fps": fps,
            "analysis": analyze(system, bench or {}, prof, fps, DB), "nickname": nickname,
            "date": "2026-01-02", "time": "12:00"}


# ---------------------------------------------------------------- RAM / drives / GPU

@pytest.mark.parametrize("part,speed", [
    ("F4-3600C16-8GVKC", 3600), ("F5-6000J3038F16G", 6000), ("CMK16GX4M2B3200C16", 3200),
    ("CMK32GX5M2B6000C36", 6000), ("KF432C16BB/8", 3200), ("KF3200C16D4/16GX", 3200), ("KF560C36-16", 6000),
    ("HX426C16FB3/8", 2666), ("BL8G32C16U4B.M8FE1", 3200), ("TEAMGROUP-UD4-3200", 3200),
    ("AX4U320016G16A-SB10", 3200), ("M378A1K43CB2-CTD", None), ("", None), ("HMA81GU6CJR8N-VK", None),
])
def test_rated_speed_from_part(part, speed):
    assert hardware.rated_speed_from_part(part) == speed


def test_channel_detection():
    stick = lambda loc, bank="": {"locator": loc, "bank": bank}
    assert hardware.detect_channels([])[0] == "unknown"
    assert hardware.detect_channels([stick("DIMM_A1")])[0] == "single"
    assert hardware.detect_channels([stick("DIMM_A1")], soldered=True)[0] == "unknown"
    assert hardware.detect_channels([stick("DIMM_A2"), stick("DIMM_B2")])[:2] == ("dual", True)
    assert hardware.detect_channels([stick("DIMM_A1"), stick("DIMM_A2")])[:2] == ("single", True)
    assert hardware.detect_channels([stick("ChannelA-DIMM0"), stick("ChannelB-DIMM0")])[0] == "dual"
    assert hardware.detect_channels([stick("DIMM 0", "P0 CHANNEL A"), stick("DIMM 0", "P0 CHANNEL B")])[0] == "dual"
    assert hardware.detect_channels([stick("DIMM 1"), stick("DIMM 2")])[:2] == ("dual", False)
    four = [stick(f"DIMM_{c}1") for c in "ABCD"]
    assert hardware.detect_channels(four)[0] == "quad"


def test_drive_types():
    t = hardware._drive_type
    assert t(4, 17, 0, "Samsung SSD 980 PRO") == "NVMe SSD"
    assert t(4, 11, 0, "Crucial MX500") == "SATA SSD"
    assert t(3, 11, 7200, "WDC WD10EZEX") == "HDD"
    assert t(0, 7, None, "Seagate Expansion") == "External drive"
    assert t(0, 7, None, "SanDisk Extreme SSD") == "External SSD"
    assert t(3, 7, 5400, "WD My Passport") == "External HDD"


def test_vram_rounding_and_driver_names():
    assert hardware._round_vram(12 * 1024 ** 3 - 150 * 1024 ** 2) == 12.0
    assert hardware._round_vram(8 * 1024 ** 3) == 8.0
    assert hardware._round_vram(2 * 1024 ** 3) == 2.0
    assert hardware._round_vram(0) is None
    assert hardware._friendly_driver("NVIDIA", "32.0.15.6094", None) == "560.94"
    assert hardware._friendly_driver("AMD", "32.0.12033.1030", "25.3.1") == "Adrenalin 25.3.1"
    assert hardware._friendly_driver("Intel", "32.0.101.6078", None) == "101.6078"


# ---------------------------------------------------------------- startup / network

def test_startup_helpers_keep_names_only():
    assert startup._exe_stem(r'"C:\Users\someone\AppData\Local\Discord\Update.exe" --processStart Discord.exe') == "Discord"
    assert startup._exe_stem(r"C:\Program Files\Steam\steam.exe -silent") in ("Program", "steam")
    assert startup._exe_stem(r'"C:\Program Files (x86)\Steam\steam.exe" -silent') == "steam"
    assert startup._tidy("MicrosoftEdgeAutoLaunch_0123456789ABCDEF0123456789ABCDEF") == "MicrosoftEdgeAutoLaunch"
    assert startup._store_name("SpotifyAB.SpotifyMusic_zpdnekdrzrea0") == "Spotify"
    assert startup._store_name("Microsoft.549981C3F5F10_8wekyb3d8bbwe") == "Cortana"
    known = DB["startup_known"]["apps"]
    assert startup.classify("Discord", "Discord", known)["impact"] == "Medium"
    assert startup.classify("SecurityHealth", "SecurityHealthSystray", known)["keep"] is True
    assert startup.classify("SomethingNobodyKnows", "abc", known)["impact"] == "Unknown"


def test_startup_database_is_well_formed():
    for app in DB["startup_known"]["apps"]:
        assert app["impact"] in ("High", "Medium", "Low")
        assert app["match"] and all(m == m.lower() for m in app["match"])


def test_adapter_types_and_wifi_band():
    t = netinfo._adapter_type
    assert t("Intel(R) Ethernet Controller I225-V", 14, False) == "Ethernet"
    assert t("Intel(R) Wi-Fi 6 AX200 160MHz", 9, False) == "Wi-Fi"
    assert t("WireGuard Tunnel", 0, True) == "VPN"
    assert t("Bluetooth Device (Personal Area Network)", 10, False) == "Bluetooth"
    assert t("Hyper-V Virtual Ethernet Adapter", 14, True) == "Virtual"
    assert netinfo._band_from_channel(6, {}) == "2.4 GHz"
    assert netinfo._band_from_channel(36, {}) == "5 GHz"
    assert netinfo._band_from_channel(149, {}) == "5 GHz"
    assert netinfo._band_from_channel(37, {}) == "6 GHz"


# ---------------------------------------------------------------- benchmark maths

def test_ping_stats_and_router_hides_address():
    s = benchmarks._ping_stats("Cloudflare DNS (1.1.1.1)", "internet", [20.0, 22.0, None, 21.0], host="1.1.1.1")
    assert s["loss_pct"] == 25.0 and s["avg_ms"] == 21.0 and s["jitter_ms"] == 1.5 and s["badge"] == "fail"
    r = benchmarks._ping_stats("Your router", "router", [1.0, 2.0])
    assert "host" not in r and r["badge"] == "pass"
    dead = benchmarks._ping_stats("Google DNS (8.8.8.8)", "internet", [None, None], host="8.8.8.8")
    assert dead["ok"] is False and dead["loss_pct"] == 100.0


def test_thermal_check_flags_clock_drop_and_heat():
    ok = benchmarks.thermal_check({"clock_start_ghz": 4.5, "clock_end_ghz": 4.4, "sustain_ratio": 0.99}, {}, {})
    assert not ok["throttling"] and ok["badge"] == "pass"
    drop = benchmarks.thermal_check({"clock_start_ghz": 4.5, "clock_end_ghz": 3.2, "sustain_ratio": 0.8}, {}, {})
    assert drop["throttling"] and "GHz" in drop["reason"] and drop["badge"] == "fail"
    hot = benchmarks.thermal_check({"sustain_ratio": 1.0}, {"cpu": 50}, {"cpu": 97})
    assert hot["throttling"] and "97" in hot["reason"]
    warm = benchmarks.thermal_check({"sustain_ratio": 1.0, "clock_start_ghz": 4.0, "clock_end_ghz": 4.0}, {}, {"cpu": 88})
    assert not warm["throttling"] and warm["badge"] == "warn"


def test_cpu_work_unit_is_deterministic():
    from pcanalyzer import cpubench
    assert cpubench.work_unit() == cpubench.work_unit()
    units, elapsed, first_half, slices = cpubench.run_for(0.3, slice_seconds=0.1)
    assert units > 0 and 0.25 < elapsed < 2 and first_half <= units and slices


def test_calibration_is_set():
    cal = DB["calibration"]
    assert cal["st_raw_per_index"] > 0 and cal["mt_raw_per_index"] > 0


# ---------------------------------------------------------------- reports

@pytest.mark.parametrize("spec", [LOW_END, MID_RANGE, HIGH_END])
@pytest.mark.parametrize("bench", [None, FAKE_BENCH])
def test_reports_build_for_every_rig(spec, bench):
    ctx = make_ctx(rig(**spec), bench)
    text = build_text(ctx)
    html = build_html(ctx, text)
    assert "VERDICT" in text and "ESTIMATED FPS" in text and "UPGRADE PATH" in text
    assert html.startswith("<!DOCTYPE html>") and "</html>" in html
    for game in ("Valorant", "Cyberpunk 2077", "Elden Ring"):
        assert game in text and game in html
    assert "\u2014" not in text and "\u2014" not in html          # house style: no em dashes


def test_html_is_self_contained():
    ctx = make_ctx(rig(**MID_RANGE), FAKE_BENCH)
    html = build_html(ctx, build_text(ctx))
    assert not re.search(r"https?://", html), "the report must not reference anything on the web"
    assert "<link" not in html and "src=" not in html and "@import" not in html


def test_html_escapes_untrusted_text():
    system = rig(**MID_RANGE)
    system["startup"] = [{"name": "<script>alert(1)</script>", "enabled": True, "impact": "High", "note": "x"}]
    ctx = make_ctx(system, FAKE_BENCH, nickname='<img src=x onerror="1">')
    html = build_html(ctx, build_text(ctx))
    assert "<script>alert(1)</script>" not in html and '<img src=x' not in html


def test_empty_scan_still_produces_reports():
    ctx = make_ctx({}, {})
    text = build_text(ctx)
    assert build_html(ctx, text) and "VERDICT" in text


def test_bench_cards_cover_all_tests():
    ctx = make_ctx(rig(**MID_RANGE), FAKE_BENCH)
    keys = [c["key"] for c in facts.bench_cards(ctx)]
    assert keys == ["cpu_single", "cpu_multi", "thermal", "ram", "storage", "ping", "speed"]
    assert all(c["badge"] in ("pass", "warn", "fail", "info") for c in facts.bench_cards(ctx))


def test_subject_and_nickname_cleaning():
    assert build_subject("Mason", "2026-01-02") == "PC Spec Report - Mason - 2026-01-02"
    assert build_subject("", "2026-01-02") == "PC Spec Report - Anonymous - 2026-01-02"
    assert cli.clean_nickname("  Big\r\nMike <b>  ") == "Big Mike b"
    assert len(cli.clean_nickname("x" * 200)) == 40


# ---------------------------------------------------------------- mailer

class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_mailer_without_key_does_nothing(monkeypatch):
    monkeypatch.setattr(mailer, "get_access_key", lambda: "")
    monkeypatch.setattr(mailer.urllib.request, "urlopen", lambda *a, **k: pytest.fail("must not touch the network"))
    assert mailer.send_summary("s", "t")["status"] == "no_key"
    assert mailer.write_browser_sender("s", "t", "n", "report.html") is None


def test_mailer_success_and_payload(monkeypatch):
    seen = {}

    def fake(req, timeout=0):
        seen["url"], seen["body"], seen["headers"] = req.full_url, json.loads(req.data), dict(req.header_items())
        return _Resp(b'{"success": true, "message": "Email sent successfully!"}')

    monkeypatch.setattr(mailer.urllib.request, "urlopen", fake)
    r = mailer.send_summary("PC Spec Report - A - 2026-01-02", "hello", "A", key="k" * 36)
    assert r["sent"] and r["status"] == "sent"
    assert seen["url"] == "https://api.web3forms.com/submit"
    assert seen["body"]["subject"] == "PC Spec Report - A - 2026-01-02" and seen["body"]["message"] == "hello"
    assert set(seen["body"]) == {"access_key", "subject", "from_name", "name", "message"}


@pytest.mark.parametrize("exc,status", [
    (urllib.error.URLError("offline"), "offline"), (TimeoutError(), "offline"), (OSError("net down"), "offline"),
    (urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b'{"message":"This method is not allowed"}')), "blocked"),
    (urllib.error.HTTPError("u", 400, "Bad", {}, io.BytesIO(b'{"message":"Invalid key"}')), "rejected"),
    (urllib.error.HTTPError("u", 500, "Oops", {}, io.BytesIO(b"<html>")), "rejected"),
    (ValueError("anything"), "error"),
])
def test_mailer_never_raises(monkeypatch, exc, status):
    def boom(*a, **k):
        raise exc

    monkeypatch.setattr(mailer.urllib.request, "urlopen", boom)
    r = mailer.send_summary("s", "t", key="k" * 36)
    assert r["sent"] is False and r["status"] == status


def test_browser_sender_page(tmp_path):
    report = tmp_path / "PC_Report_2026-01-02.html"
    report.write_text("x", encoding="utf-8")
    path = mailer.write_browser_sender("Subject </script>", "body </script> text", "Nick", str(report), key="k" * 36)
    try:
        page = open(path, encoding="utf-8").read()
        assert "api.web3forms.com/submit" in page and report.resolve().as_uri() in page
        assert page.count("</script>") == 1, "summary text must not be able to close the script tag"
    finally:
        os.remove(path)


def test_key_is_not_in_the_repository():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ignore = open(os.path.join(root, ".gitignore"), encoding="utf-8").read()
    assert "pcanalyzer/_build_config.py" in ignore


# ---------------------------------------------------------------- privacy (live, Windows only)

@pytest.mark.skipif(sys.platform != "win32", reason="live hardware scan needs Windows")
def test_live_scan_holds_no_personal_identifiers():
    import socket

    system = hardware.detect_all()
    blob = json.dumps(system, default=str).lower()
    user = (os.environ.get("USERNAME") or "").lower()
    host = (os.environ.get("COMPUTERNAME") or socket.gethostname() or "").lower()
    if len(user) >= 5:
        assert user not in blob, "Windows user name leaked into the scan"
    if len(host) >= 5:
        assert host not in blob, "computer name leaked into the scan"
    assert not re.search(r"\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", blob), "a MAC address leaked into the scan"
    private_ip = r"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\d.])"
    assert not re.search(private_ip, blob), "a private IP address leaked into the scan"
    assert "\\users\\" not in blob and "c:\\\\" not in blob, "a file path leaked into the scan"
    assert system["cpu"]["name"]


# ---------------------------------------------------------------- network advice

def _fix_ids(network_bench):
    system = rig(**MID_RANGE)
    bench = dict(FAKE_BENCH, network=network_bench)
    ctx = make_ctx(system, bench)
    return [f["id"] for f in ctx["analysis"]["quick_fixes"]]


def test_blocked_pings_are_not_called_packet_loss():
    dead = lambda name, kind: benchmarks._ping_stats(name, kind, [None] * 10)
    blocked = {"ok": False, "online": False, "targets": [dead("Cloudflare DNS (1.1.1.1)", "internet"),
                                                         dead("Google DNS (8.8.8.8)", "internet")]}
    assert "loss" not in _fix_ids(blocked)
    # one server blocked while the other answers cleanly is still not packet loss
    clean = benchmarks._ping_stats("Cloudflare DNS (1.1.1.1)", "internet", [20.0] * 10)
    assert "loss" not in _fix_ids({"ok": True, "online": True, "targets": [clean, dead("Google DNS (8.8.8.8)", "internet")]})


def test_real_packet_loss_is_flagged():
    lossy = benchmarks._ping_stats("Cloudflare DNS (1.1.1.1)", "internet", [20.0] * 8 + [None, None])
    assert "loss" in _fix_ids({"ok": True, "online": True, "targets": [lossy]})
