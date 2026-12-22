"""Grab the desktop or the active window as a small JPEG for the vision model.

Windows-only and dependency-light: Pillow's ``ImageGrab`` plus a few ``user32``
calls.  Images are downscaled before encoding so the vision request stays cheap
(~1k tokens instead of tens of thousands) while UI text stays readable.
"""
from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageGrab

log = logging.getLogger("vision.capture")

ROOT = Path(__file__).resolve().parent.parent.parent
SHOT_DIR = ROOT / "logs" / "screen"

MAX_WIDTH = 1600
JPEG_QUALITY = 82


@dataclass(frozen=True)
class Shot:
    """One captured frame."""

    jpeg: bytes
    width: int
    height: int
    scope: str          # "full" | "window"
    title: str          # title of the active window ("" if unknown)
    source_width: int   # size before downscaling
    source_height: int

    @property
    def data_url(self) -> str:
        import base64

        return "data:image/jpeg;base64," + base64.b64encode(self.jpeg).decode("ascii")


# --------------------------------------------------------------------------- #
# DPI / window helpers
# --------------------------------------------------------------------------- #
_dpi_ready = False


def _make_dpi_aware() -> None:
    """Screenshot coordinates must match physical pixels on scaled monitors."""
    global _dpi_ready
    if _dpi_ready:
        return
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2 (Windows 8.1+)
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    _dpi_ready = True


def _virtual_screen() -> tuple[int, int, int, int]:
    user32 = ctypes.windll.user32
    left = user32.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
    top = user32.GetSystemMetrics(77)    # SM_YVIRTUALSCREEN
    width = user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
    height = user32.GetSystemMetrics(79)  # SM_CYVIRTUALSCREEN
    return left, top, width, height


def active_window() -> tuple[str, tuple[int, int, int, int] | None]:
    """Return ``(title, (left, top, right, bottom))`` of the foreground window."""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "", None
        length = user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value.strip()

        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return title, None
        box = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        if box[2] - box[0] < 40 or box[3] - box[1] < 40:
            return title, None  # minimized / degenerate window
        return title, box
    except Exception:  # pragma: no cover - best effort
        log.debug("active window detection failed", exc_info=True)
        return "", None


# --------------------------------------------------------------------------- #
# capture
# --------------------------------------------------------------------------- #
def _encode(image: Image.Image, max_width: int, quality: int) -> tuple[Image.Image, bytes]:
    if max_width > 0 and image.width > max_width:
        ratio = max_width / float(image.width)
        image = image.resize((max_width, max(1, int(image.height * ratio))), Image.LANCZOS)
    import io

    buf = io.BytesIO()
    image.convert("RGB").save(buf, "JPEG", quality=int(quality), optimize=True)
    return image, buf.getvalue()


def grab(
    scope: str = "full",
    max_width: int = MAX_WIDTH,
    quality: int = JPEG_QUALITY,
) -> Shot:
    """Capture the screen (``full``) or the active window (``window``)."""
    _make_dpi_aware()
    scope = "window" if str(scope).lower().startswith("window") else "full"
    title, box = active_window()

    image: Image.Image
    if scope == "window" and box is not None:
        left, top, width, height = _virtual_screen()
        right, bottom = left + width, top + height
        x0, y0 = max(box[0], left), max(box[1], top)
        x1, y1 = min(box[2], right), min(box[3], bottom)
        if x1 - x0 >= 40 and y1 - y0 >= 40:
            try:
                image = ImageGrab.grab(bbox=(x0, y0, x1, y1), all_screens=True)
            except Exception:
                log.warning("window capture failed, falling back to full screen", exc_info=True)
                image = ImageGrab.grab(all_screens=True)
        else:
            image = ImageGrab.grab(all_screens=True)
    else:
        image = ImageGrab.grab(all_screens=True)

    source_width, source_height = image.size
    scaled, jpeg = _encode(image, max_width, quality)
    shot = Shot(
        jpeg=jpeg,
        width=scaled.width,
        height=scaled.height,
        scope=scope,
        title=title,
        source_width=source_width,
        source_height=source_height,
    )
    log.info(
        "screen captured: scope=%s %dx%d (source %dx%d, %d KB) window=%r",
        scope,
        shot.width,
        shot.height,
        shot.source_width,
        shot.source_height,
        max(1, len(jpeg) // 1024),
        shot.title[:60],
    )
    return shot


def save_debug(shot: Shot, keep: int = 20) -> Path:
    """Store the last frames under ``logs/screen`` (newest ``keep`` are kept)."""
    try:
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        path = SHOT_DIR / (time.strftime("%Y%m%d-%H%M%S") + ".jpg")
        path.write_bytes(shot.jpeg)
        old = sorted(SHOT_DIR.glob("*.jpg"))
        for extra in old[:-keep] if keep > 0 else []:
            try:
                extra.unlink()
            except OSError:
                pass
        return path
    except OSError:
        log.debug("cannot store debug screenshot", exc_info=True)
        return SHOT_DIR / "last.jpg"


def grab_rect(
    rect: tuple[int, int, int, int],
    *,
    title: str = "",
    max_width: int = MAX_WIDTH,
    quality: int = JPEG_QUALITY,
) -> Shot:
    """Capture a specific screen region (e.g. a visible chat window).

    ``rect`` is (left, top, right, bottom) in physical desktop pixels. It is
    clipped to the virtual desktop; a region smaller than 40x40 px is rejected
    with ``ValueError``. No active-window assumptions are made, so background
    windows can be observed without stealing focus.
    """
    _make_dpi_aware()
    left, top, width, height = _virtual_screen()
    right, bottom = left + width, top + height
    try:
        x0, y0, x1, y1 = (int(value) for value in rect)
    except (TypeError, ValueError) as exc:
        raise ValueError("некорректный прямоугольник окна") from exc
    x0, y0 = max(x0, left), max(y0, top)
    x1, y1 = min(x1, right), min(y1, bottom)
    if x1 - x0 < 40 or y1 - y0 < 40:
        raise ValueError("окно находится вне видимого экрана или слишком маленькое")
    image = ImageGrab.grab(bbox=(x0, y0, x1, y1), all_screens=True)
    source_width, source_height = image.size
    scaled, jpeg = _encode(image, max_width, quality)
    shot = Shot(
        jpeg=jpeg,
        width=scaled.width,
        height=scaled.height,
        scope="window",
        title=str(title or ""),
        source_width=source_width,
        source_height=source_height,
    )
    log.info(
        "screen captured: region=(%d,%d)-(%d,%d) -> %dx%d (source %dx%d, %d KB) window=%r",
        x0, y0, x1, y1, shot.width, shot.height, source_width, source_height,
        max(1, len(jpeg) // 1024), shot.title[:60],
    )
    return shot
