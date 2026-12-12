"""Tests for the in-game check, the one-click fixes and the local server behind the fix buttons.

Nothing here changes a real Windows setting: the registry, powercfg and the display calls are faked.
"""

import http.client
import json
import os
import re

import pytest

from pcanalyzer import benchmarks, cli, fixes, gamecheck, hwdb, startup
from pcanalyzer.facts import game_facts
from pcanalyzer.fixserver import FixServer
from pcanalyzer.report_html import build_html
from pcanalyzer.report_text import build_text

from .rigs import MID_RANGE, rig
from .test_app import FAKE_BENCH, make_ctx

DB = hwdb.load_db()
GAMES = DB["game_processes"]
GB, MB = 1024 ** 3, 1024 ** 2


# ---------------------------------------------------------------- in-game check

def _sample(game_gpu=90.0, game_cpu=22.0, gpu_total=96.0, core_max=70.0, bg_cpu=6.0, temp=71, front="Counter-Strike 2",
            game=("Counter-Strike 2", "known", "cs2")):
    label, kind, raw = game
    return {"cpu_total": game_cpu + bg_cpu + 3, "core_max": core_max, "gpu_total": gpu_total, "vram_used": 7 * GB,
            "gpu_temp": temp, "front": front,
            "procs": {label: {"cpu": game_cpu, "gpu": game_gpu, "vram": 5 * GB, "kind": kind, "raw": raw},
                      "chrome": {"cpu": bg_cpu, "gpu": 4.0, "vram": 600 * MB, "kind": "front_only", "raw": "chrome"},
                      "discord": {"cpu": 3.0, "gpu": 1.0, "vram": 200 * MB, "kind": "front_only", "raw": "discord"}}}


def test_game_names_from_process_names():
    assert gamecheck.known_game_name("cs2", GAMES) == "Counter-Strike 2"
    assert gamecheck.known_game_name("FortniteClient-Win64-Shipping", GAMES) == "Fortnite"
    assert gamecheck.known_game_name("notepad", GAMES) is None
    assert gamecheck.tidy_game_name("Marvel-Win64-Shipping.exe") == "Marvel"
    assert gamecheck.tidy_game_name("SomeGame.exe") == "SomeGame"
    for g in GAMES:
        if "match" in g:
            assert g["name"] and all(p == p.lower() and "\\" not in p and "/" not in p for p in g["match"])


def test_game_is_split_from_background():
    res = gamecheck.aggregate([_sample() for _ in range(10)], memory={"Counter-Strike 2": 4 * GB, "chrome": 2 * GB})
    assert res["ok"] and res["detected"] and res["game"]["name"] == "Counter-Strike 2"
    assert res["game"]["gpu_pct"] == 90.0 and res["game"]["cpu_pct"] == 22.0 and res["game"]["mem_mb"] == 4096
    assert res["background"]["cpu_pct"] == 9.0 and res["background"]["gpu_pct"] == 5.0
    assert [r["name"] for r in res["top_cpu"]] == ["chrome", "discord"]
    assert all(r["name"] != "Counter-Strike 2" for r in res["top_gpu"] + res["top_ram"] + res["top_vram"])
    assert res["limit"] == "gpu" and "graphics card" in res["limit_text"]
    assert res["gpu_temp_max_c"] == 71 and res["vram_used_gb"] == 7.0 and res["seconds"] == 20


def test_unknown_game_in_front_is_found_and_tidied():
    unknown = ("somegame-win64-shipping", "maybe", "SomeGame-Win64-Shipping")
    res = gamecheck.aggregate([_sample(game=unknown, front="somegame-win64-shipping", game_gpu=60, gpu_total=62)] * 6)
    assert res["detected"] and res["game"]["name"] == "SomeGame" and res["game"]["known"] is False
    assert res["game"]["in_front_pct"] == 100


def test_browser_video_is_not_called_a_game():
    s = _sample()
    s["procs"] = {"chrome": {"cpu": 12.0, "gpu": 55.0, "vram": 900 * MB, "kind": "front_only", "raw": "chrome"},
                  "dwm": {"cpu": 1.0, "gpu": 40.0, "vram": 300 * MB, "kind": "never", "raw": "dwm"}}
    s["front"] = "dwm"
    res = gamecheck.aggregate([s] * 5)
    assert res["ok"] and res["detected"] is False and res["game"] is None and res["limit"] is None
    assert gamecheck.aggregate([]) == {"ok": False, "reason": "no samples"}


@pytest.mark.parametrize("gpu,core,expected", [(97, 60, "gpu"), (85, 95, "balanced"), (55, 95, "cpu"), (50, 50, "headroom")])
def test_limit_read(gpu, core, expected):
    res = gamecheck.aggregate([_sample(gpu_total=gpu, core_max=core)] * 4)
    assert res["limit"] == expected and res["limit_text"]


def test_gpu_usage_is_read_like_task_manager():
    a, b = "luid_0x00000000_0x0001E3D4", "luid_0x00000000_0x0000AAAA"
    rows = [(f"pid_100_{a}_phys_0_eng_0_engtype_3D", 60.0), (f"pid_100_{a}_phys_0_eng_1_engtype_3D", 20.0),
            (f"pid_100_{a}_phys_0_eng_2_engtype_VideoDecode", 10.0), (f"pid_200_{a}_phys_0_eng_0_engtype_3D", 15.0),
            (f"pid_300_{b}_phys_0_eng_0_engtype_3D", 50.0), ("garbage", 99.0), (f"pid_400_{a}_phys_0_eng_0_engtype_3D", 0.0)]
    per_pid, total = benchmarks.gpu_engine_usage(rows)
    assert per_pid == {100: 80.0, 200: 15.0, 300: 50.0}
    assert total == 95.0                                        # busiest engine type on one adapter, never both added
    assert benchmarks.gpu_engine_usage([(f"pid_1_{a}_phys_0_eng_0_engtype_3D", 70.0), (f"pid_2_{a}_phys_0_eng_0_engtype_3D", 70.0)])[1] == 100.0


def test_game_check_shows_up_in_both_reports_and_advice():
    game = gamecheck.aggregate([_sample(bg_cpu=24.0, temp=93)] * 8, memory={"chrome": 3 * GB})
    ctx = make_ctx(rig(**MID_RANGE), dict(FAKE_BENCH, game=game))
    facts = game_facts(ctx)
    assert facts and facts["detected"] and facts["name"] == "Counter-Strike 2"
    text, html = build_text(ctx), None
    html = build_html(ctx, text)
    assert "DURING A GAME" in text and "Counter-Strike 2" in text
    assert "During a game" in html and "Counter-Strike 2" in html
    ids = [f["id"] for f in ctx["analysis"]["quick_fixes"]]
    assert "game_bg_cpu" in ids and "game_gpu_hot" in ids and "bg_cpu" not in ids

    plain = make_ctx(rig(**MID_RANGE), FAKE_BENCH)
    assert game_facts(plain) is None and "During a game" not in build_html(plain, build_text(plain))

    none = gamecheck.aggregate([dict(_sample(), procs={}, front=None)] * 3)
    ctx = make_ctx(rig(**MID_RANGE), dict(FAKE_BENCH, game=none))
    assert "DURING A GAME" in build_text(ctx) and "During a game" in build_html(ctx, build_text(ctx))


def test_game_check_can_be_skipped_without_a_keyboard():
    said = []
    res = gamecheck.run_game_check(GAMES, wait_seconds=0, sample_seconds=0.2, say=lambda *a: said.append(" ".join(a)),
                                   interactive=False, beep=False, interval=0.1)
    assert isinstance(res, dict) and "ok" in res and said


# ---------------------------------------------------------------- fixes: what gets offered

BAL, HIGH, ULT, SAVER = fixes.GUID_BALANCED, fixes.GUID_HIGH, fixes.GUID_ULTIMATE, fixes.GUID_SAVER
PLANS = {BAL: "Balanced", HIGH: "High performance", SAVER: "Power saver"}


def _plan(system, refs=None, admin=False, power=(BAL, PLANS)):
    ctx = make_ctx(system, FAKE_BENCH)
    return ctx, fixes.plan(system, ctx["analysis"], refs or {}, admin=admin, power=power)


def _by_id(actions):
    return {a["id"]: a for a in actions}


def test_every_action_belongs_to_a_fix_in_the_report():
    system = rig(**dict(MID_RANGE, hz=60, max_hz=144))
    system["os"].update(game_mode=False, background_recording=True)
    system["displays"][0]["device"] = r"\\.\DISPLAY1"
    ctx, actions = _plan(system)
    fix_ids = {f["id"] for f in ctx["analysis"]["quick_fixes"]}
    assert {"power_plan", "game_mode", "bg_recording", "refresh"} <= fix_ids
    assert {a["id"] for a in actions} == {"power_plan", "game_mode", "bg_recording", "refresh:0"}
    assert all(a["fix_id"] in fix_ids and a["button"] for a in actions)
    assert all(a["changes"] for a in actions if a["kind"] == "apply")
    assert _by_id(actions)["refresh:0"]["confirm"] is True and _by_id(actions)["refresh:0"]["data"]["hz"] == 144


def test_power_plan_choices():
    desktop = rig(**MID_RANGE)
    assert _by_id(_plan(desktop)[1])["power_plan"]["data"]["guid"] == HIGH
    assert _by_id(_plan(desktop, power=(BAL, dict(PLANS, **{ULT: "Ultimate Performance"})))[1])["power_plan"]["data"]["guid"] == ULT
    # only Balanced exists (common on newer PCs): use the Windows power mode instead
    assert "power_mode" in _by_id(_plan(desktop, power=(BAL, {BAL: "Balanced"}))[1])
    # a laptop on Power saver goes to Balanced, never to a plan that cooks the battery
    laptop = rig(**dict(MID_RANGE, laptop=True))
    laptop["os"]["power_plan"] = "Power saver"
    action = _by_id(_plan(laptop, power=(SAVER, PLANS))[1])["power_plan"]
    assert action["data"]["guid"] == BAL and "Balanced" in action["button"]
    # already fine: nothing offered
    good = rig(**MID_RANGE)
    good["os"]["power_plan"] = "High performance"
    assert not [a for a in _plan(good, power=(HIGH, PLANS))[1] if a["id"].startswith("power")]


def test_power_mode_only_counts_on_the_balanced_plan():
    from pcanalyzer.hardware import power_mode_for
    custom = "f36f0023-6d2f-4647-afba-7f3d8afcb772"   # a copied Ultimate Performance plan, as gaming tools make
    assert power_mode_for(custom, "Balanced") is None                     # Windows' "no mode", not a real setting
    assert power_mode_for(fixes.GUID_HIGH, "Balanced") is None
    assert power_mode_for(fixes.GUID_BALANCED, "Balanced") == "Balanced"
    assert power_mode_for(fixes.GUID_BALANCED, "Best performance") == "Best performance"
    assert power_mode_for(custom, "Best performance") == "Best performance"
    assert power_mode_for("", "Balanced") == "Balanced"                   # plan unknown: keep what Windows said
    assert power_mode_for(custom, None) is None


def test_no_power_mode_line_or_button_on_a_plan_without_one():
    system = rig(**MID_RANGE)
    system["os"].update(power_plan="Ultimate Performance (ExitLag)", power_mode=None)
    ctx, actions = _plan(system, power=("f36f0023-6d2f-4647-afba-7f3d8afcb772", dict(PLANS)))
    assert "(mode:" not in build_text(ctx)
    assert not [a for a in actions if a["id"] == "power_mode"]
    # a laptop on a custom saver plan with no power mode gets the Settings page, not a button that does nothing
    laptop = rig(**dict(MID_RANGE, laptop=True))
    laptop["os"].update(power_plan="My power saver", power_mode=None)
    _, actions = _plan(laptop, power=("11111111-2222-3333-4444-555555555555", {}))
    power = [a for a in actions if a["fix_id"] == "power_plan"]
    assert power and all(a["id"] != "power_mode" for a in power)


def test_desktops_are_not_told_about_running_unplugged():
    slow = dict(FAKE_BENCH, cpu=dict(FAKE_BENCH["cpu"], single_pct=0.7))
    desktop = next(f for f in make_ctx(rig(**MID_RANGE), slow)["analysis"]["quick_fixes"] if f["id"] == "cpu_slow")
    laptop = next(f for f in make_ctx(rig(**dict(MID_RANGE, laptop=True)), slow)["analysis"]["quick_fixes"]
                  if f["id"] == "cpu_slow")
    assert "unplugged" not in str(desktop) and "unplugged" in str(laptop)


def test_exe_file_details_follow_the_app_version():
    import importlib.util
    from pathlib import Path
    import pcanalyzer
    path = Path(__file__).resolve().parent.parent / "tools" / "write_version_info.py"
    spec = importlib.util.spec_from_file_location("write_version_info", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    text = mod.version_info()
    nums = tuple(int(n) for n in pcanalyzer.__version__.split(".")) + (0,)
    assert f"filevers={nums}" in text and f"'ProductVersion', '{pcanalyzer.__version__}'" in text
    assert "'OriginalFilename', 'PC-Spec-Analyzer.exe'" in text and pcanalyzer.APP_NAME in text


def test_refresh_without_a_device_only_opens_settings():
    system = rig(**dict(MID_RANGE, hz=60, max_hz=165))
    actions = _plan(system)[1]
    assert "open:display" in _by_id(actions) and not [a for a in actions if a["id"].startswith("refresh")]


def _startup_system():
    system = rig(**MID_RANGE)
    names = [("Teams", "High"), ("Launcher", "Medium"), ("Vendor Suite", "High"), ("Audio driver", "Low"), ("Store App", "Medium")]
    system["startup"] = [{"name": n, "enabled": True, "impact": i, "note": f"{n} note", "keep": False} for n, i in names]
    system["startup"].append({"name": "Antivirus", "enabled": True, "impact": "High", "note": "", "keep": True})
    system["startup"].append({"name": "Old thing", "enabled": False, "impact": "High", "note": "", "keep": False})
    refs = {"Teams": [{"root": "HKCU", "kind": "Run", "value": "com.teams", "enabled": True}],
            "Launcher": [{"root": "HKCU", "kind": "StartupFolder", "value": "Launcher.lnk", "enabled": True}],
            "Vendor Suite": [{"root": "HKLM", "kind": "Run32", "value": "VendorSuite", "enabled": True}],
            "Audio driver": [{"root": "HKLM", "kind": "Run", "value": "Audio", "enabled": True}],
            "Store App": [{"root": "HKCU", "store": "Vendor.App_abc123", "task": "StartupTask", "enabled": True}],
            "Antivirus": [{"root": "HKLM", "kind": "Run", "value": "AV", "enabled": True}],
            "Old thing": [{"root": "HKCU", "kind": "Run", "value": "Old", "enabled": False}]}
    return system, refs


def test_startup_fix_only_lists_what_is_safe_to_switch_off():
    system, refs = _startup_system()
    actions = _by_id(_plan(system, refs)[1])
    items = {i["name"]: i for i in actions["startup"]["items"]}
    assert set(items) == {"Teams", "Launcher", "Vendor Suite", "Store App"}       # no "keep", no Low, no disabled
    assert items["Teams"]["checked"] and not items["Launcher"]["checked"]          # only High impact is pre-ticked
    assert items["Vendor Suite"]["locked"] and not items["Vendor Suite"]["checked"]  # all-users entry, not admin
    assert "open:startupapps" in actions
    as_admin = _by_id(_plan(system, refs, admin=True)[1])
    assert not any(i["locked"] for i in as_admin["startup"]["items"]) and "open:startupapps" not in as_admin


def test_page_never_sees_registry_locations():
    system, refs = _startup_system()
    system["displays"][0].update(hz=60, max_hz=144, device=r"\\.\DISPLAY7")
    ctx, actions = _plan(system, refs)
    public = fixes.public(actions)
    blob = json.dumps(public)
    for secret in ("com.teams", "Launcher.lnk", "Vendor.App_abc123", "HKCU", "HKLM", "DISPLAY7", BAL, HIGH):
        assert secret not in blob
    text = build_text(ctx)
    live = build_html(ctx, text, live={"actions": public, "demo": False})
    static = build_html(ctx, text, fixable=True)
    assert 'data-act="apply"' in live and "Apply all one-click fixes" in live and "api/" in live
    assert "data-act" not in static and "api/" not in static and "applyall" not in static
    assert "Run PC Spec Analyzer again" in static
    for html in (live, static):
        assert not re.search(r"https?://", html) and "StartupApproved" not in html and "com.teams" not in html
    assert "DISPLAY7" not in json.dumps(ctx["analysis"]) + text + static + live


def test_live_startup_scan_keeps_locations_out_of_the_report():
    items, refs = startup.detect_startup(DB, with_refs=True)
    assert isinstance(items, list) and isinstance(refs, dict)
    assert all("refs" not in i and "entry" not in i for i in items)
    assert set(refs) == {i["name"] for i in items}
    assert startup.detect_startup(DB) == items


def _fake_startup_registry(monkeypatch, tmp_path):
    """Steam and Discord in the Run key, the new Microsoft Teams as a Store startup task, all switched on."""
    pkg, task = "MSTeams_8wekyb3d8bbwe", "TeamsTfwStartupTask"
    run = {("HKCU", False): {"Steam": r'"C:\Program Files (x86)\Steam\steam.exe" -silent',
                             "Discord": r'"C:\Users\someone\AppData\Local\Discord\Update.exe" --processStart Discord.exe'}}
    subkeys = {startup._STORE_APPS: [pkg], f"{startup._STORE_APPS}\\{pkg}": [task]}
    values = {f"{startup._APPROVED}\\Run": {"Steam": bytes.fromhex("020000000000000000000000")},
              f"{startup._STORE_APPS}\\{pkg}\\{task}": {"State": 2}}
    monkeypatch.setattr(startup, "IS_WINDOWS", True)
    monkeypatch.setattr(startup, "reg_values", lambda root, path, wow64_32=False: run.get((root, wow64_32), {}))
    monkeypatch.setattr(startup, "reg_subkeys", lambda root, path: subkeys.get(path, []) if root == "HKCU" else [])
    monkeypatch.setattr(startup, "reg_value", lambda root, path, name, wow64_32=False:
                        values.get(path, {}).get(name) if root == "HKCU" else None)
    monkeypatch.setenv("APPDATA", str(tmp_path))          # no Startup folders
    monkeypatch.setenv("ProgramData", str(tmp_path))
    return ("HKCU", fixes._STORE_APPS + f"\\{pkg}\\{task}", "State")


def test_switching_steam_off_leaves_microsoft_teams_alone(monkeypatch, tmp_path):
    # "steam" is inside "msteams": the scan used to file the Teams Store task under Steam,
    # so ticking only Steam switched Teams off as well
    teams_task = _fake_startup_registry(monkeypatch, tmp_path)
    items, refs = startup.detect_startup(DB, with_refs=True)
    assert {i["name"] for i in items} == {"Steam", "Microsoft Teams", "Discord"}
    assert [r.get("value") for r in refs["Steam"]] == ["Steam"]
    assert [r.get("store") for r in refs["Microsoft Teams"]] == ["MSTeams_8wekyb3d8bbwe"]

    system = rig(**MID_RANGE)
    system["startup"] = items
    action = _by_id(_plan(system, refs)[1])["startup"]
    keys = {i["name"]: i["key"] for i in action["items"]}
    reg = FakeRegistry({teams_task: {"type": 4, "data": 2}})
    res = fixes.apply(action, [keys["Steam"]], reg=reg)
    assert res["ok"] and bytes.fromhex(reg.values[("HKCU", fixes._APPROVED + "\\Run", "Steam")]["hex"])[0] == 3
    assert reg.values[teams_task] == {"type": 4, "data": 2}, "Teams must still start with Windows"


# ---------------------------------------------------------------- fixes: applying and undoing

class FakeRegistry:
    def __init__(self, values=None, read_only=()):
        self.values, self.read_only, self.writes = dict(values or {}), set(read_only), 0

    def get(self, root, path, name):
        v = self.values.get((root, path, name))
        return dict(v) if v else None

    def set(self, root, path, name, value):
        if root in self.read_only:
            raise PermissionError
        self.values[(root, path, name)] = dict(value)
        self.writes += 1

    def delete(self, root, path, name):
        self.values.pop((root, path, name), None)
        self.writes += 1


def test_game_mode_apply_and_undo_restore_exactly():
    key = ("HKCU", fixes._GAMEBAR, "AutoGameModeEnabled")
    reg = FakeRegistry({key: {"type": 4, "data": 0}})
    before = dict(reg.values)
    res = fixes.apply({"id": "game_mode", "kind": "apply"}, reg=reg)
    assert res["ok"] and reg.values[key]["data"] == 1
    assert reg.values[("HKCU", fixes._GAMEBAR, "AllowAutoGameMode")]["data"] == 1
    assert fixes.undo(res["undo"], reg)["ok"] and reg.values == before       # the value that did not exist is gone again


def test_background_recording_apply_and_undo():
    key = ("HKCU", fixes._GAMEDVR, "HistoricalCaptureEnabled")
    reg = FakeRegistry({key: {"type": 4, "data": 1}})
    res = fixes.apply({"id": "bg_recording", "kind": "apply"}, reg=reg)
    assert res["ok"] and reg.values[key]["data"] == 0
    fixes.undo(res["undo"], reg)
    assert reg.values[key]["data"] == 1


def test_startup_apply_writes_what_task_manager_writes():
    system, refs = _startup_system()
    action = _by_id(_plan(system, refs)[1])["startup"]
    keys = {i["name"]: i["key"] for i in action["items"]}
    enabled = {"type": 3, "hex": "020000000000000000000000"}
    teams = ("HKCU", fixes._APPROVED + "\\Run", "com.teams")
    reg = FakeRegistry({teams: enabled}, read_only={"HKLM"})
    before = dict(reg.values)

    res = fixes.apply(action, [keys["Teams"], keys["Store App"], keys["Vendor Suite"], "nope"], reg=reg)
    assert res["ok"] and set(res["done"]) == {keys["Teams"], keys["Store App"]}
    blob = bytes.fromhex(reg.values[teams]["hex"])
    assert len(blob) == 12 and blob[0] == 3 and reg.values[teams]["type"] == 3
    store = ("HKCU", fixes._STORE_APPS + "\\Vendor.App_abc123\\StartupTask", "State")
    assert reg.values[store] == {"type": 4, "data": 1}
    assert not [k for k in reg.values if k[0] == "HKLM"], "an all-users entry must not be touched without admin rights"
    assert "next time Windows starts" in res["message"]

    assert fixes.undo(res["undo"], reg)["ok"] and reg.values == before
    assert fixes.apply(action, [], reg=reg)["ok"] is False


def test_demo_mode_and_bad_requests_change_nothing(monkeypatch):
    opened = []
    monkeypatch.setattr(fixes.os, "startfile", opened.append, raising=False)
    reg = FakeRegistry()
    assert fixes.apply({"id": "game_mode", "kind": "apply"}, dry_run=True, reg=reg)["ok"] and reg.writes == 0
    assert fixes.apply({"id": "format_c", "kind": "apply"}, reg=reg)["ok"] is False
    assert fixes.apply({"id": "open:x", "kind": "open", "page": "cmd.exe"}, reg=reg)["ok"] is False
    assert fixes.apply({"id": "open:storage", "kind": "open", "page": "storage"}, dry_run=True)["ok"] and not opened
    assert fixes.apply({"id": "open:storage", "kind": "open", "page": "storage"})["ok"]
    assert opened == ["ms-settings:storagesense"] and reg.writes == 0
    assert all(uri.startswith("ms-settings:") for uri, _ in fixes.SETTINGS_PAGES.values())


def test_power_plan_apply_and_undo(monkeypatch):
    state = {"active": BAL, "calls": []}

    def fake_run(args, timeout=8):
        state["calls"].append(args)
        if args[1] == "/setactive":
            state["active"] = args[2]
            return ""
        return "\n".join(["Existing Power Schemes (* Active)", "-----------------------------------"] + [
            f"Power Scheme GUID: {g}  ({n})" + (" *" if g == state["active"] else "") for g, n in PLANS.items()])

    monkeypatch.setattr(fixes, "run_cmd", fake_run)
    assert fixes.power_plans() == (BAL, PLANS)
    res = fixes.apply({"id": "power_plan", "kind": "apply", "data": {"guid": HIGH}})
    assert res["ok"] and state["active"] == HIGH and res["undo"] == [{"type": "power_plan", "guid": BAL}]
    assert fixes.undo(res["undo"])["ok"] and state["active"] == BAL
    assert all(c[0] == "powercfg" and c[1] in ("/list", "/setactive", "/getactivescheme") for c in state["calls"])


def test_refresh_apply_records_the_old_rate(monkeypatch):
    calls = []
    monkeypatch.setattr(fixes.native, "current_refresh_rate", lambda dev: 60)
    monkeypatch.setattr(fixes.native, "set_refresh_rate", lambda dev, hz: (calls.append((dev, hz)), (True, ""))[1])
    action = {"id": "refresh:0", "kind": "apply", "confirm": True, "data": {"device": "DISPLAY1", "hz": 144}}
    res = fixes.apply(action)
    assert res["ok"] and res["confirm_seconds"] == fixes.CONFIRM_SECONDS
    assert res["undo"] == [{"type": "refresh", "device": "DISPLAY1", "hz": 60}]
    assert fixes.undo(res["undo"])["ok"] and calls == [("DISPLAY1", 144), ("DISPLAY1", 60)]
    monkeypatch.setattr(fixes.native, "set_refresh_rate", lambda dev, hz: (False, "Windows rejected the mode"))
    assert fixes.apply(action)["ok"] is False and fixes.apply(action)["undo"] == []


def test_changes_are_remembered_until_undone(tmp_path):
    store = tmp_path / "PC-Spec-Analyzer" / "applied_fixes.json"
    reg = FakeRegistry()
    res = fixes.apply({"id": "game_mode", "kind": "apply"}, reg=reg)
    fixes.remember("Turn on Game Mode", res["undo"], store)
    fixes.remember("nothing", [], store)
    saved = fixes.load_applied(store)
    assert len(saved) == 1 and saved[0]["title"] == "Turn on Game Mode" and saved[0]["undo"] == res["undo"]
    assert fixes.undo_all(store, reg) == [("Turn on Game Mode", True)]
    assert reg.values == {} and fixes.load_applied(store) == [] and not store.exists()
    fixes.remember("again", res["undo"], store)
    fixes.forget(res["undo"], store)
    assert fixes.load_applied(store) == []
    store.parent.mkdir(exist_ok=True)
    store.write_text("not json", encoding="utf-8")
    assert fixes.load_applied(store) == []


def test_undo_flag_with_nothing_to_undo(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(fixes, "_store_path", lambda: tmp_path / "none.json")
    assert cli.main(["--undo"]) == 0
    assert "Nothing to undo" in capsys.readouterr().out


# ---------------------------------------------------------------- the local server behind the buttons

ACTIONS = [{"id": "game_mode", "fix_id": "game_mode", "kind": "apply", "button": "Turn on Game Mode"},
           {"id": "refresh:0", "fix_id": "refresh", "kind": "apply", "confirm": True, "button": "Set to 144 Hz"},
           {"id": "open:storage", "fix_id": "os_full", "kind": "open", "page": "storage", "button": "Open Storage settings"}]


@pytest.fixture
def served():
    calls = []

    def apply_fn(action, items, dry_run=False):
        calls.append(("apply", action["id"], list(items)))
        out = {"ok": True, "message": "done", "undo": [] if action["kind"] == "open" else [{"type": "reg", "id": action["id"]}]}
        if action.get("confirm"):
            out["confirm_seconds"] = 60
        return out

    def undo_fn(records):
        calls.append(("undo", [r["id"] for r in records]))
        return {"ok": True, "message": "back"}

    srv = FixServer("<html>report page</html>", ACTIONS, apply_fn=apply_fn, undo_fn=undo_fn, remember=False).start()
    yield srv, calls
    srv.stop()


def _call(srv, method, path, body=None, headers=None, host=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    conn.putrequest(method, path, skip_host=True)
    conn.putheader("Host", host or f"127.0.0.1:{srv.port}")
    data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    for k, v in (headers or {}).items():
        conn.putheader(k, v)
    if method == "POST":
        conn.putheader("Content-Length", str(len(data)))
    conn.endheaders()
    if data:
        conn.send(data)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, dict(resp.getheaders()), raw


def _post(srv, route, body, **override):
    headers = {"Origin": srv.origin, "X-PCSA": "1", "Content-Type": "application/json"}
    headers.update(override)
    headers = {k: v for k, v in headers.items() if v is not None}
    status, _, raw = _call(srv, "POST", f"/{srv.token}/api/{route}", body, headers)
    return status, (json.loads(raw) if raw[:1] == b"{" else raw)


def test_server_only_listens_on_this_pc_and_needs_the_token(served):
    srv, _ = served
    assert srv.httpd.server_address[0] == "127.0.0.1" and len(srv.token) >= 20
    status, headers, body = _call(srv, "GET", f"/{srv.token}/")
    assert status == 200 and body == b"<html>report page</html>"
    assert "default-src 'none'" in headers["Content-Security-Policy"] and headers["Cache-Control"] == "no-store"
    assert _call(srv, "GET", "/")[0] == 404
    assert _call(srv, "GET", "/wrong-token/")[0] == 404
    assert _call(srv, "GET", f"/{srv.token}/", host="evil.example")[0] == 404            # DNS rebinding
    assert _call(srv, "GET", f"/{srv.token}/", host=f"localhost:{srv.port}")[0] == 404
    assert _call(srv, "GET", f"/{srv.token}/../secret")[0] == 404
    assert json.loads(_call(srv, "GET", f"/{srv.token}/api/state")[2]) == {"applied": [], "waiting": [], "demo": False}


def test_other_websites_cannot_press_the_buttons(served):
    srv, calls = served
    good = {"id": "game_mode"}
    assert _post(srv, "apply", good, Origin=None)[0] == 403
    assert _post(srv, "apply", good, Origin="https://evil.example")[0] == 403
    assert _post(srv, "apply", good, **{"X-PCSA": None})[0] == 403
    assert _post(srv, "apply", good, **{"Content-Type": "text/plain"})[0] == 403        # what a plain web form can send
    assert _call(srv, "POST", "/wrong/api/apply", good, {"Origin": srv.origin, "X-PCSA": "1",
                                                         "Content-Type": "application/json"})[0] == 404
    assert _call(srv, "OPTIONS", f"/{srv.token}/api/apply")[0] >= 400                  # no CORS preflight is ever granted
    assert _post(srv, "apply", b"{not json")[0] == 400
    assert _post(srv, "apply", {"id": ["game_mode"]})[0] == 400
    assert _post(srv, "apply", b"{" + b" " * 40000 + b"}")[0] == 400
    assert calls == []


def test_server_runs_only_planned_fixes_and_undoes_them(served):
    srv, calls = served
    status, res = _post(srv, "apply", {"id": "powershell -c evil"})
    assert status == 200 and res["ok"] is False and calls == []
    status, res = _post(srv, "apply", {"id": "game_mode", "items": ["a", 5]})
    assert res["ok"] and res["undoable"] and calls == [("apply", "game_mode", [])]
    assert _post(srv, "apply", {"id": "game_mode"})[1]["message"] == "Already done." and len(calls) == 1
    assert srv.state()["applied"] == ["game_mode"]
    assert _post(srv, "undo", {"id": "game_mode"})[1]["ok"] and calls[-1] == ("undo", ["game_mode"])
    assert srv.state()["applied"] == [] and _post(srv, "undo", {"id": "game_mode"})[1]["message"] == "Nothing to undo."
    status, res = _post(srv, "apply", {"id": "open:storage"})
    assert res["ok"] and res["undoable"] is False and srv.state()["applied"] == []
    assert _post(srv, "nope", {"id": "game_mode"})[0] == 404
    assert any("Undone" in line for line in srv.changed)


def test_display_change_goes_back_unless_kept(served):
    srv, calls = served
    res = _post(srv, "apply", {"id": "refresh:0"})[1]
    assert res["confirm_seconds"] == 60 and srv.state()["waiting"] == ["refresh:0"]
    assert _post(srv, "keep", {"id": "refresh:0"})[1]["ok"] and srv.state()["waiting"] == []
    srv.stop()
    assert ("undo", ["refresh:0"]) not in calls, "a change the user kept must stay"

    srv2 = FixServer("x", ACTIONS, apply_fn=lambda a, i, dry_run=False: {"ok": True, "message": "m", "confirm_seconds": 60,
                                                                        "undo": [{"type": "reg", "id": a["id"]}]},
                     undo_fn=lambda recs: calls.append(("undo2", len(recs))) or {"ok": True, "message": "back"},
                     remember=False).start()
    _post(srv2, "apply", {"id": "refresh:0"})
    srv2.stop()                                                   # window closed before "Keep it"
    assert calls[-1] == ("undo2", 1) and srv2.state() == {"applied": [], "waiting": [], "demo": False}


def test_server_forgets_every_press_once_undone(tmp_path):
    """Startup programs can be switched off in two presses. Undo must clear both from the saved list."""
    store = tmp_path / "applied.json"
    n = iter(range(100))
    srv = FixServer("x", [{"id": "startup", "fix_id": "startup", "kind": "apply", "button": "Stop them", "items": [{"key": "s0"}]}],
                    apply_fn=lambda a, i, dry_run=False: {"ok": True, "message": "m", "undo": [{"type": "reg", "n": next(n)}]},
                    undo_fn=lambda recs: {"ok": True, "message": "back"}, store_path=store).start()
    try:
        _post(srv, "apply", {"id": "startup", "items": ["s0"]})
        _post(srv, "apply", {"id": "startup", "items": ["s0"]})
        assert len(fixes.load_applied(store)) == 2
        assert _post(srv, "undo", {"id": "startup"})[1]["ok"] and fixes.load_applied(store) == []
        assert _post(srv, "keep", {"id": "startup"})[1]["ok"] is False          # nothing left to keep
    finally:
        srv.stop()


def test_demo_server_never_calls_the_real_fixes(tmp_path):
    reg_calls = []
    srv = FixServer("x", ACTIONS, dry_run=True, undo_fn=lambda r: reg_calls.append(r), store_path=tmp_path / "s.json").start()
    try:
        assert _post(srv, "apply", {"id": "game_mode"})[1]["ok"]
        assert _post(srv, "undo", {"id": "game_mode"})[1]["ok"]
        assert reg_calls == [] and srv.changed == [] and not (tmp_path / "s.json").exists()
    finally:
        srv.stop()


# ---------------------------------------------------------------- launcher

def test_launcher_writes_a_static_report_and_changes_nothing(tmp_path, monkeypatch):
    touched = []
    monkeypatch.setattr(fixes, "apply", lambda *a, **k: touched.append(a))
    monkeypatch.setattr(fixes, "_store_path", lambda: tmp_path / "applied.json")
    code = cli.main(["--yes", "--no-open", "--skip-bench", "--out", str(tmp_path)])
    assert code == 0 and touched == [] and not (tmp_path / "applied.json").exists()
    html = next(tmp_path.glob("PC_Report_*.html")).read_text(encoding="utf-8")
    assert "data-act" not in html and "api/apply" not in html and "127.0.0.1" not in html
    assert next(tmp_path.glob("PC_Summary_*.txt")).stat().st_size > 200


def test_a_second_run_the_same_day_keeps_the_first_report(tmp_path):
    for _ in range(3):
        assert cli.main(["--yes", "--no-open", "--skip-bench", "--no-fix", "--json", "--out", str(tmp_path)]) == 0
    reports = {p.name.split("_")[-1] for p in tmp_path.glob("PC_Report_*.html")}
    day = min(reports, key=len)[:-len(".html")]
    assert reports == {f"{day}.html", f"{day} (2).html", f"{day} (3).html"}
    assert len(list(tmp_path.glob("PC_Summary_*.txt"))) == 3 and len(list(tmp_path.glob("PC_Data_*.json"))) == 3


def test_report_names_fill_the_first_free_number(tmp_path):
    (tmp_path / "PC_Report_2026-01-02.html").write_text("x")
    (tmp_path / "PC_Data_2026-01-02 (2).json").write_text("x")   # a leftover file of any of the three counts
    html, txt, data = cli.report_paths(tmp_path, "2026-01-02")
    assert (html.name, txt.name, data.name) == ("PC_Report_2026-01-02 (3).html", "PC_Summary_2026-01-02 (3).txt",
                                                "PC_Data_2026-01-02 (3).json")


@pytest.mark.parametrize("flag,game_question", [([], True), (["--no-game-check"], False)])
def test_in_game_check_can_be_skipped_on_its_own(monkeypatch, tmp_path, flag, game_question):
    asked = []
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(fixes, "_store_path", lambda: tmp_path / "applied.json")
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "")
    assert cli.main(flag + ["--no-open", "--skip-bench", "--no-fix", "--out", str(tmp_path)]) == 0
    assert any("Nickname" in q for q in asked)                       # the other prompts still show
    assert any("in-game check" in q for q in asked) is game_question
    with pytest.raises(SystemExit):
        cli._parse(["--game-check", "--no-game-check"])
