"""FPS estimator + bottleneck analyzer tests on low-end, mid-range and high-end mock rigs."""

import re

import pytest

from pcanalyzer import hwdb
from pcanalyzer.analyzer import analyze
from pcanalyzer.estimator import build_profile, estimate_all

from .rigs import HIGH_END, LOW_END, MID_RANGE, TOP_END, rig

DB = hwdb.load_db()
TIERS = {"Budget Fix", "Best Value Upgrade", "High-End Jump", "No upgrade needed"}


def run(system, bench=None):
    prof = build_profile(system, bench or {}, DB)
    fps = estimate_all(DB, prof)
    return prof, fps, analyze(system, bench or {}, prof, fps, DB)


def game(fps, gid):
    return next(g for g in fps if g["id"] == gid)


def at(fps, gid, label):
    return next(r for r in game(fps, gid)["resolutions"] if r["label"] == label)


def preset(fps, gid, name):
    return next(p for p in game(fps, gid)["presets_native"] if p["preset"] == name)


# --------------------------------------------------------------------------- #
# Database integrity
# --------------------------------------------------------------------------- #

def test_database_integrity():
    assert 10 <= len(DB["games"]) <= 12
    for g in DB["games"]:
        names = [p["name"] for p in g["presets"]]
        assert g["compare"] in names, g["id"]
        costs = [p["gpu_fps"] for p in g["presets"]]
        assert costs == sorted(costs, reverse=True), f"{g['id']} presets must go light -> heavy"
        assert g["category"] in ("esports", "aaa")
        assert g["target_fps"] == (144 if g["category"] == "esports" else 60)
    for key, c in DB["cpus"].items():
        for f in ("name", "st", "mt", "game", "cores", "threads", "socket"):
            assert f in c, f"{key} missing {f}"
        assert c["threads"] >= c["cores"] >= 2
        assert key == key.lower()
    for key, g in DB["gpus"].items():
        assert g["score"] > 0 and g["vram"] > 0 and key == key.lower()
    assert sum(1 for g in DB["gpus"].values() if g.get("upgrade_tier")) >= 6
    for sock, p in DB["platforms"].items():
        if sock.startswith("_"):
            continue
        for k in p["cpu_upgrades"]:
            assert k in DB["cpus"]


@pytest.mark.parametrize("name,key", [
    ("12th Gen Intel(R) Core(TM) i5-12400F", "i5-12400f"),
    ("Intel(R) Core(TM) i7-8700K CPU @ 3.70GHz", "i7-8700k"),
    ("Intel(R) Core(TM) Ultra 7 265K", "ultra 7 265k"),
    ("AMD Ryzen 5 5600X 6-Core Processor", "ryzen 5600x"),
    ("AMD Ryzen 7 7800X3D 8-Core Processor", "ryzen 7800x3d"),
    ("AMD Ryzen AI 9 HX 370 w/ Radeon 890M", "ryzen ai 370"),
    ("11th Gen Intel(R) Core(TM) i7-1165G7 @ 2.80GHz", "i7-1165g7"),
    ("13th Gen Intel(R) Core(TM) i9-13900HX", "i9-13900hx"),
])
def test_cpu_key(name, key):
    assert hwdb.cpu_key(name) == key


@pytest.mark.parametrize("name,kind,key", [
    ("NVIDIA GeForce RTX 4070 Ti SUPER", "discrete", "rtx 4070 ti super"),
    ("NVIDIA GeForce RTX 3050 Ti Laptop GPU", "discrete", "rtx 3050 ti laptop"),
    ("AMD Radeon RX 7900 XTX", "discrete", "rx 7900 xtx"),
    ("Radeon RX 580 Series", "discrete", "rx 580"),
    ("Intel(R) Arc(TM) B580 Graphics", "discrete", "arc b580"),
    ("Intel(R) UHD Graphics 770", "integrated", None),
    ("AMD Radeon(TM) Graphics", "integrated", None),
    ("AMD Radeon(TM) RX Vega 11 Graphics", "integrated", None),
    ("Microsoft Basic Render Driver", "virtual", None),
])
def test_gpu_classify_and_match(name, kind, key):
    assert hwdb.classify_gpu(name) == kind
    if kind != "virtual":
        m = hwdb.match_gpu(name, DB)
        assert m["key"] == key
        assert m["source"] == "database"


def test_f_suffix_and_alias_fallbacks():
    assert hwdb.match_cpu("Intel Core i5-13600KF", DB)["key"] == "i5-13600k"
    assert hwdb.match_cpu("Intel Core i3-10105F", DB)["key"] == "i3-10105"
    assert hwdb.match_cpu("AMD Ryzen 5 PRO 5650G", DB)["key"] == "ryzen 5600g"
    assert hwdb.match_gpu("NVIDIA GeForce RTX 3050", DB, vram_gb=6)["score"] < \
        hwdb.match_gpu("NVIDIA GeForce RTX 3050", DB, vram_gb=8)["score"]


# --------------------------------------------------------------------------- #
# Never crash on unknown hardware
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("cpu,gpu", [
    ("", ""), (None, None),
    ("VIA Nano X2 U4025", "Matrox G200eW"),
    ("Intel(R) Xeon(R) CPU E5-2680 v4 @ 2.40GHz", "NVIDIA Quadro P2000"),
    ("AMD Ryzen Threadripper PRO 7995WX 96-Cores", "NVIDIA RTX A6000"),
    ("Intel(R) N100", "Intel(R) UHD Graphics"),
    ("Snapdragon(R) X Elite - X1E80100 - Qualcomm(R) Oryon(TM) CPU", "Qualcomm(R) Adreno(TM) X1-85 GPU"),
    ("AMD Ryzen 7 9850X3D 8-Core Processor", "NVIDIA GeForce RTX 6070 Ti"),
])
def test_unknown_hardware_never_crashes(cpu, gpu):
    system = rig(cpu, gpu, vram=None, cores=None, threads=None)
    prof, fps, result = run(system)
    assert len(fps) == len(DB["games"])
    for g in fps:
        for r in g["resolutions"]:
            assert 0 < r["low"] <= r["avg"] < 2000
        assert g["recommended"]["text"]
    assert result["primary"]["kind"] in ("GPU", "CPU", "RAM", "Storage", "Thermal", "Display")
    assert isinstance(result["upgrades"], list) and isinstance(result["quick_fixes"], list)


def test_empty_system_dict():
    prof, fps, result = run({})
    assert fps and result["primary"]["explanation"]


def test_future_hardware_estimates_reasonably():
    new = hwdb.match_gpu("NVIDIA GeForce RTX 6070 Ti", DB)
    assert new["source"] == "estimated"
    assert new["score"] > hwdb.match_gpu("NVIDIA GeForce RTX 5070 Ti", DB)["score"] * 0.9
    cpu = hwdb.match_cpu("AMD Ryzen 7 9850X3D 8-Core Processor", DB, cores=8, threads=16)
    assert cpu["source"] == "estimated" and cpu["game"] > 140 and cpu["socket"] == "AM5"


# --------------------------------------------------------------------------- #
# Low-end rig: i3-8100 / GTX 1050 Ti / 8GB single-channel / HDD / 1080p60
# --------------------------------------------------------------------------- #

def test_low_end_rig():
    system = rig(**LOW_END)
    prof, fps, result = run(system)
    cp = at(fps, "cyberpunk", "1080p")
    assert 12 <= cp["avg"] <= 40, cp["avg"]
    assert at(fps, "wukong", "1080p")["avg"] < 30
    assert 70 <= at(fps, "valorant", "1080p")["avg"] <= 220
    assert at(fps, "cyberpunk", "4K")["avg"] < 15
    rec = game(fps, "cyberpunk")["recommended"]
    assert rec["preset"] == "Low" and rec["res"] in ("720p", "1080p")
    assert result["primary"]["kind"] in ("RAM", "GPU")
    kinds = {result["primary"]["kind"]} | {s["kind"] for s in result["secondary"]}
    assert {"RAM", "Storage"} <= kinds
    ids = {f["id"] for f in result["quick_fixes"]}
    assert "os_hdd" in ids and "ram_single" in ids
    tiers = [u["tier"] for u in result["upgrades"]]
    assert 2 <= len(tiers) <= 3 and set(tiers) <= TIERS
    assert "RAM" in result["upgrades"][0]["title"].upper() or "GB" in result["upgrades"][0]["title"]
    assert len(prof.adjustments) >= 3


# --------------------------------------------------------------------------- #
# Mid-range rig: Ryzen 5 5600 / RTX 3060 12GB / 16GB dual / NVMe / 1080p144
# --------------------------------------------------------------------------- #

def test_mid_range_rig():
    system = rig(**MID_RANGE)
    prof, fps, result = run(system)
    assert prof.cpu["source"] == "database" and prof.gpu["source"] == "database"
    assert not prof.adjustments
    assert 60 <= at(fps, "cyberpunk", "1080p")["avg"] <= 85
    assert 65 <= at(fps, "rdr2", "1080p")["avg"] <= 95
    assert 35 <= at(fps, "wukong", "1080p")["avg"] <= 60
    assert 70 <= at(fps, "warzone", "1080p")["avg"] <= 105
    assert 240 <= at(fps, "valorant", "1080p")["avg"] <= 450
    assert 130 <= at(fps, "cs2", "1080p")["avg"] <= 215
    assert 105 <= at(fps, "apex", "1080p")["avg"] <= 150
    assert at(fps, "eldenring", "1080p")["avg"] == 60
    assert 38 <= at(fps, "cyberpunk", "1440p")["avg"] <= 62
    assert 18 <= at(fps, "cyberpunk", "4K")["avg"] <= 34
    rec = game(fps, "cyberpunk")["recommended"]
    assert rec["meets"] and rec["res"] == "1080p" and rec["preset"] in ("High", "Ultra")
    val = game(fps, "valorant")["recommended"]
    assert val["meets"] and val["avg"] >= 144 and val["preset"] == "High"
    assert result["primary"]["kind"] == "GPU"
    tiers = [u["tier"] for u in result["upgrades"]]
    assert 2 <= len(tiers) <= 3 and set(tiers) <= TIERS
    assert any("graphics card" in u["title"] for u in result["upgrades"])
    assert "5800X3D" in result["upgrades"][-1]["title"] or "9800X3D" in result["upgrades"][-1]["title"] \
        or "graphics card" in result["upgrades"][-1]["title"]


# --------------------------------------------------------------------------- #
# High-end rigs
# --------------------------------------------------------------------------- #

def test_high_end_rig():
    system = rig(**HIGH_END)
    prof, fps, result = run(system)
    assert 85 <= at(fps, "cyberpunk", "4K")["avg"] <= 130
    assert 65 <= preset(fps, "cyberpunk", "Ultra")["avg"] <= 110
    assert 45 <= at(fps, "wukong", "4K")["avg"] <= 85
    assert at(fps, "valorant", "4K")["avg"] >= 400
    assert at(fps, "cs2", "1080p")["avg"] >= 330
    assert at(fps, "eldenring", "4K")["avg"] == 60
    rec = game(fps, "cyberpunk")["recommended"]
    assert rec["meets"] and rec["res"] == "4K" and rec["preset"] == "Ultra"
    assert result["primary"]["kind"] == "GPU"
    assert result["primary"]["severity"] < 65
    assert "healthy" in result["primary"]["explanation"]
    assert not any(f["impact"] == "High" for f in result["quick_fixes"])


def test_top_end_rig_has_no_pointless_upgrades():
    system = rig(**TOP_END)
    prof, fps, result = run(system)
    assert result["upgrades"]
    for u in result["upgrades"]:
        assert "5090" not in u["title"] and "9800X3D" not in u["title"]
    assert at(fps, "cyberpunk", "4K")["avg"] > 100


# --------------------------------------------------------------------------- #
# Bottleneck verdicts
# --------------------------------------------------------------------------- #

def test_cpu_bound_rig():
    system = rig("Intel(R) Core(TM) i5-8400 CPU @ 2.80GHz", "NVIDIA GeForce RTX 4070", vram=12, hz=144)
    prof, fps, result = run(system)
    assert result["primary"]["kind"] == "CPU"
    titles = " | ".join(u["title"] for u in result["upgrades"])
    assert "CPU" in titles or "platform" in titles


def test_gpu_bound_rig():
    system = rig("AMD Ryzen 7 7800X3D 8-Core Processor", "NVIDIA GeForce GTX 1660 SUPER", vram=6,
                 ram_gb=32, ddr="DDR5", speed=6000, res=(2560, 1440), hz=165)
    prof, fps, result = run(system)
    assert result["primary"]["kind"] == "GPU"
    assert result["primary"]["severity"] >= 60
    assert "graphics card" in result["upgrades"][0]["title"]
    assert all("CPU" not in u["title"] or "+" in u["title"] for u in result["upgrades"])


def test_display_bound_60hz_monitor():
    system = rig("AMD Ryzen 5 7600 6-Core Processor", "NVIDIA GeForce RTX 4070 SUPER", vram=12,
                 ram_gb=32, ddr="DDR5", speed=6000, res=(1920, 1080), hz=60)
    _, _, result = run(system)
    assert result["primary"]["kind"] == "Display"


def test_monitor_stuck_at_60hz_is_flagged():
    system = rig(**{**MID_RANGE, "hz": 60, "max_hz": 144})
    _, _, result = run(system)
    assert any(f["id"] == "refresh" and f["impact"] == "High" for f in result["quick_fixes"])
    assert result["primary"]["kind"] == "Display"


def test_thermal_throttling_is_primary():
    system = rig(**MID_RANGE)
    bench = {"thermal": {"throttling": True, "cpu_load_c": 98, "reason": "the CPU hit 98°C and its clock dropped 22%"}}
    prof, fps, result = run(system, bench)
    assert result["primary"]["kind"] == "Thermal"
    assert any(f["id"] == "thermal" for f in result["quick_fixes"])
    base_prof, base_fps, _ = run(rig(**MID_RANGE))
    assert at(fps, "valorant", "1080p")["avg"] < at(base_fps, "valorant", "1080p")["avg"]


def test_laptop_gets_laptop_advice():
    system = rig("12th Gen Intel(R) Core(TM) i7-12700H", "NVIDIA GeForce RTX 3060 Laptop GPU", vram=6,
                 ram_gb=16, laptop=True, res=(1920, 1080), hz=144)
    prof, fps, result = run(system)
    assert prof.gpu["key"] == "rtx 3060 laptop"
    assert all("drop-in" not in u["title"] for u in result["upgrades"])
    assert result["upgrades"]


# --------------------------------------------------------------------------- #
# Model behaviour
# --------------------------------------------------------------------------- #

def test_faster_gpu_never_lowers_fps():
    order = ["NVIDIA GeForce GTX 1650", "NVIDIA GeForce RTX 3060", "NVIDIA GeForce RTX 4070",
             "NVIDIA GeForce RTX 4080", "NVIDIA GeForce RTX 5090"]
    last = 0
    for g in order:
        _, fps, _ = run(rig("AMD Ryzen 7 7800X3D 8-Core Processor", g, vram=24, res=(2560, 1440)))
        v = at(fps, "cyberpunk", "1440p")["avg"]
        assert v > last
        last = v


def test_higher_resolution_never_raises_fps():
    _, fps, _ = run(rig(**MID_RANGE))
    for g in fps:
        by = {r["label"]: r["avg"] for r in g["resolutions"]}
        assert by["1080p"] >= by["1440p"] >= by["4K"]
        for r in g["resolutions"]:
            assert r["low"] <= r["avg"]


def test_heavier_presets_never_raise_fps():
    _, fps, _ = run(rig(**MID_RANGE))
    for g in fps:
        vals = [p["avg"] for p in g["presets_native"]]
        assert vals == sorted(vals, reverse=True), g["id"]


def test_single_channel_penalty():
    dual = run(rig(**MID_RANGE))[1]
    single = run(rig(**{**MID_RANGE, "sticks": 1, "channel": "single"}))[1]
    assert at(single, "valorant", "1080p")["avg"] < at(dual, "valorant", "1080p")["avg"] * 0.95
    assert at(single, "valorant", "1080p")["low"] < at(dual, "valorant", "1080p")["low"] * 0.9
    igpu = dict(cpu="AMD Ryzen 5 5600G with Radeon Graphics", gpu="AMD Radeon(TM) Graphics", vram=0.5, hz=60)
    i_dual = run(rig(**igpu))[1]
    i_single = run(rig(**{**igpu, "sticks": 1, "channel": "single"}))[1]
    assert at(i_single, "cs2", "1080p")["avg"] < at(i_dual, "cs2", "1080p")["avg"] * 0.8


def test_integrated_graphics_are_realistic():
    igpu = dict(cpu="AMD Ryzen 5 5600G with Radeon Graphics", gpu="AMD Radeon(TM) Graphics", vram=0.5, hz=60)
    prof, fps, result = run(rig(**igpu))
    assert prof.gpu["integrated"]
    assert preset(fps, "cyberpunk", "Low")["avg"] < 30
    assert preset(fps, "valorant", "Low")["avg"] > 60
    assert result["primary"]["kind"] == "GPU"


def test_vram_shortfall_hurts():
    base = dict(cpu="AMD Ryzen 7 7800X3D 8-Core Processor", gpu="NVIDIA GeForce RTX 3070", res=(3840, 2160),
                ram_gb=32, ddr="DDR5", speed=6000)
    p8, f8, _ = run(rig(**base, vram=8))
    p16, f16, _ = run(rig(**base, vram=16))
    u8, u16 = preset(f8, "cyberpunk", "Ultra"), preset(f16, "cyberpunk", "Ultra")
    assert not u8["vram_ok"] and u16["vram_ok"]
    assert u8["avg"] < u16["avg"] and u8["low"] < u16["low"]


def test_cpu_benchmark_below_baseline_scales_estimates():
    base = run(rig(**MID_RANGE))[1]
    slow = run(rig(**MID_RANGE), {"cpu": {"single_pct": 0.6, "multi_pct": 0.6}})[1]
    assert at(slow, "valorant", "1080p")["avg"] < at(base, "valorant", "1080p")["avg"] * 0.8
    fine = run(rig(**MID_RANGE), {"cpu": {"single_pct": 0.97, "multi_pct": 1.02}})[1]
    assert at(fine, "valorant", "1080p")["avg"] == at(base, "valorant", "1080p")["avg"]


def test_recommendation_text_format():
    for spec in (LOW_END, MID_RANGE, HIGH_END, TOP_END):
        _, fps, _ = run(rig(**spec))
        for g in fps:
            assert re.match(r"^(720p|1080p|1440p|4K|\d+x\d+) .+, ~\d+ FPS", g["recommended"]["text"]), \
                g["recommended"]["text"]


def test_ultrawide_native_resolution():
    system = rig(**{**MID_RANGE, "res": (3440, 1440)})
    _, fps, result = run(system)
    labels = [r["label"] for r in game(fps, "cyberpunk")["resolutions"]]
    assert labels == ["3440x1440", "1080p", "1440p", "4K"]
    by = {r["label"]: r["avg"] for r in game(fps, "cyberpunk")["resolutions"]}
    assert by["1440p"] > by["3440x1440"] > by["4K"]
    assert "3440x1440" in result["primary"]["title"]


def test_quick_fixes_flags():
    system = rig(**{**MID_RANGE, "used_pct": 95})
    system["ram"].update({"xmp_suspect": True, "xmp_note": "DDR4 running at 2133 MT/s."})
    system["gpus"][0].update({"driver_age_days": 700, "driver_date": "2025-01-10"})
    system["network"] = {"type": "Wi-Fi", "wifi": {"signal_pct": 40, "band": "2.4 GHz"},
                         "adapters": [{"type": "Ethernet", "connected": False}]}
    system["startup"] = [{"name": n, "enabled": True, "impact": "High"} for n in ("A", "B", "C")]
    bench = {"memory": {"used_pct": 91},
             "processes": {"top_ram": [{"name": "chrome.exe", "mem_mb": 4000}],
                           "top_cpu": [{"name": "miner.exe", "cpu_pct": 22.0}],
                           "top_gpu": [{"name": "wallpaper32.exe", "gpu_pct": 15.0}]},
             "network": {"targets": [{"kind": "internet", "avg_ms": 40, "jitter_ms": 12, "loss_pct": 5}]}}
    _, _, result = run(system, bench)
    ids = {f["id"] for f in result["quick_fixes"]}
    for expected in ("xmp", "bg_ram", "bg_cpu", "bg_gpu", "wifi", "loss", "startup"):
        assert expected in ids, expected
    assert any(i.startswith("full_") for i in ids) and any(i.startswith("driver_") for i in ids)
    impacts = [f["impact"] for f in result["quick_fixes"]]
    assert impacts == sorted(impacts, key=lambda i: {"High": 0, "Medium": 1, "Low": 2}[i])
