"""What launches when Windows starts.

Reads the same places Task Manager's "Startup apps" tab shows:
  * the Run registry keys (current user and all users, 64 and 32 bit)
  * the two Startup folders
  * Microsoft Store apps registered as startup tasks
and whether each one is switched on.

Privacy: only the entry NAME is kept. Command lines and file paths (which contain the
Windows user name) are used in memory to find the program's file name and then dropped.
"""

from __future__ import annotations

import os
import re

from .hwdb import load_db
from .winquery import IS_WINDOWS, reg_subkeys, reg_value, reg_values

_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"
_STORE_APPS = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\SystemAppData"

_STORE_NAMES = {"spotifymusic": "Spotify", "msteams": "Microsoft Teams", "yourphone": "Phone Link",
                "gamingapp": "Xbox app", "windowsterminal": "Windows Terminal", "skypeapp": "Skype",
                "549981c3f5f10": "Cortana", "whatsappdesktop": "WhatsApp", "todos": "Microsoft To Do",
                "copilot": "Copilot", "outlookforwindows": "Outlook", "powerautomatedesktop": "Power Automate",
                "windowscommunicationsapps": "Mail and Calendar", "xboxgamingoverlay": "Xbox Game Bar"}


def _exe_stem(command: str) -> str:
    """Program file name (no folder, no extension) from a Run-key command line."""
    if not isinstance(command, str):
        return ""
    m = re.match(r'\s*"([^"]+)"', command) or re.match(r"\s*(\S+\.(?:exe|bat|cmd|lnk|vbs))", command, re.I) \
        or re.match(r"\s*(\S+)", command)
    if not m:
        return ""
    stem = os.path.splitext(os.path.basename(m.group(1).replace("/", "\\").rstrip("\\")))[0]
    m2 = re.search(r"--processStart\s+\"?([\w .\-]+?)\.exe", command, re.I)  # Squirrel launchers (Update.exe)
    if m2:
        stem = m2.group(1)
    return stem


def _tidy(name: str) -> str:
    name = re.sub(r"_[0-9A-Fa-f]{16,}$", "", name or "")          # MicrosoftEdgeAutoLaunch_<hash>
    name = re.sub(r"\{[0-9A-Fa-f\-]{20,}\}", "", name)
    name = re.sub(r"\s+", " ", name).strip(" -_")
    return name[:60]


def _approved_state(root: str, kind: str, name: str) -> bool | None:
    data = reg_value(root, f"{_APPROVED}\\{kind}", name)
    if isinstance(data, (bytes, bytearray)) and data:
        return data[0] % 2 == 0   # 02/06 = enabled, 03/07 = disabled
    return None


def _store_name(package_family: str) -> str:
    base = package_family.split("_")[0]
    short = base.split(".")[-1]
    if short.lower() in _STORE_NAMES:
        return _STORE_NAMES[short.lower()]
    if re.fullmatch(r"[0-9A-Fa-f]{8,}", short):
        return "Store app (no readable name)"
    return re.sub(r"(?<=[a-z]{2})(?=[A-Z])", " ", short).strip() or base


def _starts_word(token: str, text: str) -> bool:
    """``token`` appears at the start of a word in ``text``: "steam" finds "steamwebhelper" but not "msteams"."""
    return re.search(r"(?<![a-z0-9])" + re.escape(token), text) is not None


def classify(name: str, hint: str, known: list[dict]) -> dict:
    # Match words only where a word starts. A plain substring test filed Microsoft Teams ("msteams") under
    # Steam, and entries with the same label are merged, so switching Steam off switched Teams off too.
    text = f"{name} {hint}".lower()
    for app in known:
        if any(_starts_word(tok, text) for tok in app.get("match", [])):
            return {"label": app["name"], "impact": app.get("impact", "Low"), "note": app.get("note", ""),
                    "keep": bool(app.get("keep")), "known": True}
    return {"label": None, "impact": "Unknown", "note": "", "keep": False, "known": False}


def detect_startup(db: dict | None = None, with_refs: bool = False):
    """Startup programs, names only. With ``with_refs`` it returns (list, {name: [where each entry lives]}).

    The locations are only used in memory by the one-click fix that switches an entry off.
    They never go into a report.
    """
    if not IS_WINDOWS:
        return ([], {}) if with_refs else []
    known = ((db or load_db()).get("startup_known") or {}).get("apps") or []
    found: list[dict] = []

    def add(name: str, hint: str, enabled: bool | None, source: str, ref: dict | None = None) -> None:
        name = _tidy(name)
        if not name:
            return
        info = classify(name, hint, known)
        on = True if enabled is None else enabled
        found.append({"name": info["label"] or name, "entry": name, "enabled": on,
                      "impact": info["impact"], "note": info["note"], "keep": info["keep"],
                      "known": info["known"], "source": source, "refs": [dict(ref, enabled=on)] if ref else []})

    # Registry Run keys --------------------------------------------------------
    for root, wow32, kind in (("HKCU", False, "Run"), ("HKLM", False, "Run"), ("HKLM", True, "Run32")):
        for value_name, command in reg_values(root, _RUN, wow64_32=wow32).items():
            if not value_name:
                continue
            state, where = _approved_state(root, kind, value_name), kind
            if state is None and kind == "Run32":
                state = _approved_state(root, "Run", value_name)
                where = "Run" if state is not None else kind
            add(value_name, _exe_stem(command), state, "registry", {"root": root, "kind": where, "value": value_name})

    # Startup folders ----------------------------------------------------------
    folders = []
    if os.environ.get("APPDATA"):
        folders.append(("HKCU", os.path.join(os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs\Startup")))
    if os.environ.get("ProgramData"):
        folders.append(("HKLM", os.path.join(os.environ["ProgramData"], r"Microsoft\Windows\Start Menu\Programs\StartUp")))
    for root, folder in folders:
        try:
            entries = os.listdir(folder)
        except OSError:
            continue
        for fname in entries:
            if fname.lower() == "desktop.ini":
                continue
            stem = os.path.splitext(fname)[0]
            add(stem, stem, _approved_state(root, "StartupFolder", fname), "startup folder",
                {"root": root, "kind": "StartupFolder", "value": fname})

    # Microsoft Store apps -----------------------------------------------------
    for package in reg_subkeys("HKCU", _STORE_APPS):
        for task in reg_subkeys("HKCU", f"{_STORE_APPS}\\{package}"):
            state = reg_value("HKCU", f"{_STORE_APPS}\\{package}\\{task}", "State")
            if not isinstance(state, int):
                continue
            add(_store_name(package), package.split("_")[0], state in (2, 4), "store app",
                {"root": "HKCU", "store": package, "task": task} if state == 2 else None)   # 4 = forced on by policy

    # De-duplicate by display name (an app often registers in two places) ------
    merged: dict[str, dict] = {}
    for item in found:
        key = item["name"].lower()
        if key in merged:
            merged[key]["enabled"] = merged[key]["enabled"] or item["enabled"]
            merged[key]["refs"] += item["refs"]
        else:
            merged[key] = item
    order = {"High": 0, "Medium": 1, "Unknown": 2, "Low": 3}
    out = sorted(merged.values(), key=lambda s: (not s["enabled"], order.get(s["impact"], 2), s["name"].lower()))
    refs = {}
    for item in out:
        item.pop("entry", None)
        refs[item["name"]] = item.pop("refs", [])
    return (out, refs) if with_refs else out
