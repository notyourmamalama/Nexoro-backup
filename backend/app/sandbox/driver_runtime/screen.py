"""The picture of a desktop's virtual screen, taken by the driver user (S7-T01)."""

import base64
import struct
import subprocess
from typing import Any

from app.sandbox.browser_driver import DriverRefusal
from app.sandbox.driver_runtime.config import DISPLAY

# in base64 this is the computer connector's own limit for one screenshot
MAX_PNG = 600_000
CAPTURE = ["/usr/bin/maim", "--hidecursor", "--format=png"]


def capture() -> dict[str, Any]:
    try:
        png = subprocess.run(  # noqa: S603 - a fixed command
            CAPTURE, env={"DISPLAY": DISPLAY}, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=True,
        ).stdout  # fmt: skip
        width, height = struct.unpack(">II", png[16:24])
    except (OSError, subprocess.SubprocessError, struct.error):
        raise DriverRefusal("screenshot_failed") from None
    if len(png) > MAX_PNG:
        # shortcut: a page full of photos can be refused; shrink the screen if that happens in use
        raise DriverRefusal("screenshot_too_large")
    return {"width": width, "height": height, "image": base64.b64encode(png).decode()}
