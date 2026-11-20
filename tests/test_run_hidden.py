"""scripts/run_hidden.pyw, the launcher the scheduled tasks start under pythonw: everything the target prints,
a traceback included, goes to logs/<log name>.log, and the target's exit code is passed on."""

import subprocess
import sys
from pathlib import Path

LAUNCHER = Path(__file__).resolve().parent.parent / "scripts" / "run_hidden.pyw"


def _launch(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(LAUNCHER), *args], capture_output=True, text=True, encoding="utf-8", timeout=60
    )


def _script(folder: Path, body: str) -> Path:
    script = folder / "target.py"
    script.write_text(body, encoding="utf-8")
    return script


def _log(home: Path, name: str) -> str:
    return (home / "logs" / f"{name}.log").read_text(encoding="utf-8")


def test_script_output_and_traceback_go_to_the_log(home, tmp_path):
    script = _script(tmp_path, 'if __name__ == "__main__":\n    print("hello")\n    raise ValueError("boom")\n')
    result = _launch("t", str(script))
    assert result.returncode != 0
    assert (result.stdout, result.stderr) == ("", "")  # nothing reaches the console: pythonw has none
    log = _log(home, "t")
    assert "=== started" in log
    assert "hello" in log
    assert "ValueError: boom" in log


def test_module_form_passes_arguments(home):
    result = _launch("m", "-m", "tracker.research", "--help")
    assert result.returncode == 0
    assert "--scheduled" in _log(home, "m")


def test_exit_code_is_passed_on(home, tmp_path):
    script = _script(tmp_path, "import sys\nsys.exit(int(sys.argv[1]))\n")
    assert _launch("e", str(script), "3").returncode == 3


def test_each_run_appends_to_the_log(home, tmp_path):
    script = _script(tmp_path, 'print("run")\n')
    assert _launch("a", str(script)).returncode == 0
    assert _launch("a", str(script)).returncode == 0
    assert _log(home, "a").count("=== started") == 2
