"""Low-level Windows query helpers.

* ``cim()``      WMI/CIM query through the ``wmi`` module, with a PowerShell
                 ``Get-CimInstance`` fallback when the module is unavailable.
* ``run_cmd()``  hidden-window subprocess with safe decoding.
* registry and value-conversion helpers.

Every helper swallows errors and returns an empty result: missing WMI classes or
fields must never crash a scan. Callers always pass an explicit property list, so
nothing personal (computer name, user name, serial numbers) is ever selected.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

IS_WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000
FORCE_POWERSHELL = os.environ.get("PCSA_FORCE_POWERSHELL") == "1"

_SYSTEM_ROOT = os.environ.get("SystemRoot", r"C:\Windows")
POWERSHELL = os.path.join(_SYSTEM_ROOT, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")

_wmi_state: dict = {"ok": None, "conns": {}}


# --------------------------------------------------------------------------- #
# Subprocess
# --------------------------------------------------------------------------- #

def run_cmd(args: list[str], timeout: float = 15.0) -> str:
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0)
    except Exception:
        return ""
    raw = p.stdout or b""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("oem", errors="replace")
        except Exception:
            return raw.decode("latin-1", errors="replace")


def ps_json(script: str, timeout: float = 30.0):
    """Run a PowerShell snippet that prints JSON and return the parsed value (or None)."""
    if not IS_WINDOWS or not os.path.exists(POWERSHELL):
        return None
    full = ("[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; " + script)
    out = run_cmd([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", full], timeout).strip()
    if not out:
        return None
    out = out.lstrip("\ufeff")
    try:
        return json.loads(out)
    except ValueError:
        starts = [i for i in (out.find("["), out.find("{")) if i >= 0]
        if not starts:
            return None
        try:
            return json.loads(out[min(starts):])
        except ValueError:
            return None


# --------------------------------------------------------------------------- #
# WMI / CIM
# --------------------------------------------------------------------------- #

def _wmi_conn(namespace: str):
    import wmi  # noqa: WPS433 (lazy: importing wmi initialises COM)
    conns = _wmi_state["conns"]
    if namespace not in conns:
        conns[namespace] = wmi.WMI(namespace=namespace, find_classes=False)
    return conns[namespace]


def _wmi_available() -> bool:
    if FORCE_POWERSHELL or not IS_WINDOWS:
        return False
    if _wmi_state["ok"] is None:
        try:
            _wmi_conn("root\\cimv2")
            _wmi_state["ok"] = True
        except Exception:
            _wmi_state["ok"] = False
    return bool(_wmi_state["ok"])


def _wmi_query(cls: str, props: list[str], namespace: str, where: str | None) -> list[dict]:
    conn = _wmi_conn(namespace)
    wql = f"SELECT {', '.join(props)} FROM {cls}" + (f" WHERE {where}" if where else "")
    rows = []
    for obj in conn.query(wql):
        row = {}
        for p in props:
            try:
                v = getattr(obj, p)
            except Exception:
                v = None
            row[p] = list(v) if isinstance(v, tuple) else v
        rows.append(row)
    return rows


def _ps_query(cls: str, props: list[str], namespace: str, where: str | None) -> list[dict]:
    flt = f" -Filter \"{where}\"" if where else ""
    script = (f"Get-CimInstance -Namespace '{namespace}' -ClassName {cls}{flt} | "
              f"Select-Object {','.join(props)} | ConvertTo-Json -Compress -Depth 3")
    data = ps_json(script)
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    return []


def cim(cls: str, props: list[str], namespace: str = "root\\cimv2", where: str | None = None) -> list[dict]:
    """Query a WMI/CIM class. Returns a list of {property: value} dicts, [] on any failure."""
    if not IS_WINDOWS:
        return []
    if _wmi_available():
        try:
            return _wmi_query(cls, props, namespace, where)
        except Exception:
            return []
    try:
        return _ps_query(cls, props, namespace, where)
    except Exception:
        return []


def cim_backend() -> str:
    return "wmi module" if _wmi_available() else "PowerShell CIM"


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #

def reg_values(root_name: str, path: str, wow64_32: bool = False) -> dict:
    """All values under a registry key as {name: data}. {} if the key is missing."""
    if not IS_WINDOWS:
        return {}
    import winreg
    root = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKCU": winreg.HKEY_CURRENT_USER}[root_name]
    access = winreg.KEY_READ | (winreg.KEY_WOW64_32KEY if wow64_32 else winreg.KEY_WOW64_64KEY)
    out = {}
    try:
        with winreg.OpenKey(root, path, 0, access) as key:
            i = 0
            while True:
                try:
                    name, data, _type = winreg.EnumValue(key, i)
                except OSError:
                    break
                out[name] = data
                i += 1
    except OSError:
        return {}
    return out


def reg_value(root_name: str, path: str, name: str, wow64_32: bool = False):
    """Read one named registry value (nothing else under the key is touched). None if missing."""
    if not IS_WINDOWS:
        return None
    import winreg
    root = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKCU": winreg.HKEY_CURRENT_USER}[root_name]
    access = winreg.KEY_READ | (winreg.KEY_WOW64_32KEY if wow64_32 else winreg.KEY_WOW64_64KEY)
    try:
        with winreg.OpenKey(root, path, 0, access) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def nvidia_smi(fields: list[str]) -> list[dict]:
    """Query nvidia-smi for the given --query-gpu fields. [] when there is no NVIDIA driver."""
    if not IS_WINDOWS:
        return []
    import shutil
    exe = shutil.which("nvidia-smi") or os.path.join(_SYSTEM_ROOT, "System32", "nvidia-smi.exe")
    if not exe or not os.path.exists(exe):
        return []
    out = run_cmd([exe, f"--query-gpu={','.join(fields)}", "--format=csv,noheader,nounits"], timeout=8)
    rows = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == len(fields):
            rows.append(dict(zip(fields, parts)))
    return rows


def reg_subkeys(root_name: str, path: str) -> list[str]:
    if not IS_WINDOWS:
        return []
    import winreg
    root = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKCU": winreg.HKEY_CURRENT_USER}[root_name]
    out = []
    try:
        with winreg.OpenKey(root, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            i = 0
            while True:
                try:
                    out.append(winreg.EnumKey(key, i))
                except OSError:
                    break
                i += 1
    except OSError:
        return []
    return out


# --------------------------------------------------------------------------- #
# Value conversion
# --------------------------------------------------------------------------- #

def to_int(v, default=None):
    if v is None or isinstance(v, bool):
        return default if v is None else int(v)
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return int(float(str(v).strip()))
        except (TypeError, ValueError):
            return default


def to_float(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def clean_str(v) -> str:
    if v is None:
        return ""
    return re.sub(r"\s+", " ", str(v)).strip()


_JUNK = {"", "to be filled by o.e.m.", "to be filled by oem", "default string", "system product name",
         "system manufacturer", "not applicable", "none", "unknown", "n/a", "not specified", "o.e.m.",
         "system version", "type1productconfigid", "all series", "base board product name"}


def meaningful(v) -> str:
    """Return a cleaned string, or '' when it is an OEM placeholder."""
    s = clean_str(v)
    return "" if s.lower() in _JUNK else s


def parse_cim_date(v) -> datetime | None:
    """Parse WMI ('20240812000000.000000-000'), PowerShell JSON ('/Date(ms)/') or ISO dates."""
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    s = str(v)
    m = re.match(r"^(\d{4})(\d{2})(\d{2})", s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.search(r"Date\((-?\d+)", s)
    if m:
        try:
            return (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=int(m.group(1)))).replace(tzinfo=None)
        except (OverflowError, ValueError):
            return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    return None
