"""Entry script for the Finance Suite daily login (KiteLogin.exe).

    KiteLogin.exe                 one browser login for both screeners
    KiteLogin.exe --self-check    verify the installed app (no login, no network)
"""
import multiprocessing
import sys
from pathlib import Path

if __name__ == "__main__":
    multiprocessing.freeze_support()
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # repo root
    from finance_suite.kite_login import main
    code = main()
    # Keep the console open after a double-clicked login; never pause for
    # --self-check (build_app.bat runs it unattended).
    if (getattr(sys, "frozen", False) and "--self-check" not in sys.argv[1:]
            and sys.stdin is not None and sys.stdin.isatty()):
        input("\nPress Enter to close this window...")   # keep the console open on Windows
    sys.exit(code)
