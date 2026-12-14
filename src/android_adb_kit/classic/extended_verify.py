#!/usr/bin/env python3
"""
Extended Precision Verification — 25 Key Points

Covers full-screen grid + boundaries to comprehensively validate
1:1 ADB tap mapping.
"""

import subprocess
import time
import os

from .config_loader import CONFIG

DEVICE = CONFIG.get("device_serial", "")
W = CONFIG.get("screen_width", 1200)
H = CONFIG.get("screen_height", 2670)
DIR = os.path.join(CONFIG.get("screenshot_dir", "./screenshots"), "calibration_shots")


def _serial_flag() -> str:
    return f"-s {DEVICE} " if DEVICE else ""


def adb(cmd):
    subprocess.run(f"adb {_serial_flag()}{cmd}", shell=True, capture_output=True)


def verify(x, y, name):
    path = os.path.join(DIR, f"ext_{name}_{x}_{y}.png")
    sf = _serial_flag()
    proc = subprocess.Popen(f"sleep 0.4 && adb {sf}exec-out screencap -p > {path}", shell=True)
    adb(f"shell input swipe {x} {y} {x} {y} 1500")
    proc.wait()
    return path


# 25 verification points: full grid + boundaries
def build_points(w=W, h=H):
    """Return the (name, x, y) verification points for a w x h screen."""
    return [
        # Corners
        ("corner_tl", 0, 0),
        ("corner_tr", w - 1, 0),
        ("corner_bl", 0, h - 1),
        ("corner_br", w - 1, h - 1),
        # Edge midpoints
        ("edge_top", w // 2, 0),
        ("edge_bottom", w // 2, h - 1),
        ("edge_left", 0, h // 2),
        ("edge_right", w - 1, h // 2),
        # Center
        ("center", w // 2, h // 2),
        # 3x3 grid centers (upper)
        ("grid_1", w // 6, h // 7),
        ("grid_2", w // 2, h // 7),
        ("grid_3", w * 5 // 6, h // 7),
        ("grid_4", w // 6, h * 3 // 7),
        ("grid_5", w // 2, h * 3 // 7),
        ("grid_6", w * 5 // 6, h * 3 // 7),
        ("grid_7", w // 6, h * 5 // 7),
        ("grid_8", w // 2, h * 5 // 7),
        ("grid_9", w * 5 // 6, h * 5 // 7),
        # Lower region (common keyboard area)
        ("lower_1", w // 6, h * 6 // 7),
        ("lower_2", w // 2, h * 6 // 7),
        ("lower_3", w * 5 // 6, h * 6 // 7),
        # Near bottom nav
        ("near_nav", w // 2, h - 70),
    ]


def main():
    points = build_points()
    os.makedirs(DIR, exist_ok=True)
    print(f"[*] Extended verification: {len(points)} points")
    print("="*60)

    for i, (name, x, y) in enumerate(points, 1):
        print(f"[{i:2d}/{len(points)}] {name:12s} ({x:4d}, {y:4d}) ...", end="", flush=True)
        verify(x, y, name)
        print(" done")
        time.sleep(0.3)

    print("="*60)
    print(f"[+] Complete. All screenshots saved to: {DIR}")
    print("[*] Check the status-bar X, Y values in each screenshot.")


if __name__ == "__main__":
    main()
