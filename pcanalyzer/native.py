"""Direct Win32 API access through ctypes (no extra dependencies).

* DXGI adapter enumeration (accurate VRAM for every vendor)
* Display modes (current resolution / refresh rate and the maximum the monitor offers)
* PDH performance counters (effective CPU clock, per-process GPU usage) using the
  English counter names so it works on any Windows display language
* ICMP echo (ping without parsing localized ping.exe output)
* Native Wi-Fi (link rate, standard, signal) without reading the network name

Everything returns empty results off Windows or on failure.
"""

from __future__ import annotations

import ctypes
import socket
import struct
import sys
import time
from ctypes import wintypes

IS_WINDOWS = sys.platform == "win32"


# --------------------------------------------------------------------------- #
# DXGI
# --------------------------------------------------------------------------- #

class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _DXGI_ADAPTER_DESC1(ctypes.Structure):
    _fields_ = [("Description", wintypes.WCHAR * 128), ("VendorId", wintypes.UINT),
                ("DeviceId", wintypes.UINT), ("SubSysId", wintypes.UINT), ("Revision", wintypes.UINT),
                ("DedicatedVideoMemory", ctypes.c_size_t), ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t), ("AdapterLuid", _LUID), ("Flags", wintypes.UINT)]


def _vcall(ptr, index, restype, argtypes, *args):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    fn_addr = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[index]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(fn_addr)(ptr, *args)


def dxgi_adapters() -> list[dict]:
    """[{name, vendor_id, device_id, dedicated_bytes, shared_bytes, software}]"""
    out: list[dict] = []
    if not IS_WINDOWS:
        return out
    try:
        dxgi = ctypes.WinDLL("dxgi")
        create = dxgi.CreateDXGIFactory1
        create.argtypes = [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
        create.restype = ctypes.c_long
        iid = _GUID(0x770AAE78, 0xF26F, 0x4DBA, (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
        factory = ctypes.c_void_p()
        if create(ctypes.byref(iid), ctypes.byref(factory)) != 0 or not factory:
            return out
        try:
            seen = set()
            for i in range(16):
                adapter = ctypes.c_void_p()
                hr = _vcall(factory, 12, ctypes.c_long, (ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)),
                            i, ctypes.byref(adapter))
                if hr != 0 or not adapter:
                    break
                try:
                    desc = _DXGI_ADAPTER_DESC1()
                    if _vcall(adapter, 10, ctypes.c_long, (ctypes.POINTER(_DXGI_ADAPTER_DESC1),),
                              ctypes.byref(desc)) == 0:
                        ident = (desc.VendorId, desc.DeviceId, desc.AdapterLuid.LowPart, desc.AdapterLuid.HighPart)
                        if ident not in seen:
                            seen.add(ident)
                            out.append({"name": desc.Description, "vendor_id": int(desc.VendorId),
                                        "device_id": int(desc.DeviceId),
                                        "dedicated_bytes": int(desc.DedicatedVideoMemory),
                                        "shared_bytes": int(desc.SharedSystemMemory),
                                        "luid": (int(desc.AdapterLuid.LowPart), int(desc.AdapterLuid.HighPart)),
                                        "software": bool(desc.Flags & 2)})
                finally:
                    _vcall(adapter, 2, ctypes.c_ulong, ())
        finally:
            _vcall(factory, 2, ctypes.c_ulong, ())
    except Exception:
        return out
    return out


class _D3DKMT_OPENADAPTERFROMLUID(ctypes.Structure):
    _fields_ = [("AdapterLuid", _LUID), ("hAdapter", ctypes.c_uint32)]


class _D3DKMT_ADAPTER_PERFDATA(ctypes.Structure):
    _fields_ = [("PhysicalAdapterIndex", ctypes.c_uint32), ("MemoryFrequency", ctypes.c_uint64),
                ("MaxMemoryFrequency", ctypes.c_uint64), ("MaxMemoryFrequencyOC", ctypes.c_uint64),
                ("MemoryBandwidth", ctypes.c_uint64), ("PCIEBandwidth", ctypes.c_uint64),
                ("FanRPM", ctypes.c_uint32), ("Power", ctypes.c_uint32), ("Temperature", ctypes.c_uint32),
                ("PowerStateOverride", ctypes.c_ubyte)]


class _D3DKMT_QUERYADAPTERINFO(ctypes.Structure):
    _fields_ = [("hAdapter", ctypes.c_uint32), ("Type", ctypes.c_uint32),
                ("pPrivateDriverData", ctypes.c_void_p), ("PrivateDriverDataSize", ctypes.c_uint32)]


class _D3DKMT_CLOSEADAPTER(ctypes.Structure):
    _fields_ = [("hAdapter", ctypes.c_uint32)]


def foreground_pid() -> int | None:
    """Process id of the program whose window is in front. Reads no window title or content."""
    if not IS_WINDOWS:
        return None
    try:
        user32 = ctypes.WinDLL("user32")
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value) or None
    except Exception:
        return None


def gpu_temperatures() -> list[dict]:
    """GPU temperature per adapter, read the way Task Manager does: [{name, temp_c, vendor_id}]."""
    out: list[dict] = []
    if not IS_WINDOWS:
        return out
    try:
        gdi = ctypes.WinDLL("gdi32")
        for fn in ("D3DKMTOpenAdapterFromLuid", "D3DKMTQueryAdapterInfo", "D3DKMTCloseAdapter"):
            getattr(gdi, fn).restype = ctypes.c_long
            getattr(gdi, fn).argtypes = [ctypes.c_void_p]
    except Exception:
        return out
    for a in dxgi_adapters():
        if a.get("software"):
            continue
        try:
            op = _D3DKMT_OPENADAPTERFROMLUID()
            op.AdapterLuid.LowPart, op.AdapterLuid.HighPart = a["luid"]
            if gdi.D3DKMTOpenAdapterFromLuid(ctypes.byref(op)) != 0:
                continue
            try:
                perf = _D3DKMT_ADAPTER_PERFDATA()
                q = _D3DKMT_QUERYADAPTERINFO(op.hAdapter, 62, ctypes.cast(ctypes.byref(perf), ctypes.c_void_p),
                                             ctypes.sizeof(perf))
                if gdi.D3DKMTQueryAdapterInfo(ctypes.byref(q)) == 0 and 0 < perf.Temperature < 1500:
                    out.append({"name": a["name"], "temp_c": perf.Temperature / 10.0,
                                "vendor_id": a["vendor_id"]})
            finally:
                close = _D3DKMT_CLOSEADAPTER(op.hAdapter)
                gdi.D3DKMTCloseAdapter(ctypes.byref(close))
        except Exception:
            continue
    return out


# --------------------------------------------------------------------------- #
# Displays
# --------------------------------------------------------------------------- #

class _DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32),
                ("DeviceString", wintypes.WCHAR * 128), ("StateFlags", wintypes.DWORD),
                ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]


class _DEVMODEW(ctypes.Structure):
    _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
                ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
                ("dmPositionX", wintypes.LONG), ("dmPositionY", wintypes.LONG),
                ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
                ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
                ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
                ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
                ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
                ("dmICMMethod", wintypes.DWORD), ("dmICMIntent", wintypes.DWORD),
                ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
                ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
                ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD)]


def enum_displays() -> list[dict]:
    """Active displays: [{device, adapter, monitor, monitor_id, width, height, hz, max_hz, primary}]"""
    out: list[dict] = []
    if not IS_WINDOWS:
        return out
    try:
        user32 = ctypes.WinDLL("user32")
        edd = user32.EnumDisplayDevicesW
        edd.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_DISPLAY_DEVICEW), wintypes.DWORD]
        edd.restype = wintypes.BOOL
        eds = user32.EnumDisplaySettingsW
        eds.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_DEVMODEW)]
        eds.restype = wintypes.BOOL
        for i in range(64):
            dd = _DISPLAY_DEVICEW()
            dd.cb = ctypes.sizeof(dd)
            if not edd(None, i, ctypes.byref(dd), 0):
                break
            if not (dd.StateFlags & 0x1) or (dd.StateFlags & 0x8):  # not on desktop, or mirroring driver
                continue
            dm = _DEVMODEW()
            dm.dmSize = ctypes.sizeof(dm)
            if not eds(dd.DeviceName, 0xFFFFFFFF, ctypes.byref(dm)):
                continue
            w, h, hz = int(dm.dmPelsWidth), int(dm.dmPelsHeight), int(dm.dmDisplayFrequency)
            if hz in (0, 1):
                hz = 0
            max_hz = hz
            for j in range(4000):
                m = _DEVMODEW()
                m.dmSize = ctypes.sizeof(m)
                if not eds(dd.DeviceName, j, ctypes.byref(m)):
                    break
                if int(m.dmPelsWidth) == w and int(m.dmPelsHeight) == h and max_hz < int(m.dmDisplayFrequency) <= 600:
                    max_hz = int(m.dmDisplayFrequency)
            mon = _DISPLAY_DEVICEW()
            mon.cb = ctypes.sizeof(mon)
            mon_name, mon_id = "", ""
            if edd(dd.DeviceName, 0, ctypes.byref(mon), 1):  # EDD_GET_DEVICE_INTERFACE_NAME
                mon_name, mon_id = mon.DeviceString, mon.DeviceID
            out.append({"device": dd.DeviceName, "adapter": dd.DeviceString, "monitor": mon_name,
                        "monitor_id": mon_id, "width": w, "height": h, "hz": hz, "max_hz": max_hz,
                        "primary": bool(dd.StateFlags & 0x4)})
    except Exception:
        return out
    return out


# --------------------------------------------------------------------------- #
# PDH performance counters
# --------------------------------------------------------------------------- #

class _PDH_FMT_COUNTERVALUE(ctypes.Structure):
    _fields_ = [("CStatus", wintypes.DWORD), ("doubleValue", ctypes.c_double)]


class _PDH_ITEM(ctypes.Structure):
    _fields_ = [("szName", wintypes.LPWSTR), ("FmtValue", _PDH_FMT_COUNTERVALUE)]


_PDH_FMT_DOUBLE = 0x00000200
_PDH_FMT_NOCAP100 = 0x00008000
_PDH_MORE_DATA = 0x800007D2


class PdhQuery:
    """Minimal PDH wrapper. Rate counters need two ``collect()`` calls before values exist."""

    def __init__(self) -> None:
        self.ok = False
        self._h = wintypes.HANDLE()
        if not IS_WINDOWS:
            return
        try:
            self._pdh = ctypes.WinDLL("pdh")
            for name in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData",
                         "PdhGetFormattedCounterValue", "PdhGetFormattedCounterArrayW", "PdhCloseQuery"):
                getattr(self._pdh, name).restype = ctypes.c_uint32
            self._pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wintypes.HANDLE)]
            self._pdh.PdhAddEnglishCounterW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, ctypes.c_size_t,
                                                        ctypes.POINTER(wintypes.HANDLE)]
            self._pdh.PdhCollectQueryData.argtypes = [wintypes.HANDLE]
            self._pdh.PdhGetFormattedCounterValue.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                              ctypes.POINTER(wintypes.DWORD),
                                                              ctypes.POINTER(_PDH_FMT_COUNTERVALUE)]
            self._pdh.PdhGetFormattedCounterArrayW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                               ctypes.POINTER(wintypes.DWORD),
                                                               ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
            self._pdh.PdhCloseQuery.argtypes = [wintypes.HANDLE]
            self.ok = self._pdh.PdhOpenQueryW(None, 0, ctypes.byref(self._h)) == 0
        except Exception:
            self.ok = False

    def add(self, path: str):
        if not self.ok:
            return None
        h = wintypes.HANDLE()
        try:
            if self._pdh.PdhAddEnglishCounterW(self._h, path, 0, ctypes.byref(h)) != 0:
                return None
        except Exception:
            return None
        return h

    def collect(self) -> bool:
        if not self.ok:
            return False
        try:
            return self._pdh.PdhCollectQueryData(self._h) == 0
        except Exception:
            return False

    def value(self, counter, nocap: bool = False) -> float | None:
        if not self.ok or counter is None:
            return None
        val = _PDH_FMT_COUNTERVALUE()
        fmt = _PDH_FMT_DOUBLE | (_PDH_FMT_NOCAP100 if nocap else 0)
        try:
            if self._pdh.PdhGetFormattedCounterValue(counter, fmt, None, ctypes.byref(val)) != 0:
                return None
        except Exception:
            return None
        return float(val.doubleValue) if val.CStatus in (0, 1) else None

    def array(self, counter, nocap: bool = False) -> list[tuple[str, float]]:
        """Values of a wildcard counter as [(instance name, value)]."""
        if not self.ok or counter is None:
            return []
        fmt = _PDH_FMT_DOUBLE | (_PDH_FMT_NOCAP100 if nocap else 0)
        try:
            size, count = wintypes.DWORD(0), wintypes.DWORD(0)
            rc = self._pdh.PdhGetFormattedCounterArrayW(counter, fmt, ctypes.byref(size), ctypes.byref(count), None)
            if rc != _PDH_MORE_DATA or size.value == 0:
                return []
            buf = ctypes.create_string_buffer(size.value + 1024)
            size = wintypes.DWORD(size.value + 1024)
            rc = self._pdh.PdhGetFormattedCounterArrayW(counter, fmt, ctypes.byref(size), ctypes.byref(count), buf)
            if rc != 0:
                return []
            items = ctypes.cast(buf, ctypes.POINTER(_PDH_ITEM))
            out = []
            for i in range(count.value):
                it = items[i]
                if it.FmtValue.CStatus in (0, 1):
                    out.append((it.szName or "", float(it.FmtValue.doubleValue)))
            return out
        except Exception:
            return []

    def close(self) -> None:
        if self.ok:
            try:
                self._pdh.PdhCloseQuery(self._h)
            except Exception:
                pass
            self.ok = False


class ClockSampler:
    """Effective CPU clock as a percentage of the base clock (what Task Manager shows as Speed)."""

    def __init__(self) -> None:
        self.q = PdhQuery()
        self.h = self.q.add(r"\Processor Information(*)\% Processor Performance")
        self.available = self.h is not None and self.q.collect()

    def mark(self) -> None:
        if self.available:
            self.q.collect()

    def sample(self) -> dict | None:
        """Average since the previous mark()/sample(): {'total': %, 'max_core': %}."""
        if not self.available or not self.q.collect():
            return None
        vals = self.q.array(self.h, nocap=True)
        if not vals:
            return None
        cores = [v for n, v in vals if "_Total" not in n and v > 0]
        total = next((v for n, v in vals if n == "_Total"), None)
        if total is None and cores:
            total = sum(cores) / len(cores)
        if not total:
            return None
        return {"total": total, "max_core": max(cores) if cores else total}

    def close(self) -> None:
        self.q.close()


# --------------------------------------------------------------------------- #
# ICMP ping
# --------------------------------------------------------------------------- #

class _IP_OPTION_INFORMATION(ctypes.Structure):
    _fields_ = [("Ttl", ctypes.c_ubyte), ("Tos", ctypes.c_ubyte), ("Flags", ctypes.c_ubyte),
                ("OptionsSize", ctypes.c_ubyte), ("OptionsData", ctypes.c_void_p)]


class _ICMP_ECHO_REPLY(ctypes.Structure):
    _fields_ = [("Address", ctypes.c_uint32), ("Status", ctypes.c_uint32),
                ("RoundTripTime", ctypes.c_uint32), ("DataSize", ctypes.c_ushort),
                ("Reserved", ctypes.c_ushort), ("Data", ctypes.c_void_p),
                ("Options", _IP_OPTION_INFORMATION)]


def icmp_ping(ip: str, count: int = 10, timeout_ms: int = 1000, interval_s: float = 0.15) -> list[float | None]:
    """Round-trip times in ms (None for a lost packet). Empty list if ICMP is unavailable."""
    if not IS_WINDOWS:
        return []
    try:
        iphlp = ctypes.WinDLL("iphlpapi")
        iphlp.IcmpCreateFile.restype = wintypes.HANDLE
        iphlp.IcmpSendEcho.argtypes = [wintypes.HANDLE, ctypes.c_uint32, ctypes.c_void_p, wintypes.WORD,
                                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD]
        iphlp.IcmpSendEcho.restype = wintypes.DWORD
        iphlp.IcmpCloseHandle.argtypes = [wintypes.HANDLE]
        handle = iphlp.IcmpCreateFile()
        if not handle or handle == wintypes.HANDLE(-1).value:
            return []
        addr = struct.unpack("<I", socket.inet_aton(ip))[0]
        payload = b"pc-spec-analyzer-latency-probe--"
        data = ctypes.create_string_buffer(payload, len(payload))
        reply_size = ctypes.sizeof(_ICMP_ECHO_REPLY) + len(payload) + 16
        reply = ctypes.create_string_buffer(reply_size)
        results: list[float | None] = []
        try:
            for i in range(count):
                t0 = time.perf_counter()
                n = iphlp.IcmpSendEcho(handle, addr, data, len(payload), None, reply, reply_size, timeout_ms)
                elapsed = (time.perf_counter() - t0) * 1000.0
                if n:
                    rep = ctypes.cast(reply, ctypes.POINTER(_ICMP_ECHO_REPLY)).contents
                    if rep.Status == 0:
                        rtt = float(rep.RoundTripTime)
                        results.append(elapsed if abs(elapsed - rtt) < 2.0 else rtt)
                    else:
                        results.append(None)
                else:
                    results.append(None)
                if i >= 2 and all(r is None for r in results):
                    results.extend([None] * (count - len(results)))
                    break
                if i < count - 1:
                    time.sleep(interval_s)
        finally:
            iphlp.IcmpCloseHandle(handle)
        return results
    except Exception:
        return []


# --------------------------------------------------------------------------- #
# Native Wi-Fi (link details only; the network name is never read)
# --------------------------------------------------------------------------- #

class _WLAN_INTERFACE_INFO(ctypes.Structure):
    _fields_ = [("InterfaceGuid", _GUID), ("strInterfaceDescription", wintypes.WCHAR * 256),
                ("isState", wintypes.DWORD)]


class _DOT11_SSID(ctypes.Structure):
    _fields_ = [("uSSIDLength", wintypes.ULONG), ("ucSSID", ctypes.c_ubyte * 32)]


class _WLAN_ASSOCIATION_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("dot11Ssid", _DOT11_SSID), ("dot11BssType", wintypes.DWORD),
                ("dot11Bssid", ctypes.c_ubyte * 6), ("dot11PhyType", wintypes.DWORD),
                ("uDot11PhyIndex", wintypes.ULONG), ("wlanSignalQuality", wintypes.ULONG),
                ("ulRxRate", wintypes.ULONG), ("ulTxRate", wintypes.ULONG)]


class _WLAN_SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("bSecurityEnabled", wintypes.BOOL), ("bOneXEnabled", wintypes.BOOL),
                ("dot11AuthAlgorithm", wintypes.DWORD), ("dot11CipherAlgorithm", wintypes.DWORD)]


class _WLAN_CONNECTION_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("isState", wintypes.DWORD), ("wlanConnectionMode", wintypes.DWORD),
                ("strProfileName", wintypes.WCHAR * 256),
                ("wlanAssociationAttributes", _WLAN_ASSOCIATION_ATTRIBUTES),
                ("wlanSecurityAttributes", _WLAN_SECURITY_ATTRIBUTES)]


_PHY_NAMES = {4: "Wi-Fi 2 (802.11a)", 5: "Wi-Fi 1 (802.11b)", 6: "Wi-Fi 3 (802.11g)",
              7: "Wi-Fi 4 (802.11n)", 8: "Wi-Fi 5 (802.11ac)", 10: "Wi-Fi 6 (802.11ax)",
              11: "Wi-Fi 7 (802.11be)"}


def wifi_link() -> dict | None:
    """Details of the connected Wi-Fi link: standard, band, signal %, rx/tx Mbps. None if not on Wi-Fi."""
    if not IS_WINDOWS:
        return None
    try:
        wlan = ctypes.WinDLL("wlanapi")
    except OSError:
        return None
    try:
        handle = wintypes.HANDLE()
        negotiated = wintypes.DWORD()
        wlan.WlanOpenHandle.argtypes = [wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
                                        ctypes.POINTER(wintypes.HANDLE)]
        wlan.WlanOpenHandle.restype = wintypes.DWORD
        if wlan.WlanOpenHandle(2, None, ctypes.byref(negotiated), ctypes.byref(handle)) != 0:
            return None
        wlan.WlanEnumInterfaces.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        wlan.WlanEnumInterfaces.restype = wintypes.DWORD
        wlan.WlanQueryInterface.argtypes = [wintypes.HANDLE, ctypes.POINTER(_GUID), wintypes.DWORD, ctypes.c_void_p,
                                            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_void_p),
                                            ctypes.c_void_p]
        wlan.WlanQueryInterface.restype = wintypes.DWORD
        wlan.WlanFreeMemory.argtypes = [ctypes.c_void_p]
        wlan.WlanCloseHandle.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        result = None
        try:
            plist = ctypes.c_void_p()
            if wlan.WlanEnumInterfaces(handle, None, ctypes.byref(plist)) != 0 or not plist:
                return None
            try:
                n = ctypes.cast(plist, ctypes.POINTER(wintypes.DWORD))[0]
                base = plist.value + 8
                for i in range(min(n, 8)):
                    info = _WLAN_INTERFACE_INFO.from_address(base + i * ctypes.sizeof(_WLAN_INTERFACE_INFO))
                    if info.isState != 1:  # wlan_interface_state_connected
                        continue
                    size, pdata = wintypes.DWORD(), ctypes.c_void_p()
                    if wlan.WlanQueryInterface(handle, ctypes.byref(info.InterfaceGuid), 7, None,
                                               ctypes.byref(size), ctypes.byref(pdata), None) != 0 or not pdata:
                        continue
                    try:
                        attrs = _WLAN_CONNECTION_ATTRIBUTES.from_address(pdata.value)
                        assoc = attrs.wlanAssociationAttributes
                        result = {"standard": _PHY_NAMES.get(int(assoc.dot11PhyType), "Wi-Fi"),
                                  "phy": int(assoc.dot11PhyType),
                                  "signal_pct": int(assoc.wlanSignalQuality),
                                  "rx_mbps": round(assoc.ulRxRate / 1000.0, 1),
                                  "tx_mbps": round(assoc.ulTxRate / 1000.0, 1),
                                  "adapter": info.strInterfaceDescription}
                    finally:
                        wlan.WlanFreeMemory(pdata)
                    size, pdata = wintypes.DWORD(), ctypes.c_void_p()
                    if wlan.WlanQueryInterface(handle, ctypes.byref(info.InterfaceGuid), 8, None,
                                               ctypes.byref(size), ctypes.byref(pdata), None) == 0 and pdata:
                        try:
                            channel = int(ctypes.cast(pdata, ctypes.POINTER(wintypes.ULONG))[0])
                            result["channel"] = channel
                            if channel <= 14 and not (result["phy"] >= 10 and result["rx_mbps"] > 700):
                                result["band"] = "2.4 GHz"
                            elif channel <= 14:
                                result["band"] = "6 GHz"
                            else:
                                result["band"] = "5 GHz"
                        finally:
                            wlan.WlanFreeMemory(pdata)
                    break
            finally:
                wlan.WlanFreeMemory(plist)
        finally:
            wlan.WlanCloseHandle(handle, None)
        return result
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Power mode overlay (Windows 10/11 "Power mode" slider)
# --------------------------------------------------------------------------- #

def power_overlay() -> str | None:
    if not IS_WINDOWS:
        return None
    try:
        powrprof = ctypes.WinDLL("powrprof")
        fn = powrprof.PowerGetEffectiveOverlayScheme
        fn.argtypes = [ctypes.POINTER(_GUID)]
        fn.restype = wintypes.DWORD
        g = _GUID()
        if fn(ctypes.byref(g)) != 0:
            return None
        return {0x00000000: "Balanced", 0xDED574B5: "Best performance", 0x961CC777: "Best power efficiency",
                0x3AF9B8D9: "Better performance"}.get(int(g.Data1))
    except Exception:
        return None


def _guid_text(g: _GUID) -> str:
    import uuid
    return str(uuid.UUID(bytes_le=bytes(g)))


def power_overlay_guid() -> str | None:
    """The power mode the user picked (Settings > System > Power), as a GUID string. All zeros = Balanced."""
    if not IS_WINDOWS:
        return None
    try:
        powrprof = ctypes.WinDLL("powrprof")
        for name in ("PowerGetEffectiveOverlayScheme", "PowerGetActualOverlayScheme"):   # same one Settings shows
            fn = getattr(powrprof, name, None)
            if fn is None:
                continue
            fn.argtypes = [ctypes.POINTER(_GUID)]
            fn.restype = wintypes.DWORD
            g = _GUID()
            if fn(ctypes.byref(g)) == 0:
                return _guid_text(g)
    except Exception:
        return None
    return None


def set_power_overlay(guid: str) -> bool:
    """Set the Windows power mode. True only if Windows reports the new mode afterwards."""
    if not IS_WINDOWS:
        return False
    try:
        import uuid
        g = _GUID.from_buffer_copy(uuid.UUID(guid).bytes_le)
        powrprof = ctypes.WinDLL("powrprof")
        fn = powrprof.PowerSetActiveOverlayScheme
        fn.argtypes = [ctypes.POINTER(_GUID)]
        fn.restype = wintypes.DWORD
        if fn(ctypes.byref(g)) != 0:
            return False
        now = power_overlay_guid()
        return now is None or now.lower() == guid.lower()
    except Exception:
        return False


def _display_api():
    user32 = ctypes.WinDLL("user32")
    eds = user32.EnumDisplaySettingsW
    eds.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_DEVMODEW)]
    eds.restype = wintypes.BOOL
    cds = user32.ChangeDisplaySettingsExW
    cds.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_DEVMODEW), wintypes.HWND, wintypes.DWORD, ctypes.c_void_p]
    cds.restype = wintypes.LONG
    return eds, cds


def current_refresh_rate(device: str) -> int | None:
    """The refresh rate a display is using right now, exactly as Windows stores it (59, 60, 144, ...)."""
    if not IS_WINDOWS:
        return None
    try:
        eds, _ = _display_api()
        dm = _DEVMODEW()
        dm.dmSize = ctypes.sizeof(dm)
        if not eds(device, 0xFFFFFFFF, ctypes.byref(dm)):
            return None
        return int(dm.dmDisplayFrequency) or None
    except Exception:
        return None


def set_refresh_rate(device: str, hz: int, test_only: bool = False) -> tuple[bool, str]:
    """Switch one display to ``hz`` at its current resolution. Returns (worked, reason if not).

    Only a mode the display itself lists is used, and Windows is asked to test it first.
    With ``test_only`` it stops after that test and changes nothing.
    """
    if not IS_WINDOWS:
        return False, "not Windows"
    try:
        eds, cds = _display_api()
        cur = _DEVMODEW()
        cur.dmSize = ctypes.sizeof(cur)
        if not eds(device, 0xFFFFFFFF, ctypes.byref(cur)):
            return False, "display not found"
        if int(cur.dmDisplayFrequency) == hz and not test_only:
            return True, ""
        best = None
        for j in range(4000):
            m = _DEVMODEW()
            m.dmSize = ctypes.sizeof(m)
            if not eds(device, j, ctypes.byref(m)):
                break
            same = (m.dmPelsWidth == cur.dmPelsWidth and m.dmPelsHeight == cur.dmPelsHeight
                    and m.dmBitsPerPel == cur.dmBitsPerPel and not (m.dmDisplayFlags & 0x2))      # 0x2 = interlaced
            if same and int(m.dmDisplayFrequency) in (hz, hz - 1) and (best is None or m.dmDisplayFrequency > best):
                best = int(m.dmDisplayFrequency)
        if best is None:
            return False, "the display does not list that mode"
        cur.dmDisplayFrequency = best
        cur.dmFields = 0x400000 | 0x80000 | 0x100000 | 0x40000      # frequency, width, height, bits per pixel
        if cds(device, ctypes.byref(cur), None, 0x2, None) != 0:      # CDS_TEST
            return False, "Windows rejected the mode"
        if test_only:
            return True, ""
        rc = cds(device, ctypes.byref(cur), None, 0x1, None)          # CDS_UPDATEREGISTRY
        return (rc == 0, "" if rc == 0 else f"code {rc}")
    except Exception as exc:
        return False, type(exc).__name__


def enable_ansi() -> bool:
    """Turn on ANSI escape processing in the Windows console. True if colors can be used."""
    if not IS_WINDOWS:
        return sys.stdout.isatty()
    try:
        if not sys.stdout.isatty():
            return False
        k32 = ctypes.WinDLL("kernel32")
        k32.GetStdHandle.restype = wintypes.HANDLE
        h = k32.GetStdHandle(-11)
        mode = wintypes.DWORD()
        if not k32.GetConsoleMode(wintypes.HANDLE(h), ctypes.byref(mode)):
            return False
        return bool(k32.SetConsoleMode(wintypes.HANDLE(h), mode.value | 0x0004))
    except Exception:
        return False
