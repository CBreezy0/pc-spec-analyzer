"""One-click fixes.

Rules this module keeps:
  * Nothing changes unless the person at the PC clicks that fix.
  * Every fix is an ordinary Windows setting that Windows itself lets you change in Settings
    or Task Manager: power plan, power mode, Game Mode, background recording, monitor refresh
    rate, and which programs start with Windows.
  * Every fix records what was there before and can be undone.
  * No security feature is ever touched (antivirus, firewall, UAC, memory integrity, updates),
    no program is closed or uninstalled, and no file is deleted.

plan()  decides which fixes to offer for a scan.
apply() makes one change and returns undo records.
undo()  puts one change back.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import struct
import time
from pathlib import Path

from . import native
from .winquery import IS_WINDOWS, run_cmd

GUID_BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"
GUID_HIGH = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
GUID_SAVER = "a1841308-3541-4fab-bc81-f71556f20b4a"
GUID_ULTIMATE = "e9a42b02-d5df-448d-aa00-03f14749eb61"
OVERLAY_BEST = "ded574b5-45a0-4f42-8737-46345c09c238"
PLAN_NAMES = {GUID_BALANCED: "Balanced", GUID_HIGH: "High performance", GUID_SAVER: "Power saver",
              GUID_ULTIMATE: "Ultimate Performance"}

_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"
_STORE_APPS = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\SystemAppData"
_GAMEBAR = r"Software\Microsoft\GameBar"
_GAMEDVR = r"Software\Microsoft\Windows\CurrentVersion\GameDVR"

# Windows Settings pages a fix may open. Nothing else can be opened through the report.
SETTINGS_PAGES = {
    "startupapps": ("ms-settings:startupapps", "Open Startup apps in Windows"),
    "storage": ("ms-settings:storagesense", "Open Storage settings"),
    "display": ("ms-settings:display-advanced", "Open Advanced display settings"),
    "power": ("ms-settings:powersleep", "Open Power settings"),
    "gaming": ("ms-settings:gaming-gamemode", "Open Game Mode settings"),
    "captures": ("ms-settings:gaming-gamedvr", "Open Captures settings"),
    "windowsupdate": ("ms-settings:windowsupdate", "Open Windows Update"),
}
CONFIRM_SECONDS = 15          # a display change is put back unless the user confirms it in this time


def is_admin() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# Small registry layer (kept tiny so tests can swap it out)
# --------------------------------------------------------------------------- #

class Registry:
    """Read, write and delete single registry values. Values travel as {"type": int, "data": ...}."""

    def _root(self, name: str):
        import winreg
        return {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE}[name]

    def get(self, root: str, path: str, name: str) -> dict | None:
        import winreg
        try:
            with winreg.OpenKey(self._root(root), path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
                data, kind = winreg.QueryValueEx(k, name)
        except OSError:
            return None
        if isinstance(data, (bytes, bytearray)):
            return {"type": kind, "hex": bytes(data).hex()}
        return {"type": kind, "data": data}

    def set(self, root: str, path: str, name: str, value: dict) -> None:
        import winreg
        data = bytes.fromhex(value["hex"]) if "hex" in value else value["data"]
        with winreg.CreateKeyEx(self._root(root), path, 0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as k:
            winreg.SetValueEx(k, name, 0, value["type"], data)

    def delete(self, root: str, path: str, name: str) -> None:
        import winreg
        try:
            with winreg.OpenKey(self._root(root), path, 0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as k:
                winreg.DeleteValue(k, name)
        except FileNotFoundError:
            pass


REG_DWORD, REG_BINARY = 4, 3
_registry = Registry()


def _reg_change(root: str, path: str, name: str, new: dict | None, reg: Registry | None = None) -> dict:
    """Write (or delete, when new is None) one value and return the record that undoes it."""
    reg = reg or _registry
    before = reg.get(root, path, name)
    if new is None:
        reg.delete(root, path, name)
    else:
        reg.set(root, path, name, new)
    return {"type": "reg", "root": root, "path": path, "name": name, "before": before}


def _disabled_blob() -> dict:
    """The 12 bytes Task Manager writes when you disable a startup item: 03 00 00 00 + the time."""
    filetime = int((time.time() + 11644473600) * 10_000_000)
    return {"type": REG_BINARY, "hex": (b"\x03\x00\x00\x00" + struct.pack("<Q", filetime)).hex()}


# --------------------------------------------------------------------------- #
# Power
# --------------------------------------------------------------------------- #

_GUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


def power_plans() -> tuple[str | None, dict[str, str]]:
    """(active plan GUID, {guid: name}) from powercfg."""
    plans, active = {}, None
    for line in run_cmd(["powercfg", "/list"], timeout=8).splitlines():
        m = re.search(rf"({_GUID_RE})\s*(?:\((.*)\))?", line)
        if m:
            guid = m.group(1).lower()
            plans[guid] = PLAN_NAMES.get(guid) or (m.group(2) or "Custom").strip()
            if line.rstrip().endswith("*"):
                active = guid
    if active is None:
        m = re.search(_GUID_RE, run_cmd(["powercfg", "/getactivescheme"], timeout=8))
        active = m.group(0).lower() if m else None
    return active, plans


def _set_power_plan(guid: str) -> bool:
    run_cmd(["powercfg", "/setactive", guid], timeout=8)
    return power_plans()[0] == guid.lower()


# --------------------------------------------------------------------------- #
# Planning: which fixes to offer
# --------------------------------------------------------------------------- #

def _open_action(page: str, fix_id: str) -> dict:
    return {"id": f"open:{page}", "fix_id": fix_id, "kind": "open", "button": SETTINGS_PAGES[page][1], "page": page}


def plan(system: dict, analysis: dict, startup_refs: dict | None = None, admin: bool | None = None,
         power: tuple | None = None) -> list[dict]:
    """One-click actions for this scan, each tied to the id of a quick fix in the report."""
    admin = is_admin() if admin is None else admin
    fix_ids = {f["id"] for f in analysis.get("quick_fixes") or []}
    os_info = system.get("os") or {}
    sysinfo = system.get("system") or {}
    laptop = sysinfo.get("form_factor") == "laptop"
    actions: list[dict] = []

    # Power plan / power mode ------------------------------------------------
    if "power_plan" in fix_ids or "power_mode" in fix_ids:
        active, plans = power if power is not None else power_plans()
        fix_id = "power_plan" if "power_plan" in fix_ids else "power_mode"
        target = None
        if not laptop:
            target = next((g for g in (GUID_ULTIMATE, GUID_HIGH) if g in plans and g != active), None)
        elif active == GUID_SAVER and GUID_BALANCED in plans:
            target = GUID_BALANCED
        # The power mode slider only works on the Balanced plan, so it is never offered on another plan.
        slider = active == GUID_BALANCED if active else os_info.get("power_mode") is not None
        if target:
            actions.append({"id": "power_plan", "fix_id": fix_id, "kind": "apply",
                            "button": f"Switch to {PLAN_NAMES[target]}",
                            "changes": f"Changes the Windows power plan from {plans.get(active, 'the current plan')} to "
                                       f"{PLAN_NAMES[target]}. Uses a little more power when the PC is idle.",
                            "data": {"guid": target}})
        elif not sysinfo.get("on_battery") and slider and os_info.get("power_mode") != "Best performance":
            actions.append({"id": "power_mode", "fix_id": fix_id, "kind": "apply", "button": "Set power mode to Best performance",
                            "changes": "Sets the Windows power mode (Settings > System > Power) to Best performance.",
                            "data": {}})
        else:
            actions.append(_open_action("power", fix_id))

    # Game Mode and background recording ---------------------------------------
    if "game_mode" in fix_ids:
        actions.append({"id": "game_mode", "fix_id": "game_mode", "kind": "apply", "button": "Turn on Game Mode",
                        "changes": "Turns on Windows Game Mode (Settings > Gaming > Game Mode).", "data": {}})
    if "bg_recording" in fix_ids:
        actions.append({"id": "bg_recording", "fix_id": "bg_recording", "kind": "apply", "button": "Turn off background recording",
                        "changes": "Turns off 'Record what happened' in Settings > Gaming > Captures. "
                                   "Manual recording with Win+Alt+R still works.", "data": {}})

    # Monitor refresh rate ---------------------------------------------------------
    if "refresh" in fix_ids:
        offered = False
        for i, d in enumerate(system.get("displays") or []):
            hz, mx, dev = int(d.get("hz") or 0), int(d.get("max_hz") or 0), d.get("device")
            if dev and hz and mx >= hz * 1.2 and mx >= hz + 15:
                offered = True
                actions.append({"id": f"refresh:{i}", "fix_id": "refresh", "kind": "apply", "confirm": True,
                                "button": f"Set {d.get('name') or 'this monitor'} to {mx} Hz",
                                "changes": f"Changes {d.get('name') or 'the monitor'} from {hz} Hz to {mx} Hz at "
                                           f"{d.get('width')}x{d.get('height')}. The screen may blink. If you do not "
                                           f"confirm within {CONFIRM_SECONDS} seconds it goes back by itself.",
                                "data": {"device": dev, "hz": mx, "width": d.get("width"), "height": d.get("height")}})
        if not offered:
            actions.append(_open_action("display", "refresh"))

    # Startup programs ---------------------------------------------------------------
    if "startup" in fix_ids and startup_refs:
        items = []
        for s in system.get("startup") or []:
            if s.get("enabled") is False or s.get("keep") or s.get("impact") not in ("High", "Medium"):
                continue
            refs = [r for r in startup_refs.get(s["name"]) or [] if r.get("enabled") is not False]
            if not refs:
                continue
            locked = any(r.get("root") == "HKLM" for r in refs) and not admin
            items.append({"key": f"s{len(items)}", "name": s["name"], "impact": s["impact"], "note": s.get("note") or "",
                          "checked": s["impact"] == "High" and not locked, "locked": locked, "refs": refs})
        if items:
            actions.append({"id": "startup", "fix_id": "startup", "kind": "apply", "items": items,
                            "button": "Stop the ticked programs starting with Windows",
                            "changes": "Switches the ticked programs off in the Windows startup list, the same as "
                                       "Task Manager > Startup apps > Disable. Nothing is uninstalled and each "
                                       "program still opens normally when you start it yourself.", "data": {}})
        if not items or any(i["locked"] for i in items):
            actions.append(_open_action("startupapps", "startup"))

    if "os_full" in fix_ids:
        actions.append(_open_action("storage", "os_full"))
    return actions


def public(actions: list[dict], applied: dict | None = None) -> list[dict]:
    """What the report page is allowed to know about the actions (no registry locations)."""
    applied = applied or {}
    out = []
    for a in actions:
        row = {k: a[k] for k in ("id", "fix_id", "kind", "button") if k in a}
        row["changes"] = a.get("changes", "")
        row["confirm"] = bool(a.get("confirm"))
        row["applied"] = a["id"] in applied
        if a.get("items"):
            row["items"] = [{k: i[k] for k in ("key", "name", "impact", "note", "checked", "locked")} for i in a["items"]]
        out.append(row)
    return out


# --------------------------------------------------------------------------- #
# Applying and undoing
# --------------------------------------------------------------------------- #

def apply(action: dict, items: list[str] | None = None, dry_run: bool = False, reg: Registry | None = None) -> dict:
    """Make one change. Returns {"ok", "message", "undo": [records]}. Never raises."""
    try:
        if action.get("kind") == "open":
            return _open(action["page"], dry_run)
        if dry_run:
            picked = [i["key"] for i in action.get("items") or [] if i["key"] in set(items or []) and not i.get("locked")]
            if action.get("items") and not picked:
                return {"ok": False, "message": "Tick at least one program first.", "undo": []}
            return {"ok": True, "message": "Demo mode: nothing was changed.", "undo": [], "demo": True, "done": picked}
        return _APPLY[action["id"].split(":")[0]](action, items or [], reg or _registry)
    except PermissionError:
        return {"ok": False, "message": "Windows refused: this one needs administrator rights.", "undo": []}
    except Exception as exc:
        return {"ok": False, "message": f"Could not apply it ({type(exc).__name__}). Nothing was changed.", "undo": []}


def _open(page: str, dry_run: bool) -> dict:
    uri = SETTINGS_PAGES[page][0]             # KeyError for anything not on the list
    if not dry_run:
        os.startfile(uri)                     # noqa: S606  (fixed ms-settings: address from the table above)
    return {"ok": True, "message": "Opened in Windows Settings.", "undo": []}


def _apply_power_plan(action, _items, _reg) -> dict:
    before, plans = power_plans()
    target = action["data"]["guid"]
    if not _set_power_plan(target):
        return {"ok": False, "message": "Windows did not switch the power plan. Nothing was changed.", "undo": []}
    return {"ok": True, "message": f"Power plan is now {PLAN_NAMES.get(target, 'updated')}.",
            "undo": [{"type": "power_plan", "guid": before}] if before else []}


def _apply_power_mode(_action, _items, _reg) -> dict:
    before = native.power_overlay_guid()
    if not native.set_power_overlay(OVERLAY_BEST):
        return {"ok": False, "message": "Windows did not accept the power mode. Set it in Settings > System > Power.", "undo": []}
    return {"ok": True, "message": "Power mode is now Best performance.",
            "undo": [{"type": "power_mode", "guid": before}] if before else []}


def _apply_game_mode(_action, _items, reg) -> dict:
    undo = [_reg_change("HKCU", _GAMEBAR, "AutoGameModeEnabled", {"type": REG_DWORD, "data": 1}, reg),
            _reg_change("HKCU", _GAMEBAR, "AllowAutoGameMode", {"type": REG_DWORD, "data": 1}, reg)]
    return {"ok": True, "message": "Game Mode is on. It takes effect the next time a game starts.", "undo": undo}


def _apply_bg_recording(_action, _items, reg) -> dict:
    undo = [_reg_change("HKCU", _GAMEDVR, "HistoricalCaptureEnabled", {"type": REG_DWORD, "data": 0}, reg)]
    return {"ok": True, "message": "Background recording is off.", "undo": undo}


def _apply_refresh(action, _items, _reg) -> dict:
    d = action["data"]
    before = native.current_refresh_rate(d["device"])
    ok, why = native.set_refresh_rate(d["device"], int(d["hz"]))
    if not ok:
        return {"ok": False, "message": f"Windows would not switch to {d['hz']} Hz ({why}). Nothing was changed.", "undo": []}
    return {"ok": True, "message": f"Now running at {d['hz']} Hz.", "confirm_seconds": CONFIRM_SECONDS,
            "undo": [{"type": "refresh", "device": d["device"], "hz": before}] if before else []}


def _apply_startup(action, items, reg) -> dict:
    chosen = [i for i in action.get("items") or [] if i["key"] in set(items) and not i.get("locked")]
    if not chosen:
        return {"ok": False, "message": "Tick at least one program first.", "undo": []}
    undo, done, failed = [], [], []
    for item in chosen:
        try:
            for ref in item["refs"]:
                if ref.get("store"):
                    undo.append(_reg_change("HKCU", f"{_STORE_APPS}\\{ref['store']}\\{ref['task']}", "State",
                                            {"type": REG_DWORD, "data": 1}, reg))
                else:
                    undo.append(_reg_change(ref["root"], f"{_APPROVED}\\{ref['kind']}", ref["value"], _disabled_blob(), reg))
            done.append(item["name"])
        except Exception:
            failed.append(item["name"])
    message = (f"Switched off at startup: {', '.join(done)}." if done else "Nothing was switched off.")
    if failed:
        message += f" Could not change: {', '.join(failed)} (needs administrator rights)."
    if done:
        message += " This takes effect the next time Windows starts."
    return {"ok": bool(done), "message": message, "undo": undo, "done": [i["key"] for i in chosen if i["name"] in done]}


_APPLY = {"power_plan": _apply_power_plan, "power_mode": _apply_power_mode, "game_mode": _apply_game_mode,
          "bg_recording": _apply_bg_recording, "refresh": _apply_refresh, "startup": _apply_startup}


def undo(records: list[dict], reg: Registry | None = None) -> dict:
    """Put back everything in ``records`` (newest first). Returns {"ok", "message"}."""
    reg = reg or _registry
    problems = 0
    for r in reversed(records or []):
        try:
            if r["type"] == "reg":
                if r.get("before") is None:
                    reg.delete(r["root"], r["path"], r["name"])
                else:
                    reg.set(r["root"], r["path"], r["name"], r["before"])
            elif r["type"] == "power_plan":
                problems += 0 if _set_power_plan(r["guid"]) else 1
            elif r["type"] == "power_mode":
                problems += 0 if native.set_power_overlay(r["guid"]) else 1
            elif r["type"] == "refresh":
                problems += 0 if native.set_refresh_rate(r["device"], int(r["hz"]))[0] else 1
        except Exception:
            problems += 1
    if problems:
        return {"ok": False, "message": f"{problems} setting(s) could not be put back. Check them in Windows Settings."}
    return {"ok": True, "message": "Put back the way it was."}


# --------------------------------------------------------------------------- #
# Remembering what was changed, so it can be undone on a later run
# --------------------------------------------------------------------------- #

def _store_path() -> Path | None:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    return Path(base) / "PC-Spec-Analyzer" / "applied_fixes.json" if base else None


def load_applied(path: Path | None = None) -> list[dict]:
    path = path or _store_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_applied(entries: list[dict], path: Path | None = None) -> None:
    path = path or _store_path()
    if not path:
        return
    try:
        if entries:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(entries, indent=1), encoding="utf-8")
        elif path.exists():
            path.unlink()
    except Exception:
        pass


def remember(title: str, records: list[dict], path: Path | None = None) -> None:
    if records:
        entries = load_applied(path)
        entries.append({"title": title, "when": time.strftime("%Y-%m-%d %H:%M"), "undo": records})
        save_applied(entries, path)


def forget(records: list[dict], path: Path | None = None) -> None:
    save_applied([e for e in load_applied(path) if e.get("undo") != records], path)


def undo_all(path: Path | None = None, reg: Registry | None = None) -> list[tuple[str, bool]]:
    """Undo every remembered change, newest first. Returns [(title, worked)]."""
    results, left = [], []
    for entry in reversed(load_applied(path)):
        ok = undo(entry.get("undo") or [], reg)["ok"]
        results.append((entry.get("title") or "change", ok))
        if not ok:
            left.insert(0, entry)
    save_applied(left, path)
    return results

