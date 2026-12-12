"""PC Spec Analyzer launcher.

Run from source:   python main.py
Build the .exe:    see .github/workflows/build.yml (PyInstaller)

Everything is imported inside the __main__ guard on purpose. The CPU benchmark starts
worker processes, and on Windows each worker re-runs this file; the guard plus
freeze_support() make those workers go straight to their job.
"""

import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    try:
        from pcanalyzer.cli import main
        code = main()
    except KeyboardInterrupt:
        code = 130
    except Exception as exc:  # last-resort guard so a double-clicked .exe never just vanishes
        print(f"\nSomething went wrong: {type(exc).__name__}: {exc}")
        try:
            if sys.stdin and sys.stdin.isatty():
                input("Press Enter to close this window.")
        except Exception:
            pass
        code = 1
    sys.exit(code)
