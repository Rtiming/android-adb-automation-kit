"""
Unified configuration loader for the classic (v0.1) automation modules.

Lookup order for the JSON config file:

1. ``ADBKIT_CLASSIC_CONFIG`` environment variable (explicit path);
2. ``config.json`` in the current working directory (the v0.1 layout, where the
   scripts were run from the repository root).

Missing keys fall back to environment variables and then to built-in defaults.
"""

import json
import os


def config_path() -> str:
    """Return the config file path that :func:`load_config` reads."""
    return os.environ.get("ADBKIT_CLASSIC_CONFIG") or os.path.join(os.getcwd(), "config.json")


def load_config():
    """Load configuration with sensible defaults."""
    defaults = {
        "device_serial": os.getenv("ADB_DEVICE_SERIAL", ""),
        "screen_width": int(os.getenv("SCREEN_WIDTH", "1200")),
        "screen_height": int(os.getenv("SCREEN_HEIGHT", "2670")),
        "screenshot_dir": os.getenv("SCREENSHOT_DIR", "./screenshots"),
        "default_ime": os.getenv("DEFAULT_IME", ""),
        "adb_keyboard_ime": os.getenv("ADB_KEYBOARD_IME", ""),
    }
    path = config_path()
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        defaults.update(cfg)
    return defaults


CONFIG = load_config()
