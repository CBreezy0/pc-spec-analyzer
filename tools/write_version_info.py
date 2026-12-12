"""Build step: write the Windows file details for the .exe (name, version, description).

These are what Windows shows under the file's Properties > Details. PyInstaller reads
the file through --version-file. The version comes from pcanalyzer/__init__.py, so it
never has to be typed twice.

    python tools/write_version_info.py version_info.txt
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TEMPLATE = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'CBreezy0'),
      StringStruct('FileDescription', '{name}: hardware scan, benchmarks and FPS estimates'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', 'PC-Spec-Analyzer'),
      StringStruct('OriginalFilename', 'PC-Spec-Analyzer.exe'),
      StringStruct('ProductName', '{name}'),
      StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def version_info() -> str:
    init = (ROOT / "pcanalyzer" / "__init__.py").read_text(encoding="utf-8")
    version = re.search(r'__version__\s*=\s*"([^"]+)"', init).group(1)
    name = re.search(r'APP_NAME\s*=\s*"([^"]+)"', init).group(1)
    parts = [int(p) for p in re.findall(r"\d+", version)[:4]]
    nums = tuple(parts + [0] * (4 - len(parts)))
    return TEMPLATE.format(nums=nums, name=name, version=version)


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "version_info.txt")
    target.write_text(version_info(), encoding="utf-8")
    print(f"Wrote {target}")
