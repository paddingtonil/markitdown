#!/usr/bin/env python3
"""onnxruntime sends usage events to Microsoft unless it is told not to before it loads.
Usage: build/python-runtime/bin/python3 -B tests/telemetry_test.py"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent / "engine"


def files_left(first: str) -> list[str]:
    """What onnxruntime writes in an empty home folder when `first` runs before it."""
    with tempfile.TemporaryDirectory() as home:
        env = {"PATH": os.environ["PATH"], "HOME": home, "TMPDIR": home + "/"}
        code = f"import sys; sys.path.insert(0, {str(ENGINE)!r}); {first}; import onnxruntime"
        subprocess.run([sys.executable, "-B", "-c", code], env=env, cwd=home, stderr=subprocess.DEVNULL, check=True)
        return [str(p.relative_to(home)) for p in Path(home).rglob("*") if p.is_file()]


FAULTS = 0
# A release that no longer does it makes the first check fail: the switch can go.
for name, first, quiet in (
    ("onnxruntime alone keeps a device ID", "pass", False),
    ("not with the converter", "import convert_driver", True),
    ("not with the website import", "import web_import", True),
):
    left = files_left(first)
    passed = not left if quiet else any("deviceid" in f for f in left)
    FAULTS += not passed
    print("PASS" if passed else "FAIL", name, "" if passed else left)
sys.exit(bool(FAULTS))
