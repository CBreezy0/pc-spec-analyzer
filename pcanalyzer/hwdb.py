"""Hardware database loading and name matching.

Everything here is pure Python with no Windows calls, so it is fully unit-testable.
The matcher never raises on unknown hardware: it falls back to heuristics and marks
the result as ``source == "estimated"``.
"""

from __future__ import annotations

import json
import os
import re
import sys
from functools import lru_cache


def resource_path(*parts: str) -> str:
    """Path to a bundled resource, both from source and from a PyInstaller exe."""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))
    )
    return os.path.join(base, *parts)


@lru_cache(maxsize=4)
def load_db(path: str | None = None) -> dict:
    p = path or resource_path("data", "hardware_db.json")
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------- #
# Name cleaning
# --------------------------------------------------------------------------- #

def _norm(name: str) -> str:
    s = (name or "").lower()
    s = re.sub(r"\((r|tm|c)\)", " ", s)
    s = s.replace("®", " ").replace("™", " ")
    return re.sub(r"\s+", " ", s).strip()


def clean_cpu_name(name: str) -> str:
    s = name or ""
    s = re.sub(r"\((R|TM|C)\)", "", s, flags=re.I)
    s = re.sub(r"@\s*[\d.]+\s*[GM]Hz", "", s, flags=re.I)
    s = re.sub(r"\b\d+(st|nd|rd|th) Gen\b", "", s, flags=re.I)
    s = re.sub(r"\b(\d+|Dual|Quad|Six|Eight|Twelve|Sixteen)-Core\b", "", s, flags=re.I)
    s = re.sub(r"\b(CPU|Processor)\b", "", s, flags=re.I)
    s = re.sub(r"\b(with|w/)\s+Radeon.*$", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip(" -")


def clean_gpu_name(name: str) -> str:
    s = name or ""
    s = re.sub(r"\((R|TM|C)\)", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip()


# --------------------------------------------------------------------------- #
# CPU matching
# --------------------------------------------------------------------------- #

def cpu_key(name: str) -> str | None:
    """Extract the database key from a Windows CPU name string."""
    s = _norm(name)
    m = re.search(r"\bi([3579])[- ]?(n?\d{3,5}[a-z]{0,2}\d?)\b", s)
    if m and ("intel" in s or "core" in s or s.startswith("i")):
        return f"i{m.group(1)}-{m.group(2)}"
    m = re.search(r"\bultra\s+([3579])\s+(?:pro\s+)?(\d{3}[a-z]{0,2})\b", s)
    if m:
        return f"ultra {m.group(1)} {m.group(2)}"
    m = re.search(r"\bthreadripper\s+(?:pro\s+)?(\d{4}[a-z]{0,2})\b", s)
    if m:
        return f"threadripper {m.group(1)}"
    m = re.search(
        r"\bryzen\s+(ai\s+)?(?:max\+?\s+)?(?:(?:pro\s+)?[3579]\s+)?(?:pro\s+)?(?:hx\s+|h\s+)?(?:pro\s+)?"
        r"(\d{3,4}[a-z0-9]{0,4})\b",
        s,
    )
    if m:
        return ("ryzen ai " if m.group(1) else "ryzen ") + m.group(2)
    return None


_INTEL_GEN_ST = {2: 38, 3: 42, 4: 48, 5: 50, 6: 55, 7: 60, 8: 66, 9: 70,
                 10: 76, 11: 92, 12: 112, 13: 118, 14: 120}
_AMD_DESKTOP_ST = {1: 62, 2: 68, 3: 82, 4: 79, 5: 98, 7: 122, 8: 114, 9: 140}


def _name_based_st(key: str | None, name: str) -> tuple[float | None, bool, bool]:
    """Guess a single-thread index from the model name. Returns (st, is_mobile, is_x3d)."""
    s = _norm(name)
    if not key:
        return None, False, False
    if key.startswith("i") and "-" in key:
        tier = int(key[1])
        model = key.split("-", 1)[1]
        digits = re.match(r"n?(\d+)", model)
        suffix = re.sub(r"^n?\d+", "", model)
        if not digits:
            return None, False, False
        d = digits.group(1)
        if model.startswith("n"):
            return 62.0, True, False
        if len(d) >= 5:
            gen = int(d[:2])
        elif d[0] == "1":
            gen = int(d[:2])
        else:
            gen = int(d[0])
        st = float(_INTEL_GEN_ST.get(gen, 120 if gen > 14 else 40))
        st *= {3: 0.96, 5: 1.0, 7: 1.05, 9: 1.09}.get(tier, 1.0)
        mobile = bool(re.match(r"(u|y|h|hk|hx|hs|p|g\d)", suffix))
        if suffix.startswith(("u", "y", "g")):
            st *= 0.90
        elif suffix.startswith("k"):
            st *= 1.06
        elif suffix.startswith("t"):
            st *= 0.90
        return st, mobile, False
    if key.startswith("ultra"):
        model = key.split()[-1]
        num = int(re.match(r"\d+", model).group(0))
        suffix = re.sub(r"^\d+", "", model)
        st = 114.0 if num < 200 else 140.0
        if suffix in ("u",):
            st *= 0.92
        elif suffix == "v":
            st *= 0.90
        mobile = suffix in ("u", "h", "hx", "v")
        return st, mobile, False
    if key.startswith("ryzen ai"):
        return 124.0, True, False
    if key.startswith("threadripper"):
        num = int(re.search(r"\d{4}", key).group(0))
        return float({1: 62, 2: 68, 3: 84, 5: 104, 7: 128, 9: 142}.get(num // 1000, 90)), False, False
    if key.startswith("ryzen"):
        model = key.split()[-1]
        m = re.match(r"(\d{3,4})([a-z0-9]*)", model)
        if not m:
            return None, False, False
        num, suffix = m.group(1), m.group(2)
        x3d = "x3d" in suffix
        mobile = bool(re.match(r"(u|h|hs|hx|c|e)", suffix)) and not suffix.startswith("x")
        if len(num) == 3:  # Ryzen 200/300 series mobile naming
            return 120.0, True, x3d
        series = int(num[0])
        if mobile:
            if series in (7, 8):
                st = {1: 70, 2: 70, 3: 92, 4: 114, 5: 118}.get(int(num[2]), 100)
            else:
                st = {2: 50, 3: 57, 4: 76, 5: 86, 6: 96, 9: 138}.get(series, 80)
            return float(st), True, x3d
        return float(_AMD_DESKTOP_ST.get(series, 100)), False, x3d
    if "intel" in s or "amd" in s:
        return None, False, False
    return None, False, False


def _effective_cores(key: str | None, cores: int, threads: int) -> float:
    cores = max(1, cores)
    threads = max(cores, threads)
    is_intel = bool(key) and (key.startswith("i") or key.startswith("ultra"))
    if is_intel and key.startswith("ultra") and threads == cores and cores >= 8:
        return cores * 0.72  # P+E mix without hyper-threading
    if is_intel and cores < threads < 2 * cores and cores >= 8:
        p = threads - cores
        e = cores - p
        return p * 1.28 + e * 0.55
    return cores + 0.28 * (threads - cores)


def heuristic_cpu(name: str, cores: int | None, threads: int | None,
                  bench_st: float | None = None, bench_mt: float | None = None,
                  is_laptop: bool = False) -> dict:
    """Estimate CPU indexes for a model that is not in the database."""
    key = cpu_key(name)
    cores = int(cores or 4)
    threads = int(threads or cores)
    name_st, mobile, x3d = _name_based_st(key, name)
    mobile = mobile or is_laptop

    if name_st and bench_st:
        st = 0.4 * name_st + 0.6 * bench_st
        basis = "model name and live benchmark"
    elif bench_st:
        st = bench_st
        basis = "live benchmark"
    elif name_st:
        st = name_st
        basis = "model name"
    else:
        st = 70.0
        basis = "core count only"

    eff = _effective_cores(key, cores, threads)
    mt_formula = st * eff / 7.68 * (0.88 if mobile else 1.0)
    mt = (0.4 * mt_formula + 0.6 * bench_mt) if bench_mt else mt_formula

    if threads <= 4:
        core_factor = 0.62
    elif cores <= 4:
        core_factor = 0.82
    elif threads <= 6:
        core_factor = 0.90
    else:
        core_factor = 1.0
    game = st * core_factor * (1.22 if x3d else 1.0) * (0.93 if mobile else 1.0)

    socket = infer_socket(key, name, mobile)
    return {
        "key": key, "name": clean_cpu_name(name) or "Unknown CPU",
        "st": round(st, 1), "mt": round(mt, 1), "game": round(game, 1),
        "cores": cores, "threads": threads, "boost": None, "socket": socket,
        "class": "laptop" if mobile else "desktop",
        "source": "estimated", "basis": basis,
    }


def infer_socket(key: str | None, name: str = "", mobile: bool = False,
                 wmi_socket: str | None = None) -> str | None:
    if wmi_socket:
        w = wmi_socket.upper().replace(" ", "")
        for sock in ("AM5", "AM4", "LGA1851", "LGA1700", "LGA1200", "LGA1151", "STR5", "TR4", "STRX4"):
            if sock in w:
                return sock
    if mobile:
        return "BGA"
    if not key:
        return None
    if key.startswith("ultra"):
        return "LGA1851"
    if key.startswith("i") and "-" in key:
        d = re.match(r"n?(\d+)", key.split("-", 1)[1])
        if not d:
            return None
        ds = d.group(1)
        gen = int(ds[:2]) if (len(ds) >= 5 or ds[0] == "1") else int(ds[0])
        return {6: "LGA1151-v1", 7: "LGA1151-v1", 8: "LGA1151", 9: "LGA1151", 10: "LGA1200",
                11: "LGA1200", 12: "LGA1700", 13: "LGA1700", 14: "LGA1700"}.get(gen)
    if key.startswith("ryzen") and not key.startswith("ryzen ai"):
        m = re.search(r"(\d{4})", key)
        if m:
            return "AM4" if int(m.group(1)[0]) <= 5 else "AM5"
    return None


def match_cpu(name: str, db: dict, cores: int | None = None, threads: int | None = None,
              bench_st: float | None = None, bench_mt: float | None = None,
              is_laptop: bool = False, wmi_socket: str | None = None) -> dict:
    """Look a CPU up in the database, falling back to a heuristic estimate."""
    cpus = db.get("cpus", {})
    aliases = db.get("cpu_aliases", {})
    key = cpu_key(name or "")
    candidates: list[tuple[str, float, str]] = []
    if key:
        candidates.append((key, 1.0, ""))
        if key in aliases and isinstance(aliases[key], str):
            candidates.append((aliases[key], 1.0, "close variant"))
        if key.startswith(("i", "ultra")):
            if key.endswith("kf"):
                candidates.append((key[:-1], 1.0, ""))
            elif key.endswith("f"):
                candidates.append((key[:-1], 1.0, ""))
            elif key.endswith("t"):
                candidates.append((key[:-1], 0.88, "low-power T variant"))
            elif key.endswith("s") and not key.endswith("ks"):
                candidates.append((key[:-1], 0.97, ""))
    for cand, factor, note in candidates:
        e = cpus.get(cand)
        if not e:
            continue
        out = dict(e)
        out["key"] = cand
        out["name"] = clean_cpu_name(name) or e.get("name", cand)
        out["db_name"] = e.get("name", cand)
        out.setdefault("class", "desktop")
        out["source"] = "database"
        if factor != 1.0:
            for f in ("st", "mt", "game"):
                out[f] = round(out[f] * factor, 1)
            out["boost"] = None
        if note:
            out["basis"] = note
        if cores:
            out["cores"] = int(cores)
        if threads:
            out["threads"] = int(threads)
        sock = infer_socket(cand, name, out["class"] == "laptop", wmi_socket)
        if out.get("socket") in (None, "") and sock:
            out["socket"] = sock
        return out
    return heuristic_cpu(name or "", cores, threads, bench_st, bench_mt, is_laptop) | (
        {"socket": infer_socket(key, name or "", is_laptop, wmi_socket)}
        if infer_socket(key, name or "", is_laptop, wmi_socket) else {}
    )


# --------------------------------------------------------------------------- #
# GPU matching
# --------------------------------------------------------------------------- #

_VIRTUAL_PAT = re.compile(
    r"basic render|basic display|remote display|virtual|parsec|citrix|vmware|hyper-v|"
    r"displaylink|indirect display|\bidd\b|spacedesk|sunshine|oculus|teamviewer|anydesk|"
    r"splashtop|\brdp\b|duet display|mirage",
    re.I,
)

VENDOR_NVIDIA, VENDOR_AMD, VENDOR_INTEL, VENDOR_MICROSOFT = 0x10DE, 0x1002, 0x8086, 0x1414


def classify_gpu(name: str, vendor_id: int | None = None) -> str:
    """Return 'discrete', 'integrated' or 'virtual'."""
    n = _norm(name)
    if vendor_id == VENDOR_MICROSOFT or _VIRTUAL_PAT.search(n):
        return "virtual"
    if vendor_id == VENDOR_NVIDIA or re.search(r"nvidia|geforce|quadro|\brtx\b|\bgtx\b", n):
        return "discrete"
    if vendor_id == VENDOR_INTEL or "intel" in n:
        if re.search(r"arc\s*(pro\s*)?[ab]\d{3}", n) or "iris xe max" in n:
            return "discrete"
        return "integrated"
    if vendor_id == VENDOR_AMD or re.search(r"radeon|\bamd\b|\bati\b|firepro", n):
        if re.search(r"vega\s*(3|6|7|8|9|10|11)\b", n):
            return "integrated"
        if re.search(r"\brx\s*\d{3,4}", n) or re.search(r"\brx vega\b", n):
            return "discrete"
        if "radeon vii" in n or re.search(r"\br[579]\s*m?\d{3}|\bhd\s*\d{4}\b|firepro|radeon pro\s*w?x?\s*\d", n):
            return "discrete"
        return "integrated"
    return "discrete"


def gpu_key(name: str) -> tuple[str | None, bool]:
    """Extract (database key, looks_like_laptop_chip) from a GPU name."""
    n = _norm(name)
    laptop = bool(re.search(r"laptop|max-q|mobile|notebook", n))
    m = re.search(r"\b(rtx|gtx|gt)\s*(\d{3,4})\s*(ti\s*super|ti|super)?\b", n)
    if m:
        key = f"{m.group(1)} {m.group(2)}"
        if m.group(3):
            key += " " + re.sub(r"\s+", " ", m.group(3))
        return key, laptop
    m = re.search(r"\bmx\s*(\d{3})\b", n)
    if m:
        return f"mx {m.group(1)}", True
    m = re.search(r"\brx\s*(\d{3,4})(m|s)?\s*(xtx|xt|gre)?\b", n)
    if m:
        key = f"rx {m.group(1)}{m.group(2) or ''}"
        if m.group(3):
            key += " " + m.group(3)
        return key, laptop or bool(m.group(2))
    m = re.search(r"\brx vega\s*(56|64)?", n)
    if m:
        return ("rx vega " + m.group(1)) if m.group(1) else "rx vega", laptop
    if "radeon vii" in n:
        return "radeon vii", laptop
    m = re.search(r"\barc\s*(?:pro\s*)?([ab]\d{3})(m)?\b", n)
    if m:
        return f"arc {m.group(1)}{m.group(2) or ''}", laptop or bool(m.group(2))
    return None, laptop


def _vram_guess_score(vram_gb: float | None) -> float:
    v = vram_gb or 0
    for limit, score in ((1.5, 10), (2.5, 18), (4.5, 40), (6.5, 70), (8.5, 100),
                         (12.5, 160), (16.5, 220), (24.5, 320)):
        if v <= limit:
            return float(score)
    return 400.0


def _heuristic_gpu_score(key: str | None, vram_gb: float | None) -> tuple[float, str]:
    if key:
        m = re.match(r"(rtx|gtx|gt) (\d{3,4})( ti super| ti| super)?$", key)
        if m:
            num = int(m.group(2))
            gen, tier = num // 100, num % 100
            base60 = {4: 6, 5: 9, 6: 13, 7: 19, 9: 30, 10: 55, 16: 68, 20: 87,
                      30: 100, 40: 119, 50: 140, 60: 165}.get(gen, 100)
            tier_mult = {10: 0.18, 20: 0.2, 30: 0.26, 40: 0.4, 50: 0.62, 60: 1.0,
                         70: 1.5, 80: 2.1, 90: 2.6}.get(tier, 1.0)
            suffix = (m.group(3) or "").strip()
            suf_mult = {"ti": 1.15, "super": 1.12, "ti super": 1.25}.get(suffix, 1.0)
            return base60 * tier_mult * suf_mult, "model number"
        m = re.match(r"rx (\d{3,4})(m|s)?( xtx| xt| gre)?$", key)
        if m:
            num = int(m.group(1))
            suffix = (m.group(3) or "").strip()
            suf_mult = {"xt": 1.12, "xtx": 1.25, "gre": 1.05}.get(suffix, 1.0)
            if num >= 5000:
                gen, tier = num // 1000, (num % 1000) // 100
                base600 = {5: 80, 6: 92, 7: 113, 8: 130, 9: 150}.get(gen, 100)
                tier_mult = {3: 0.35, 4: 0.5, 5: 0.62, 6: 1.0, 7: 1.4, 8: 1.85, 9: 2.4}.get(tier, 1.0)
                mob = 0.85 if m.group(2) else 1.0
                return base600 * tier_mult * suf_mult * mob, "model number"
            tier = (num % 100) // 10
            return {5: 15, 6: 22, 7: 43, 8: 50, 9: 55}.get(tier, 25) * 1.0, "model number"
    return _vram_guess_score(vram_gb), "VRAM size"


def match_gpu(name: str, db: dict, vram_gb: float | None = None,
              system_is_laptop: bool = False, kind: str | None = None) -> dict:
    """Look a GPU up in the database, falling back to a heuristic estimate."""
    name = name or ""
    kind = kind or classify_gpu(name)
    n = _norm(name)
    gpus = db.get("gpus", {})

    if kind == "integrated":
        for e in db.get("integrated_gpus", []):
            try:
                if re.search(e["pattern"], n):
                    return {"key": None, "name": clean_gpu_name(name) or e["name"], "db_name": e["name"],
                            "score": float(e["score"]), "vram": None, "integrated": True,
                            "laptop": system_is_laptop, "source": "database"}
            except re.error:
                continue
        return {"key": None, "name": clean_gpu_name(name) or "Integrated graphics", "score": 10.0,
                "vram": None, "integrated": True, "laptop": system_is_laptop,
                "source": "estimated", "basis": "generic integrated graphics"}

    key, looks_laptop = gpu_key(name)
    laptop = looks_laptop or system_is_laptop
    entry = None
    note = None
    if key:
        if laptop and (key + " laptop") in gpus:
            entry = dict(gpus[key + " laptop"])
            key = key + " laptop"
        elif key in gpus:
            entry = dict(gpus[key])
            if laptop and not entry.get("laptop"):
                gen = re.search(r"\d{3,4}", key)
                factor = 0.9 if gen and int(gen.group(0)) < 3000 and key.startswith(("gtx", "rtx")) else 0.85
                if "max-q" in n:
                    factor -= 0.07
                entry["score"] = round(entry["score"] * factor, 1)
                note = "laptop version of a desktop chip (scaled down)"
    if entry:
        variants = entry.pop("variants", None)
        if variants and vram_gb:
            v = variants.get(str(int(round(vram_gb))))
            if v:
                entry.update(v)
        out = {"key": key, "name": clean_gpu_name(name) or entry["name"], "db_name": entry["name"],
               "score": float(entry["score"]), "vram": entry.get("vram"), "integrated": False,
               "laptop": laptop, "source": "database", "vendor": entry.get("vendor")}
        if note:
            out["basis"] = note
        return out

    score, basis = _heuristic_gpu_score(key, vram_gb)
    if laptop and basis == "model number" and key and not re.search(r"\d(m|s)\b", key):
        score *= 0.85
    return {"key": key, "name": clean_gpu_name(name) or "Unknown GPU", "score": round(score, 1),
            "vram": vram_gb, "integrated": False, "laptop": laptop,
            "source": "estimated", "basis": basis}
