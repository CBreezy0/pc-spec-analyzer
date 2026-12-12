"""Hardware detection: CPU, GPU, RAM, motherboard, storage, displays, OS.

Privacy rule for this module: only explicit hardware properties are queried. No computer
name, user name, serial number, MAC or IP address, volume label or file path is ever
read into the result.
"""

from __future__ import annotations

import os
import platform
import re
from datetime import datetime

from . import native
from .hwdb import classify_gpu, clean_cpu_name, clean_gpu_name
from .winquery import (cim, cim_backend, clean_str, meaningful, nvidia_smi, parse_cim_date,
                       reg_subkeys, reg_value, reg_values, run_cmd, to_int)

GB = 1024 ** 3

_VENDOR_NAMES = {0x10DE: "NVIDIA", 0x1002: "AMD", 0x1022: "AMD", 0x8086: "Intel",
                 0x1414: "Microsoft", 0x5143: "Qualcomm"}

_MAKER_NAMES = [
    (r"asus", "ASUS"), (r"micro-star|msi", "MSI"), (r"gigabyte", "Gigabyte"), (r"asrock", "ASRock"),
    (r"dell|alienware", "Dell"), (r"hewlett|^hp\b", "HP"), (r"lenovo", "Lenovo"), (r"acer", "Acer"),
    (r"biostar", "Biostar"), (r"razer", "Razer"), (r"samsung", "Samsung"), (r"microsoft", "Microsoft"),
    (r"nzxt", "NZXT"), (r"evga", "EVGA"), (r"intel", "Intel"), (r"framework", "Framework"),
]


def _maker(v) -> str:
    s = meaningful(v)
    low = s.lower()
    for pat, nice in _MAKER_NAMES:
        if re.search(pat, low):
            return nice
    return s


# --------------------------------------------------------------------------- #
# CPU
# --------------------------------------------------------------------------- #

def detect_cpu() -> dict:
    rows = cim("Win32_Processor", ["Name", "Manufacturer", "NumberOfCores", "NumberOfLogicalProcessors",
                                   "MaxClockSpeed", "SocketDesignation", "Architecture"])
    first = rows[0] if rows else {}
    name = clean_str(first.get("Name"))
    cores = sum(to_int(r.get("NumberOfCores"), 0) or 0 for r in rows)
    threads = sum(to_int(r.get("NumberOfLogicalProcessors"), 0) or 0 for r in rows)
    mhz = to_int(first.get("MaxClockSpeed"))
    maker = clean_str(first.get("Manufacturer"))
    arch_code = to_int(first.get("Architecture"))

    if not name or not mhz:
        key = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        name = name or clean_str(reg_value("HKLM", key, "ProcessorNameString"))
        mhz = mhz or to_int(reg_value("HKLM", key, "~MHz"))
        maker = maker or clean_str(reg_value("HKLM", key, "VendorIdentifier"))
    if not name:
        try:
            import cpuinfo  # py-cpuinfo: last resort when WMI and the registry both fail
            info = cpuinfo.get_cpu_info()
            name = clean_str(info.get("brand_raw"))
            hz = (info.get("hz_advertised") or [0])[0]
            mhz = mhz or (int(hz / 1e6) if hz else None)
        except Exception:
            pass
    if not name:
        name = clean_str(platform.processor()) or "Unknown CPU"
    try:
        import psutil
        cores = cores or (psutil.cpu_count(logical=False) or 0)
        threads = threads or (psutil.cpu_count(logical=True) or 0)
    except Exception:
        pass
    threads = threads or (os.cpu_count() or 0)
    cores = cores or threads

    low = (name + " " + maker).lower()
    vendor = ("Intel" if "intel" in low else "AMD" if ("amd" in low or "ryzen" in low)
              else "Qualcomm" if ("qualcomm" in low or "snapdragon" in low) else "")
    arch = {0: "x86", 5: "ARM", 9: "x64", 12: "ARM64"}.get(arch_code) or platform.machine() or ""
    if arch.upper() == "AMD64":
        arch = "x64"
    return {
        "name": name,
        "display": clean_cpu_name(name) or name,
        "vendor": vendor,
        "cores": int(cores) or None,
        "threads": int(threads) or None,
        "base_ghz": round(mhz / 1000.0, 2) if mhz else None,
        "socket": meaningful(first.get("SocketDesignation")) or None,
        "arch": arch,
        "packages": max(1, len(rows)),
    }


# --------------------------------------------------------------------------- #
# Displays
# --------------------------------------------------------------------------- #

def _monitor_names() -> dict:
    """{normalised instance path: friendly name} from WmiMonitorID (names only, no serials)."""
    out = {}
    for r in cim("WmiMonitorID", ["InstanceName", "UserFriendlyName", "ManufacturerName"], namespace="root\\wmi"):
        raw = r.get("UserFriendlyName")
        name = ""
        if isinstance(raw, (list, tuple)):
            name = "".join(chr(c) for c in raw if isinstance(c, int) and 31 < c < 0x2FFF).strip()
        elif isinstance(raw, str):
            name = raw.strip()
        inst = str(r.get("InstanceName") or "").upper()
        inst = re.sub(r"_\d+$", "", inst)
        if inst.startswith("DISPLAY\\"):
            inst = inst[len("DISPLAY\\"):]
        out[inst] = name
    return out


_NTSC_HZ = {59: 60, 119: 120, 143: 144, 164: 165, 239: 240}   # Windows reports 59.94 Hz as 59


def detect_displays() -> list[dict]:
    modes = native.enum_displays()
    names = _monitor_names() if modes else {}
    out = []
    for i, m in enumerate(modes):
        key = ""
        parts = str(m.get("monitor_id") or "").split("#")
        if len(parts) >= 3:
            key = f"{parts[1]}\\{parts[2]}".upper()
        name = names.get(key, "")
        if not name and len(names) == 1 and len(modes) == 1:
            name = next(iter(names.values()))
        if not name or name.lower().startswith("generic"):
            name = f"Display {i + 1}"
        hz = _NTSC_HZ.get(m["hz"], m["hz"])
        max_hz = max(_NTSC_HZ.get(m["max_hz"], m["max_hz"]), hz)
        out.append({"name": name, "width": m["width"], "height": m["height"], "hz": hz or None,
                    "max_hz": max_hz or None, "primary": m["primary"],
                    "adapter": clean_str(m.get("adapter")), "device": m.get("device")})
    out.sort(key=lambda d: not d["primary"])
    return out


# --------------------------------------------------------------------------- #
# GPU
# --------------------------------------------------------------------------- #

_GPU_CLASS_KEY = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"


def _gpu_registry() -> dict:
    """{adapter name (lower): {'vram': bytes, 'radeon': 'x.y.z'}} from the display class key."""
    out = {}
    for sub in reg_subkeys("HKLM", _GPU_CLASS_KEY):
        if not re.fullmatch(r"\d{4}", sub):
            continue
        path = f"{_GPU_CLASS_KEY}\\{sub}"
        desc = clean_str(reg_value("HKLM", path, "DriverDesc"))
        if not desc:
            continue
        mem = reg_value("HKLM", path, "HardwareInformation.qwMemorySize")
        if isinstance(mem, bytes):
            mem = int.from_bytes(mem[:8], "little")
        radeon = reg_value("HKLM", path, "RadeonSoftwareVersion")
        entry = out.setdefault(desc.lower(), {})
        if isinstance(mem, int) and mem > entry.get("vram", 0):
            entry["vram"] = mem
        if isinstance(radeon, str) and radeon.strip():
            entry["radeon"] = radeon.strip()
    return out


def _round_vram(nbytes: float) -> float | None:
    if not nbytes or nbytes <= 0:
        return None
    gb = nbytes / GB
    if gb >= 3.6:
        return float(round(gb))
    return round(gb * 2) / 2 if gb >= 0.75 else round(gb, 2)


def _friendly_driver(vendor: str, raw: str, radeon: str | None) -> str:
    raw = clean_str(raw)
    if not raw:
        return ""
    if vendor == "NVIDIA":
        digits = raw.replace(".", "")
        if len(digits) >= 5:
            return f"{digits[-5:-2]}.{digits[-2:]}"
    if vendor == "AMD" and radeon:
        return f"Adrenalin {radeon}"
    if vendor == "Intel":
        parts = raw.split(".")
        if len(parts) == 4:
            return f"{parts[2]}.{parts[3]}"
    return raw


def detect_gpus(displays: list[dict], ram_total_gb: float | None = None) -> list[dict]:
    rows = cim("Win32_VideoController", ["Name", "AdapterRAM", "DriverVersion", "DriverDate",
                                         "PNPDeviceID", "AdapterCompatibility"])
    dx = native.dxgi_adapters()
    reg = _gpu_registry()
    smi = {r.get("name", "").lower(): r for r in nvidia_smi(["name", "memory.total", "driver_version"])}
    primary_adapter = next((d.get("adapter", "") for d in displays if d.get("primary")), "").lower()

    if not rows:  # WMI unavailable: fall back to what DXGI reports
        rows = [{"Name": a["name"], "_vendor_id": a["vendor_id"]} for a in dx if not a["software"]]

    out, seen = [], set()
    now = datetime.now()
    for r in rows:
        name = clean_str(r.get("Name"))
        if not name:
            continue
        m = re.search(r"VEN_([0-9A-Fa-f]{4})", str(r.get("PNPDeviceID") or ""))
        vendor_id = int(m.group(1), 16) if m else r.get("_vendor_id")
        dx_match = [a for a in dx if a["name"].strip().lower() == name.lower()]
        if vendor_id is None and dx_match:
            vendor_id = dx_match[0]["vendor_id"]
        kind = classify_gpu(name, vendor_id)
        vendor = _VENDOR_NAMES.get(vendor_id or -1) or (
            "NVIDIA" if re.search(r"nvidia|geforce", name, re.I) else
            "AMD" if re.search(r"radeon|amd", name, re.I) else
            "Intel" if re.search(r"intel", name, re.I) else "")
        ident = (name.lower(), len([s for s in seen if s[0] == name.lower()]))
        seen.add(ident)

        dedicated = max((a["dedicated_bytes"] for a in dx_match), default=0)
        shared = max((a["shared_bytes"] for a in dx_match), default=0)
        if not dedicated:
            dedicated = reg.get(name.lower(), {}).get("vram", 0)
        if not dedicated and name.lower() in smi:
            dedicated = (to_int(smi[name.lower()].get("memory.total"), 0) or 0) * 1024 * 1024
        if not dedicated:
            ar = to_int(r.get("AdapterRAM"), 0) or 0
            dedicated = ar if ar > 0 else 0
        vram_gb = _round_vram(dedicated)

        date = parse_cim_date(r.get("DriverDate"))
        entry = {
            "name": name,
            "display": clean_gpu_name(name) or name,
            "vendor": vendor,
            "type": kind,
            "vram_gb": vram_gb if kind != "integrated" else None,
            "dedicated_gb": vram_gb,
            "shared_gb": _round_vram(shared) if kind == "integrated" else None,
            "driver_version": _friendly_driver(vendor, r.get("DriverVersion") or "", reg.get(name.lower(), {}).get("radeon")),
            "driver_date": date.strftime("%Y-%m-%d") if date else None,
            "driver_age_days": (now - date).days if date else None,
            "is_display_adapter": bool(primary_adapter) and primary_adapter == name.lower(),
        }
        if kind == "integrated" and not entry["shared_gb"] and ram_total_gb:
            entry["shared_gb"] = round(ram_total_gb / 2, 1)
        out.append(entry)
    order = {"discrete": 0, "integrated": 1, "virtual": 2}
    out.sort(key=lambda g: (order.get(g["type"], 3), -(g.get("dedicated_gb") or 0)))
    if out and not any(g["is_display_adapter"] for g in out) and len([g for g in out if g["type"] != "virtual"]) == 1:
        next(g for g in out if g["type"] != "virtual")["is_display_adapter"] = True
    return out


# --------------------------------------------------------------------------- #
# RAM
# --------------------------------------------------------------------------- #

_DDR_TYPES = {20: "DDR", 21: "DDR2", 22: "DDR2", 24: "DDR3", 26: "DDR4", 34: "DDR5",
              27: "LPDDR", 28: "LPDDR2", 29: "LPDDR3", 30: "LPDDR4", 35: "LPDDR5"}
_KINGSTON_SPEEDS = {18: 1866, 21: 2133, 24: 2400, 26: 2666, 29: 2933}
_ENTHUSIAST = re.compile(r"corsair|g\.?\s?skill|kingston|fury|hyperx|ballistix|team|adata|xpg|patriot|viper|"
                         r"klevv|thermaltake|pny|lexar|oloy|v-color|geil", re.I)


def rated_speed_from_part(part: str) -> int | None:
    """Rated (XMP/EXPO) speed in MT/s parsed from a memory kit part number, when recognisable."""
    p = (part or "").upper().replace(" ", "")
    speed = None
    m = re.match(r"F[45]-(\d{4})", p)                                   # G.Skill F4-3600C16-8GVKC
    if m:
        speed = int(m.group(1))
    if speed is None:
        m = re.match(r"CM[A-Z]\d+GX[45]M\d[A-Z](\d{4})", p)              # Corsair CMK16GX4M2B3200C16
        if m:
            speed = int(m.group(1))
    if speed is None:
        m = re.match(r"(?:KF|HX)(\d{4})C\d+D[345]", p)                  # Kingston KF3200C16D4/16GX
        if m:
            speed = int(m.group(1))
    if speed is None:
        m = re.match(r"(?:KF|HX)[345](\d{2})C\d", p)                     # Kingston KF432C16BB/8
        if m:
            n = int(m.group(1))
            speed = _KINGSTON_SPEEDS.get(n, n * 100)
    if speed is None:
        m = re.match(r"(?:BL|CP)\d+G(\d{2})C\d", p)                      # Crucial Ballistix BL8G32C16U4B
        if m:
            speed = int(m.group(1)) * 100
    if speed is None:
        m = re.search(r"UD[45]-(\d{4})", p)                              # TeamGroup TEAMGROUP-UD4-3200
        if m:
            speed = int(m.group(1))
    if speed is None:
        m = re.match(r"AX[45]U(\d{4})", p)                               # ADATA XPG AX4U320016G16A
        if m:
            speed = int(m.group(1))
    if speed is None:
        m = re.match(r"PV[A-Z]*\d+G(\d{3})C", p)                         # Patriot Viper PVS416G320C6K
        if m:
            speed = int(m.group(1)) * 10
    if speed is not None and 1600 <= speed <= 10000:
        return speed
    return None


def _channel_letter(stick: dict) -> str | None:
    text = f"{stick.get('bank') or ''} {stick.get('locator') or ''}".upper()
    m = re.search(r"CHANNEL\s*-?\s*([A-H])\b", text) or re.search(r"DIMM[\s_\-]*([A-H])[\s_\-]?\d", text)
    return m.group(1) if m else None


def detect_channels(sticks: list[dict], hedt: bool = False, soldered: bool = False) -> tuple[str, bool, str]:
    """Return (channel mode, confident, note). Mode is single, dual, quad or unknown."""
    n = len(sticks)
    if n == 0:
        return "unknown", False, ""
    if n == 1:
        if soldered:
            return "unknown", False, "Soldered memory: channel layout cannot be read."
        return "single", True, "Only one RAM stick is installed."
    letters = [_channel_letter(s) for s in sticks]
    if all(letters):
        distinct = len(set(letters))
        if distinct == 1:
            return "single", True, f"All {n} sticks sit on memory channel {letters[0]}."
        if distinct >= 4:
            return "quad", True, ""
        return "dual", True, ""
    if n >= 4 and hedt:
        return "quad", False, "Assumed from stick count."
    return "dual", False, "Assumed from stick count."


def detect_ram(cpu_name: str = "", is_laptop: bool = False) -> dict:
    rows = cim("Win32_PhysicalMemory", ["Capacity", "Speed", "ConfiguredClockSpeed", "SMBIOSMemoryType",
                                        "Manufacturer", "PartNumber", "DeviceLocator", "BankLabel", "FormFactor"])
    arr = cim("Win32_PhysicalMemoryArray", ["MemoryDevices"])
    slots = sum(to_int(a.get("MemoryDevices"), 0) or 0 for a in arr) or None

    sticks = []
    for r in rows:
        cap = to_int(r.get("Capacity"), 0) or 0
        if cap <= 0:
            continue
        configured = to_int(r.get("ConfiguredClockSpeed"), 0) or 0
        spd = to_int(r.get("Speed"), 0) or 0
        part = clean_str(r.get("PartNumber"))
        sticks.append({
            "size_gb": round(cap / GB, 1),
            "speed": configured or spd or None,
            "spd_speed": spd or None,
            "type_code": to_int(r.get("SMBIOSMemoryType")),
            "maker": meaningful(r.get("Manufacturer")),
            "part": part,
            "rated": rated_speed_from_part(part),
            "locator": clean_str(r.get("DeviceLocator")),
            "bank": clean_str(r.get("BankLabel")),
        })

    total_gb = round(sum(s["size_gb"] for s in sticks))
    if not total_gb:
        try:
            import psutil
            total_gb = round(psutil.virtual_memory().total / GB)
        except Exception:
            total_gb = None

    speeds = [s["speed"] for s in sticks if s["speed"]]
    speed = min(speeds) if speeds else None
    codes = [s["type_code"] for s in sticks if s["type_code"]]
    ddr = _DDR_TYPES.get(codes[0]) if codes else None
    if not ddr and speed:
        ddr = "DDR5" if speed >= 4400 else "DDR4" if speed >= 2133 else "DDR3"
    soldered = bool(ddr and ddr.startswith("LPDDR"))
    hedt = bool(re.search(r"threadripper|xeon w|i9-\d+x\b|i[79]-\d+xe?\b|epyc", cpu_name, re.I))
    channel, confident, note = detect_channels(sticks, hedt, soldered)

    rated_vals = [s["rated"] for s in sticks if s["rated"]]
    spd_vals = [s["spd_speed"] for s in sticks if s["spd_speed"]]
    rated = min(rated_vals) if rated_vals else None
    if rated is None and spd_vals and speed and min(spd_vals) >= speed + 400:
        rated = min(spd_vals)

    xmp_suspect, xmp_note = False, ""
    desktop_kit = (not is_laptop) and not soldered
    if speed and ddr in ("DDR4", "DDR5"):
        jedec_floor = 2400 if ddr == "DDR4" else 4800
        enthusiast = any(_ENTHUSIAST.search(f"{s['maker']} {s['part']}") for s in sticks)
        if rated and rated >= speed + 400 and desktop_kit:
            xmp_suspect = True
            xmp_note = (f"Your RAM is running at {speed} MT/s but the kit is rated for {rated} MT/s, "
                        "so the XMP / EXPO / DOCP profile looks disabled.")
        elif speed <= jedec_floor and desktop_kit and (enthusiast or not rated_vals):
            xmp_suspect = True
            xmp_note = (f"Your {ddr} RAM is running at {speed} MT/s, the slow default speed. Most gaming kits "
                        "are rated much higher, so the XMP / EXPO / DOCP profile is probably disabled.")

    return {
        "total_gb": total_gb,
        "stick_count": len(sticks) or None,
        "slots_total": slots,
        "channel": channel,
        "channel_confident": confident,
        "channel_note": note,
        "ddr": ddr,
        "speed_mts": speed,
        "rated_mts": rated,
        "xmp_suspect": xmp_suspect,
        "xmp_note": xmp_note,
        "sticks": [{"size_gb": s["size_gb"], "speed": s["speed"], "maker": s["maker"], "part": s["part"],
                    "slot": s["locator"]} for s in sticks],
    }


# --------------------------------------------------------------------------- #
# Motherboard, BIOS, system
# --------------------------------------------------------------------------- #

_LAPTOP_CHASSIS = {8, 9, 10, 11, 12, 14, 18, 21, 30, 31, 32}


def detect_board_and_system() -> tuple[dict, dict]:
    bb = (cim("Win32_BaseBoard", ["Manufacturer", "Product", "Version"]) or [{}])[0]
    bios = (cim("Win32_BIOS", ["Manufacturer", "SMBIOSBIOSVersion", "ReleaseDate"]) or [{}])[0]
    cs = (cim("Win32_ComputerSystem", ["Manufacturer", "Model", "PCSystemType"]) or [{}])[0]
    enc = (cim("Win32_SystemEnclosure", ["ChassisTypes"]) or [{}])[0]

    bios_date = parse_cim_date(bios.get("ReleaseDate"))
    board = {
        "manufacturer": _maker(bb.get("Manufacturer")),
        "model": meaningful(bb.get("Product")),
        "version": meaningful(bb.get("Version")),
        "bios_vendor": meaningful(bios.get("Manufacturer")),
        "bios_version": meaningful(bios.get("SMBIOSBIOSVersion")),
        "bios_date": bios_date.strftime("%Y-%m-%d") if bios_date else None,
        "bios_age_days": (datetime.now() - bios_date).days if bios_date else None,
    }

    chassis = enc.get("ChassisTypes")
    if isinstance(chassis, (int, str)):
        chassis = [chassis]
    chassis = {to_int(c) for c in (chassis or [])}
    battery, plugged = False, True
    try:
        import psutil
        b = psutil.sensors_battery()
        if b is not None:
            battery, plugged = True, bool(b.power_plugged)
    except Exception:
        pass
    is_laptop = bool(chassis & _LAPTOP_CHASSIS) or to_int(cs.get("PCSystemType")) == 2 or battery
    system = {
        "form_factor": "laptop" if is_laptop else "desktop",
        "manufacturer": _maker(cs.get("Manufacturer")),
        "model": meaningful(cs.get("Model")),
        "has_battery": battery,
        "on_battery": battery and not plugged,
    }
    return board, system


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #

_HEALTH = {0: "Healthy", 1: "Warning", 2: "Unhealthy"}
_BUS = {1: "SCSI", 3: "ATA", 7: "USB", 8: "RAID", 9: "iSCSI", 10: "SAS", 11: "SATA", 12: "SD",
        13: "MMC", 16: "Storage Spaces", 17: "NVMe", 19: "UFS"}


def _drive_type(media: int | None, bus: int | None, spindle: int | None, model: str) -> str:
    ext = bus in (7, 12, 13)
    if bus == 17:
        return "NVMe SSD"
    if ext and media not in (3, 4):
        return "External SSD" if re.search(r"ssd|nvme|solid|extreme", model, re.I) else "External drive"
    ssd = media == 4 or (media in (0, None) and (spindle == 0 or re.search(r"ssd|nvme|solid", model, re.I)))
    if media == 3 or (spindle and spindle > 0 and spindle != 0xFFFFFFFF and not ssd):
        return "External HDD" if ext else "HDD"
    if ssd:
        return "External SSD" if ext else ("SATA SSD" if bus in (11, 3) else "SSD")
    if ext:
        return "USB drive"
    return "Unknown"


def detect_storage() -> list[dict]:
    ns = "root\\Microsoft\\Windows\\Storage"
    disks = cim("MSFT_PhysicalDisk", ["DeviceId", "FriendlyName", "MediaType", "BusType", "Size",
                                      "HealthStatus", "SpindleSpeed"], namespace=ns)
    parts = cim("MSFT_Partition", ["DiskNumber", "DriveLetter"], namespace=ns)
    legacy = False
    if not disks:
        legacy = True
        disks = [{"DeviceId": d.get("Index"), "FriendlyName": d.get("Model"), "Size": d.get("Size"),
                  "MediaType": None, "BusType": 7 if "usb" in str(d.get("InterfaceType") or "").lower() else None,
                  "HealthStatus": None, "SpindleSpeed": None, "_status": d.get("Status")}
                 for d in cim("Win32_DiskDrive", ["Index", "Model", "Size", "InterfaceType", "Status"])]

    letters: dict[int, list[str]] = {}
    for p in parts:
        letter = p.get("DriveLetter")
        if isinstance(letter, int):
            letter = chr(letter) if letter > 0 else ""
        letter = str(letter or "").strip("\x00 ").upper()
        num = to_int(p.get("DiskNumber"))
        if letter and letter.isalpha() and num is not None:
            letters.setdefault(num, []).append(letter)

    usage: dict[str, tuple[int, int]] = {}
    try:
        import psutil
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts or not part.fstype:
                continue
            letter = part.device[:1].upper()
            try:
                u = psutil.disk_usage(part.mountpoint)
                usage[letter] = (u.total, u.used)
            except Exception:
                continue
    except Exception:
        pass

    os_letter = (os.environ.get("SystemDrive") or "C:")[:1].upper()
    out = []
    for d in disks:
        num = to_int(d.get("DeviceId"))
        model = clean_str(d.get("FriendlyName")) or "Unknown drive"
        size = to_int(d.get("Size"), 0) or 0
        media, bus, spindle = to_int(d.get("MediaType")), to_int(d.get("BusType")), to_int(d.get("SpindleSpeed"))
        my_letters = sorted(letters.get(num, [])) if num is not None else []
        total = sum(usage[l][0] for l in my_letters if l in usage)
        used = sum(usage[l][1] for l in my_letters if l in usage)
        health = _HEALTH.get(to_int(d.get("HealthStatus")), "Unknown")
        if legacy and d.get("_status"):
            health = "Healthy" if str(d["_status"]).upper() == "OK" else str(d["_status"])
        out.append({
            "model": model,
            "type": _drive_type(media, bus, spindle, model) if not legacy else (
                "SSD" if re.search(r"ssd|nvme", model, re.I) else "Unknown"),
            "bus": _BUS.get(bus or -1, ""),
            "size_gb": round(size / 1e9) if size else None,
            "used_pct": round(used / total * 100, 1) if total else None,
            "free_pct": round((1 - used / total) * 100, 1) if total else None,
            "free_gb": round((total - used) / GB, 1) if total else None,
            "letters": my_letters,
            "health": health,
            "is_os": os_letter in my_letters,
            "external": bus in (7, 12, 13),
        })
    if out and not any(d["is_os"] for d in out):
        internal = [d for d in out if not d["external"]]
        if len(internal) == 1:  # dynamic disks / Storage Spaces: partition map unavailable
            internal[0]["is_os"] = True
            if os_letter in usage and internal[0]["used_pct"] is None:
                t, u = usage[os_letter]
                internal[0].update(used_pct=round(u / t * 100, 1), free_pct=round((1 - u / t) * 100, 1),
                                   free_gb=round((t - u) / GB, 1), letters=[os_letter])
    out.sort(key=lambda d: (not d["is_os"], d["external"], d["model"]))
    return out


# --------------------------------------------------------------------------- #
# Operating system and power
# --------------------------------------------------------------------------- #

_POWER_PLANS = {"381b4222-f694-41f0-9685-ff5bb260df2e": "Balanced",
                "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c": "High performance",
                "a1841308-3541-4fab-bc81-f71556f20b4a": "Power saver",
                "e9a42b02-d5df-448d-aa00-03f14749eb61": "Ultimate Performance"}


def power_mode_for(plan_guid: str, overlay: str | None) -> str | None:
    """The Windows power mode, or None when it does not apply.

    The power mode slider only works on the Balanced plan. On any other plan Windows reports
    an empty mode, which reads the same as "Balanced" but means "not in use".
    """
    if overlay == "Balanced" and plan_guid and plan_guid != "381b4222-f694-41f0-9685-ff5bb260df2e":
        return None
    return overlay


def detect_os() -> dict:
    row = (cim("Win32_OperatingSystem", ["Caption", "Version", "BuildNumber", "OSArchitecture"]) or [{}])[0]
    cv = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    display_version = clean_str(reg_value("HKLM", cv, "DisplayVersion"))
    ubr = to_int(reg_value("HKLM", cv, "UBR"))
    name = clean_str(row.get("Caption")).replace("Microsoft ", "") or f"Windows {platform.release()}"
    build = clean_str(row.get("BuildNumber")) or platform.version().split(".")[-1]

    plan, plan_guid = "", ""
    out = run_cmd(["powercfg", "/getactivescheme"], timeout=8)
    m = re.search(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\s*(?:\((.*)\))?", out)
    if m:
        plan_guid = m.group(1).lower()
        plan = _POWER_PLANS.get(plan_guid) or clean_str(m.group(2)) or "Custom"

    game_mode = reg_value("HKCU", r"Software\Microsoft\GameBar", "AutoGameModeEnabled")
    hags = reg_value("HKLM", r"SYSTEM\CurrentControlSet\Control\GraphicsDrivers", "HwSchMode")
    dvr = r"Software\Microsoft\Windows\CurrentVersion\GameDVR"
    recording = reg_value("HKCU", dvr, "HistoricalCaptureEnabled")
    if recording is not None:
        recording = bool(recording) and reg_value("HKCU", dvr, "AppCaptureEnabled") != 0
    uptime_days = None
    try:
        import psutil, time
        uptime_days = round((time.time() - psutil.boot_time()) / 86400, 1)
    except Exception:
        pass
    return {
        "name": name,
        "version": display_version,
        "build": f"{build}.{ubr}" if (build and ubr is not None) else build,
        "arch": clean_str(row.get("OSArchitecture")) or platform.machine(),
        "power_plan": plan or "Unknown",
        "power_mode": power_mode_for(plan_guid, native.power_overlay()),
        "game_mode": None if game_mode is None else bool(game_mode),
        "gpu_scheduling": None if hags is None else (to_int(hags) == 2),
        "background_recording": recording,
        "uptime_days": uptime_days,
    }


# --------------------------------------------------------------------------- #
# Everything
# --------------------------------------------------------------------------- #

def detect_all(step=None) -> dict:
    """Run every detector. ``step(label)`` is called before each one for progress display."""
    errors: list[str] = []

    def run(label, fn, default):
        if step:
            step(label)
        try:
            return fn()
        except Exception as exc:  # never let one broken sensor kill the scan
            errors.append(f"{label}: {type(exc).__name__}")
            return default

    cpu = run("Processor", detect_cpu, {"name": "Unknown CPU"})
    board, sysinfo = run("Motherboard and BIOS", detect_board_and_system,
                         ({}, {"form_factor": "desktop", "on_battery": False}))
    is_laptop = sysinfo.get("form_factor") == "laptop"
    ram = run("Memory", lambda: detect_ram(cpu.get("name", ""), is_laptop), {})
    displays = run("Displays", detect_displays, [])
    gpus = run("Graphics", lambda: detect_gpus(displays, ram.get("total_gb")), [])
    storage = run("Storage drives", detect_storage, [])
    osinfo = run("Windows and power plan", detect_os, {})

    def _net():
        from .netinfo import detect_network
        return detect_network()

    def _startup():
        from .startup import detect_startup
        return detect_startup()

    network = run("Network adapters", _net, {})
    startup = run("Startup programs", _startup, [])
    return {"cpu": cpu, "gpus": gpus, "ram": ram, "motherboard": board, "storage": storage,
            "displays": displays, "os": osinfo, "system": sysinfo, "network": network, "startup": startup,
            "meta": {"backend": cim_backend(), "errors": errors}}
