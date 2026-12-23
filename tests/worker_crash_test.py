#!/usr/bin/env python3
"""OpenCV reads past the end of some images it resizes; the workers must survive it,
and a crash that still happens must be retried and never hidden.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/worker_crash_test.py"""
import ctypes
import mmap
import os
import signal
import subprocess
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent / "engine"
sys.path.insert(0, str(ENGINE))
# (width, height, new width, new height, channels): each read past the end in OpenCV 5.0.0.
SIZES = [(337, 1185, 160, 1184, 3), (1519, 1153, 768, 1152, 3), (770, 1154, 576, 1152, 1), (51, 1089, 32, 1088, 3)]


def resize_at_the_edge(guarded: bool) -> None:
    """In a child process: resizes images that end right before forbidden memory."""
    import cv2
    import numpy as np

    if guarded:
        import convert_driver

        convert_driver._make_opencv_resize_safe()
    libc, page = ctypes.CDLL(None), mmap.PAGESIZE
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, *[ctypes.c_int] * 3, ctypes.c_longlong]
    libc.mprotect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    for width, height, new_width, new_height, channels in SIZES:
        count = width * height * channels
        size = (count + page - 1) // page * page
        base = libc.mmap(None, size + page, 3, 0x1002, -1, 0)
        assert libc.mprotect(base + size, page, 0) == 0
        pixels = np.frombuffer((ctypes.c_uint8 * count).from_address(base + size - count), np.uint8)
        image = pixels.reshape((height, width, channels) if channels > 1 else (height, width))
        image[:] = np.random.default_rng(1).integers(0, 255, image.shape)
        done = cv2.resize(image, (new_width, new_height))
        # The same pixels with room behind them: what OpenCV gives when it survives.
        room = np.zeros((height + 64, *image.shape[1:]), np.uint8)
        room[:height] = image
        plain = getattr(cv2.resize, "__wrapped__", cv2.resize)
        assert (done == plain(room[:height], (new_width, new_height))).all()
        cv2.resize(src=image, dsize=None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)


if len(sys.argv) > 1:
    resize_at_the_edge(sys.argv[1] == "guarded")
    sys.exit()

import convert_driver as driver  # noqa: E402

FAULTS = 0


def check(name, passed):
    global FAULTS
    FAULTS += not passed
    print("PASS" if passed else "FAIL", name)


def child(mode):
    return subprocess.run([sys.executable, "-B", __file__, mode], stderr=subprocess.DEVNULL).returncode


# A newer OpenCV without the fault makes this fail: the guard can then go.
check("OpenCV alone crashes on these images", -child("plain") in (signal.SIGSEGV, signal.SIGBUS))
check("with the guard it does not, and gives the same pixels", child("guarded") == 0)


def run(codes):
    """The result of `_run_worker_subprocess` for children that end with `codes`, and how many ran."""
    ran = []

    class Child:
        def __init__(self, *args, **kwargs):
            self.returncode = codes[len(ran)]
            ran.append(self)

        def communicate(self):
            return b'{"markdown": "ok"}', None

    real, subprocess.Popen = subprocess.Popen, Child
    try:
        return driver._run_worker_subprocess("--flag", "a.pdf")["markdown"], len(ran)
    except RuntimeError:
        return "failed", len(ran)
    finally:
        subprocess.Popen = real


check("a crash is tried once more", run([-signal.SIGSEGV, 0]) == ("ok", 2))
check("two crashes are a failure", run([-signal.SIGSEGV, -signal.SIGBUS, 0]) == ("failed", 2))
check("an ordinary error is not repeated", run([1, 0]) == ("failed", 1))
check("a worker killed for memory is not repeated", run([-signal.SIGKILL, 0]) == ("failed", 1))

# When Docling fails for good, the result says that a simpler engine read the file.
import contextlib  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import tempfile  # noqa: E402

LINE = "The road runs along the ridge and has a view of the valley below."


def pdf() -> bytes:
    drawing = "BT /F 11 Tf 14 TL 50 750 Td " + " ".join(f"({LINE}) Tj T*" for _ in range(30)) + " ET"
    parts = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R"
        " /Resources << /Font << /F << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>",
        f"<< /Length {len(drawing)} >>\nstream\n{drawing}\nendstream",
    ]
    out, places = "%PDF-1.4\n", []
    for number, part in enumerate(parts, 1):
        places.append(len(out))
        out += f"{number} 0 obj\n{part}\nendobj\n"
    table = "".join(f"{place:010d} 00000 n \n" for place in places)
    out += f"xref\n0 5\n0000000000 65535 f \n{table}trailer << /Size 5 /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF"
    return out.encode("latin-1")


def convert(docling):
    driver._convert_via_docling_subprocess = docling
    os.environ["MARKITDOWN_DIAGNOSTICS"] = "0"
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "road.pdf")
        Path(path).write_bytes(pdf())
        sys.argv, shown = ["convert_driver.py", path], io.StringIO()
        with contextlib.redirect_stdout(shown):
            driver.main()
    return json.loads(shown.getvalue())


def crash(path):
    raise RuntimeError("worker exited with -11")


def says_so(result):
    return any("simpler engine" in warning for warning in result["warnings"])


result = convert(crash)
check("a file that Docling could not read is sent to review and says why",
      LINE in result["markdown"] and result["needs_confirmation"] and says_so(result))
result = convert(lambda path: "\n".join([LINE] * 30))
check("a file that Docling read is not", not result["needs_confirmation"] and not says_so(result))
sys.exit(bool(FAULTS))
