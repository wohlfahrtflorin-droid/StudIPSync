"""Entry point for the StudIPSync desktop application."""

import ctypes
import sys


def _enable_high_dpi():
    """Enable Per-Monitor V2 DPI awareness before Tk initializes."""
    if sys.platform != "win32":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


_enable_high_dpi()

from studipsync.app import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
