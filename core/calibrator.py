import configparser
import ctypes
from pathlib import Path
from core.amuse_automator import AmuseAutomator
from core.config_manager import ConfigManager


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def get_cursor() -> tuple[int, int]:
    pt = POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def calibrate_coordinates():
    automator = AmuseAutomator()
    print("\n=== INTERACTIVE COORDINATE CALIBRATOR ===")
    print("NOTE: These coordinates are only a FALLBACK. AutoRun normally anchors clicks to the live")
    print("Generate button / Options tab, which adapts to window size and the v4 history strip.")
    print("Fallback coordinates are only valid for the exact window size and layout used now.")
    print("Keep Amuse open with a model loaded in Combobox (preset) resolution mode.")
    print("For each step, hover your mouse over the target in Amuse and press ENTER in this terminal.\n")

    targets = [
        ("ResToggleOffset", "1/5: Hover over the Calculator / Manual Resolution toggle button next to Resolution dropdown"),
        ("WidthOffset",     "2/5: (Click the toggle manually now if needed) Hover inside the manual 'Width' input box"),
        ("HeightOffset",    "3/5: Hover inside the manual 'Height' input box"),
        ("PosPromptOffset", "4/5: Hover inside the 'Positive Prompt' text area"),
        ("NegPromptOffset", "5/5: Hover inside the 'Negative Prompt' text area"),
    ]

    recorded = {}
    for key, instruction in targets:
        input(f"{instruction} -> Press ENTER to record...")
        cx, cy = get_cursor()
        win_rect = automator.window.rectangle()
        rel_x, rel_y = cx - win_rect.left, cy - win_rect.top
        recorded[key] = f"{rel_x}, {rel_y}"
        print(f"   Recorded {key} = {rel_x}, {rel_y}\n")

    config = configparser.ConfigParser()
    config.optionxform = str
    config_path = Path(ConfigManager.CONFIG_FILE)
    if config_path.exists():
        config.read(config_path, encoding="utf-8")
    if not config.has_section("Coordinates"):
        config.add_section("Coordinates")
    for k, v in recorded.items():
        config.set("Coordinates", k, v)
    with open(config_path, "w", encoding="utf-8") as f:
        config.write(f)
    print(f"Saved exact coordinates to '{config_path}'. You can now run `uv run AutoRun.py`.")


if __name__ == "__main__":
    calibrate_coordinates()