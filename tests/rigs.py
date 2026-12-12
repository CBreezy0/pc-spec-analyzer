"""Mock PCs used by the test suite (same shape as pcanalyzer.hardware.detect_all output)."""

from pcanalyzer.hwdb import classify_gpu


def rig(cpu, gpu, *, vram=None, ram_gb=16, sticks=2, channel="dual", ddr="DDR4", speed=3200,
        res=(1920, 1080), hz=144, max_hz=None, os_drive="NVMe SSD", laptop=False,
        cores=None, threads=None, used_pct=50, extra_gpus=None):
    gpus = [{"name": gpu, "type": classify_gpu(gpu or ""), "vram_gb": vram, "is_display_adapter": True,
             "driver_age_days": 30, "driver_date": "2026-11-01"}]
    gpus += extra_gpus or []
    return {
        "cpu": {"name": cpu, "cores": cores, "threads": threads},
        "gpus": gpus,
        "ram": {"total_gb": ram_gb, "stick_count": sticks, "channel": channel, "ddr": ddr,
                "speed_mts": speed, "xmp_suspect": False},
        "motherboard": {"manufacturer": "TestBoard", "model": "B-Series"},
        "storage": [{"model": "Test Drive 1TB", "type": os_drive, "is_os": True, "size_gb": 1000,
                     "used_pct": used_pct, "free_pct": 100 - used_pct, "health": "Healthy"}],
        "displays": [{"name": "Test Monitor", "width": res[0], "height": res[1], "hz": hz,
                      "max_hz": max_hz or hz, "primary": True}],
        "os": {"name": "Windows 11", "power_plan": "Balanced"},
        "system": {"form_factor": "laptop" if laptop else "desktop", "on_battery": False},
        "network": {"type": "Ethernet", "link_mbps": 1000, "adapters": []},
        "startup": [],
    }


LOW_END = dict(cpu="Intel(R) Core(TM) i3-8100 CPU @ 3.60GHz", gpu="NVIDIA GeForce GTX 1050 Ti", vram=4,
               ram_gb=8, sticks=1, channel="single", speed=2400, res=(1920, 1080), hz=60, os_drive="HDD")
MID_RANGE = dict(cpu="AMD Ryzen 5 5600 6-Core Processor", gpu="NVIDIA GeForce RTX 3060", vram=12,
                 ram_gb=16, res=(1920, 1080), hz=144)
HIGH_END = dict(cpu="AMD Ryzen 7 7800X3D 8-Core Processor", gpu="NVIDIA GeForce RTX 4090", vram=24,
                ram_gb=32, ddr="DDR5", speed=6000, res=(3840, 2160), hz=144)
TOP_END = dict(cpu="AMD Ryzen 7 9800X3D 8-Core Processor", gpu="NVIDIA GeForce RTX 5090", vram=32,
               ram_gb=64, ddr="DDR5", speed=6000, res=(3840, 2160), hz=240)
