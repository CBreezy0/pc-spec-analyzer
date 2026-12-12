"""Build step: bake the Web3Forms access key into the app without committing it.

GitHub Actions runs this before PyInstaller with the EMAIL_ACCESS_KEY secret in the
environment. It writes pcanalyzer/_build_config.py, which is git-ignored.

    EMAIL_ACCESS_KEY=xxxxxxxx python tools/write_build_config.py

With no key set it writes an empty value, and the built program simply skips the email.
"""

import os
import re
import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "pcanalyzer" / "_build_config.py"


def main() -> int:
    key = os.environ.get("EMAIL_ACCESS_KEY", "").strip()
    if key and not re.fullmatch(r"[A-Za-z0-9\-]{8,80}", key):
        print("EMAIL_ACCESS_KEY does not look like a Web3Forms access key. Refusing to build it in.")
        return 1
    TARGET.write_text(
        '"""Generated at build time by tools/write_build_config.py. Do not commit."""\n'
        f"EMAIL_ACCESS_KEY = {key!r}\n",
        encoding="utf-8",
    )
    print(f"Wrote {TARGET.name}: email key {'present' if key else 'NOT set (emails will be skipped)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
