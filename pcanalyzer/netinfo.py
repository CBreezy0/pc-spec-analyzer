"""Network connection: is this PC on an Ethernet cable or Wi-Fi, and how fast is the link?

Privacy: no IP address, MAC address, Wi-Fi network name (SSID) or router address is
stored. The router's address is looked up only to ping it, held in memory in
``gateway_for_ping()`` and never written to any report.
"""

from __future__ import annotations

import re

from . import native
from .winquery import IS_WINDOWS, cim, clean_str, run_cmd, to_float, to_int

_NS = "root\\StandardCimv2"
_VPN_PAT = re.compile(r"vpn|wireguard|wintun|tap-windows|tap adapter|openvpn|nordlynx|proton|tunnel|tailscale|"
                      r"zerotier|anyconnect|fortinet|pangp|globalprotect|mullvad|expressvpn|surfshark|cloudflare warp|"
                      r"hamachi|radmin", re.I)
_VIRTUAL_PAT = re.compile(r"virtual|hyper-v|vmware|virtualbox|loopback|bluetooth|wi-fi direct|wan miniport|"
                          r"kernel debug|teredo|isatap|6to4|npcap|vethernet", re.I)


def _adapter_type(desc: str, medium: int | None, virtual: bool) -> str:
    if _VPN_PAT.search(desc):
        return "VPN"
    if medium == 10 or "bluetooth" in desc.lower():
        return "Bluetooth"
    if virtual or _VIRTUAL_PAT.search(desc):
        return "Virtual"
    if medium in (1, 9) or re.search(r"wi-?fi|wireless|802\.11|wlan", desc, re.I):
        return "Wi-Fi"
    if medium == 8 or re.search(r"mobile broadband|wwan|lte|5g modem", desc, re.I):
        return "Cellular"
    if medium in (0, 14, None):
        return "Ethernet"
    return "Other"


def _default_route() -> tuple[int | None, str | None]:
    """(interface index, gateway address) of the lowest-metric default route. Gateway stays in memory only."""
    best = None
    for r in cim("Win32_NetworkAdapterConfiguration", ["InterfaceIndex", "DefaultIPGateway", "IPConnectionMetric"],
                 where="IPEnabled = TRUE"):
        gws = r.get("DefaultIPGateway")
        if isinstance(gws, str):
            gws = [gws]
        gw = next((g for g in (gws or []) if isinstance(g, str) and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", g)), None)
        if not gws:
            continue
        metric = to_int(r.get("IPConnectionMetric"), 9999)
        if best is None or metric < best[0]:
            best = (metric, to_int(r.get("InterfaceIndex")), gw)
    return (best[1], best[2]) if best else (None, None)


def gateway_for_ping() -> str | None:
    """Router address for the latency test. Callers must not store or print it."""
    try:
        return _default_route()[1]
    except Exception:
        return None


def _wifi_from_netsh() -> dict | None:
    """Fallback when the WLAN API is unavailable. Reads rate/signal lines only, never the network name."""
    out = run_cmd(["netsh", "wlan", "show", "interfaces"], timeout=8)
    if not out:
        return None
    res: dict = {}
    for line in out.splitlines():
        if ":" not in line:
            continue
        key, val = (s.strip() for s in line.split(":", 1))
        k = key.lower()
        if k.startswith("receive rate"):
            res["rx_mbps"] = to_float(val)
        elif k.startswith("transmit rate"):
            res["tx_mbps"] = to_float(val)
        elif k == "signal":
            res["signal_pct"] = to_int(val.rstrip("%"))
        elif k == "radio type":
            std = {"802.11be": "Wi-Fi 7 (802.11be)", "802.11ax": "Wi-Fi 6 (802.11ax)", "802.11ac": "Wi-Fi 5 (802.11ac)",
                   "802.11n": "Wi-Fi 4 (802.11n)"}.get(val.lower())
            res["standard"] = std or val
        elif k == "band":
            res["band"] = val.replace("GHz", " GHz").replace("  ", " ").strip()
        elif k == "channel":
            res["channel"] = to_int(val)
    return res if res.get("rx_mbps") or res.get("signal_pct") else None


def _band_from_channel(channel: int | None, wifi: dict) -> str | None:
    if not channel:
        return None
    fast_ax = (wifi.get("phy") or 0) >= 10 and (wifi.get("rx_mbps") or 0) > 600
    if channel <= 14:
        return "6 GHz" if fast_ax and channel % 4 == 1 else "2.4 GHz"
    if channel % 4 == 1 and channel not in (149, 153, 157, 161, 165, 169, 173, 177):
        return "6 GHz"
    return "5 GHz"


def detect_network() -> dict:
    if not IS_WINDOWS:
        return {}
    rows = cim("MSFT_NetAdapter", ["InterfaceDescription", "InterfaceIndex", "NdisPhysicalMedium", "MediaConnectState",
                                   "ReceiveLinkSpeed", "TransmitLinkSpeed", "Virtual", "HardwareInterface"],
               namespace=_NS)
    if not rows:  # older systems / CIM namespace missing
        rows = [{"InterfaceDescription": r.get("Name"), "InterfaceIndex": r.get("InterfaceIndex"),
                 "NdisPhysicalMedium": None, "MediaConnectState": 1 if to_int(r.get("NetConnectionStatus")) == 2 else 2,
                 "ReceiveLinkSpeed": r.get("Speed"), "TransmitLinkSpeed": r.get("Speed"),
                 "Virtual": not r.get("PhysicalAdapter"), "HardwareInterface": r.get("PhysicalAdapter")}
                for r in cim("Win32_NetworkAdapter", ["Name", "InterfaceIndex", "NetConnectionStatus", "Speed",
                                                      "PhysicalAdapter"])]
    route_index, _gateway = _default_route()

    adapters, by_index = [], {}
    for r in rows:
        desc = clean_str(r.get("InterfaceDescription"))
        if not desc:
            continue
        virtual = bool(r.get("Virtual")) or r.get("HardwareInterface") is False
        kind = _adapter_type(desc, to_int(r.get("NdisPhysicalMedium")), virtual)
        connected = to_int(r.get("MediaConnectState")) == 1
        rx = to_float(r.get("ReceiveLinkSpeed"), 0) or 0
        tx = to_float(r.get("TransmitLinkSpeed"), 0) or 0
        if rx >= 1e15:  # "unknown" sentinel
            rx = 0
        entry = {"name": desc, "type": kind, "connected": connected,
                 "link_mbps": round(rx / 1e6, 1) if (connected and rx) else None,
                 "tx_mbps": round(tx / 1e6, 1) if (connected and tx and tx < 1e15) else None}
        idx = to_int(r.get("InterfaceIndex"))
        if idx is not None:
            by_index[idx] = entry
        if kind in ("Ethernet", "Wi-Fi", "Cellular", "VPN"):
            adapters.append(entry)

    active = by_index.get(route_index) if route_index is not None else None
    vpn = bool(active and active["type"] in ("VPN", "Virtual")) or any(
        a["type"] == "VPN" and a["connected"] for a in adapters)
    physical = active
    if not physical or physical["type"] not in ("Ethernet", "Wi-Fi", "Cellular"):
        live = [a for a in adapters if a["connected"] and a["type"] in ("Ethernet", "Wi-Fi", "Cellular")]
        live.sort(key=lambda a: {"Ethernet": 0, "Wi-Fi": 1, "Cellular": 2}[a["type"]])
        physical = live[0] if live else None

    wifi = None
    if physical and physical["type"] == "Wi-Fi":
        wifi = native.wifi_link() or _wifi_from_netsh() or {}
        if wifi and not wifi.get("band"):
            wifi["band"] = _band_from_channel(wifi.get("channel"), wifi)
        wifi.pop("adapter", None)
        wifi.pop("phy", None)

    ctype = physical["type"] if physical else ("Offline" if route_index is None else "Unknown")
    link = physical.get("link_mbps") if physical else None
    if wifi and wifi.get("rx_mbps"):
        link = wifi["rx_mbps"]
    return {
        "type": ctype,
        "adapter": physical["name"] if physical else None,
        "link_mbps": link,
        "link_up_mbps": (wifi or {}).get("tx_mbps") or (physical or {}).get("tx_mbps"),
        "wifi": wifi,
        "vpn": vpn,
        "online": route_index is not None,
        "adapters": [a for a in adapters if a["type"] != "VPN"],
    }
