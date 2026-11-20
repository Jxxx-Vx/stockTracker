"""Run a Python module or script with no console window, its output going to a log file.

    pythonw scripts/run_hidden.pyw <log name> -m <module> [args...]
    pythonw scripts/run_hidden.pyw <log name> <script.py> [args...]

The scheduled tasks and start_app.bat start the tracker this way. Under pythonw there is no console, so
sys.stdout and sys.stderr are None and a print, a warning or a traceback would be lost or would itself crash.
Both point at logs/<log name>.log (under STOCKTRACKER_HOME if set) before anything else is imported, because
modules such as logging and Werkzeug capture sys.stderr when they set up. The target then runs as `python` would
run it, from the project folder: a traceback lands in the log and the exit code is passed on.
"""

import os
import sys

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USAGE = "usage: run_hidden.pyw <log name> -m <module> [args...]  or  run_hidden.pyw <log name> <script.py> [args...]"


def _open_log(name: str):
    home = os.environ.get("STOCKTRACKER_HOME") or PROJECT
    folder = os.path.join(home, "logs")
    os.makedirs(folder, exist_ok=True)
    return open(os.path.join(folder, f"{name}.log"), "a", encoding="utf-8", errors="backslashreplace", buffering=1)


def _run(command: list[str]) -> int | str | None:
    """Run `-m module args...` or `script args...`; the exit code, as sys.exit takes it."""
    import runpy  # imported only now, so anything an import prints reaches the log
    import traceback
    from datetime import datetime

    print(f"=== started {datetime.now().astimezone():%Y-%m-%d %H:%M:%S %z} ===")
    if not command or command == ["-m"]:
        print(USAGE)
        return 2
    try:
        if command[0] == "-m":
            sys.argv = command[1:]  # run_module puts the module's file in sys.argv[0]
            runpy.run_module(command[1], run_name="__main__", alter_sys=True)
        else:
            sys.argv = command
            runpy.run_path(command[0], run_name="__main__")
    except SystemExit as exc:
        return exc.code
    except BaseException:
        traceback.print_exc()
        return 1
    return 0


def main(argv: list[str]) -> int | str | None:
    if not argv:
        return 2  # no log name, so nowhere to say what's wrong
    os.chdir(PROJECT)
    sys.path.insert(0, PROJECT)
    sys.stdout = sys.stderr = _open_log(argv[0])
    return _run(argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
