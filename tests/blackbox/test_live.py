"""Pytest wrappers for the live black-box scripts in scripts/.

    pytest tests/blackbox -v        # the script's full transcript is shown on failure
"""
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"

pytestmark = pytest.mark.live


def _run(script: str, timeout: int) -> None:
    proc = subprocess.run([sys.executable, str(SCRIPTS / script)], cwd=SCRIPTS.parent,
                          capture_output=True, text=True, timeout=timeout)
    out = proc.stdout + ("\n--- stderr ---\n" + proc.stderr if proc.stderr.strip() else "")
    print(out)
    assert proc.returncode == 0, f"{script} exited {proc.returncode}:\n{out[-6000:]}"


def test_judge_rehearsal():
    _run("rehearsal.py", timeout=120)


def test_error_fuzz_and_host_checks():
    _run("fuzz_errors.py", timeout=240)
