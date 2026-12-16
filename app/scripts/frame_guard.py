"""Refuse to continue an E2E run when the brain's newest frame shows more
than the target app. Needs PYTHONPATH=src (Pillow).

    python app/scripts/frame_guard.py CLIENT_LOG

The client crops Private-mode capture to a region around the target app and
logs it: `capture region X,Y WxHpt; windows: [layer 0 onscreen true alpha 1.0
X,Y WxH] ...`. The guard maps the target's largest on-screen window from that
line into the frame's pixels and fails when more than 2% of the frame outside
it is lit. FRAME_GUARD_OUT=path keeps the frame it judged.
"""

import base64
import os
import re
import sys
from io import BytesIO
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from brain_ctl import call  # noqa: E402

from cantata.privacy import MAX_LIT_OUTSIDE, lit_outside_rects  # noqa: E402

REGION = re.compile(r"capture region (-?[\d.]+),(-?[\d.]+) ([\d.]+)x([\d.]+)pt; windows: (.*)")
WINDOW = re.compile(r"onscreen true alpha [\d.]+ (-?[\d.]+),(-?[\d.]+) ([\d.]+)x([\d.]+)")


def window_rect(log: str, frame_w: int) -> list[int] | None:
    """The target's largest on-screen window, in frame pixels, from the client's
    last `capture region` line."""
    lines = [m for m in map(REGION.search, log.splitlines()) if m]
    if not lines:
        return None
    rx, ry, rw, _rh, windows = lines[-1].groups()
    wins = [tuple(map(float, w.groups())) for w in WINDOW.finditer(windows)]
    if not wins:
        return None
    x, y, w, h = max(wins, key=lambda r: r[2] * r[3])
    s = frame_w / float(rw)
    return [round((x - float(rx)) * s), round((y - float(ry)) * s), round(w * s), round(h * s)]


def main(argv):
    if len(argv) != 1:
        print(__doc__)
        return 2
    out = call("observe")
    if "error" in out or "value" not in out:
        print(f"frame_guard: no frame ({out})")
        return 1
    jpeg = base64.b64decode(out["value"]["jpeg"])
    if os.environ.get("FRAME_GUARD_OUT"):
        Path(os.environ["FRAME_GUARD_OUT"]).write_bytes(jpeg)
    with Image.open(BytesIO(jpeg)) as im:
        size = im.size
    rect = window_rect(Path(argv[0]).read_text(errors="replace"), size[0])
    if rect is None:
        print("frame_guard: the client logged no capture region with an on-screen window")
        return 1
    frac = lit_outside_rects(jpeg, [rect])
    if frac > MAX_LIT_OUTSIDE:
        print(
            f"frame_guard: frame {size[0]}x{size[1]} is {frac:.1%} lit outside the app window {rect}; refusing to continue"
        )
        return 1
    print(f"frame_guard: frame {size[0]}x{size[1]} shows only the app window {rect} ({frac:.1%} lit outside)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
