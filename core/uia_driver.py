import ctypes
import re
import time
import pyperclip
from pywinauto import Application, mouse
from pywinauto.keyboard import send_keys


class ComboOptionNotFoundError(ValueError):
    """The requested option was not present in an opened combo box."""

    def __init__(self, message: str, options: list[str] | None = None):
        super().__init__(message)
        self.options = tuple(dict.fromkeys(options or []))


class FocusError(RuntimeError):
    """Amuse could not be brought to the foreground, so input was withheld."""


class UIADriver:
    """Low-level Win32, UIA control lookup, and safe keyboard/clipboard input primitives."""

    def __init__(self, exe_path: str = "Amuse.exe", title_regex: str = ".*Amuse.*"):
        print("Connecting to Amuse process...")
        self.app = Application(backend="uia").connect(path=exe_path)
        self.window = self.app.window(title_re=title_regex, control_type="Window", visible_only=True)
        self.window.wait("visible ready", timeout=10)
        self._btn_cache: dict[str, object] = {}
        self.bring_to_front()
        print(f"Connected to UI: '{self.window.window_text()}'")

    # ------------------------------------------------------------------
    # Focus guard: every click / keystroke goes through _click, _click_el or _keys, which first make
    # sure Amuse (or one of its popups) is the active window and fully on screen. Otherwise input
    # could land in another application (e.g. '^a{BACKSPACE}' + typed prompt in someone's document).
    # ------------------------------------------------------------------
    FOCUS_TIMEOUT = 120   # seconds to keep trying to regain focus before giving up on the step

    def _amuse_has_focus(self) -> bool:
        user32 = ctypes.windll.user32
        fg = user32.GetForegroundWindow()
        if not fg:
            return False
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        return pid.value == self.app.process

    @staticmethod
    def _foreground_title() -> str:
        user32 = ctypes.windll.user32
        fg = user32.GetForegroundWindow()
        buf = ctypes.create_unicode_buffer(128)
        user32.GetWindowTextW(fg, buf, 128)
        return buf.value or "<unknown>"

    def _force_foreground(self, use_alt: bool = False):
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        hwnd = self.window.handle
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
        attached = bool(fg_tid and fg_tid != cur_tid and user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            if use_alt:  # a bare ALT tap lifts Windows' foreground-lock restriction
                user32.keybd_event(0x12, 0, 0, 0)
                user32.keybd_event(0x12, 0, 2, 0)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)

    def ensure_foreground(self):
        """Returns once Amuse is active and fully on screen; raises FocusError after FOCUS_TIMEOUT."""
        self.ensure_on_screen()
        if self._amuse_has_focus():
            return
        deadline, announced, attempt = time.time() + self.FOCUS_TIMEOUT, False, 0
        while True:
            self._force_foreground(use_alt=attempt >= 1)
            time.sleep(0.25)
            if self._amuse_has_focus():
                if announced:
                    print("    [Focus] Amuse is active again; continuing.")
                self.ensure_on_screen()
                return
            if not announced:
                print(f"    [Focus] Amuse is not the active window (active: '{self._foreground_title()}'). "
                      f"Withholding input until it is...")
                announced = True
            if time.time() > deadline:
                raise FocusError(f"Could not bring Amuse to the foreground within {self.FOCUS_TIMEOUT}s.")
            attempt += 1
            time.sleep(1.0)

    def _click(self, coords):
        self.ensure_foreground()
        r = self.window.rectangle()
        x, y = coords
        if not (r.left <= x <= r.right and r.top <= y <= r.bottom):
            raise FocusError(f"Click target ({x},{y}) is outside the Amuse window; refusing to click.")
        mouse.click(coords=coords)

    def _click_el(self, el):
        self.ensure_foreground()
        el.click_input()

    def _keys(self, seq, **kwargs):
        self.ensure_foreground()
        send_keys(seq, **kwargs)

    def restore_window_position(self):
        """Puts Amuse back where the user had it, if we moved it and the user hasn't moved it since."""
        orig, placed = getattr(self, "_user_rect", None), getattr(self, "_placed_by_us", None)
        if not orig or not placed:
            return
        r = self.window.rectangle()
        if (r.left, r.top, r.width(), r.height()) != placed:
            print("    [Window] Amuse was moved since the harness placed it; leaving it where it is.")
            return
        # SWP_NOZORDER | SWP_NOACTIVATE
        ctypes.windll.user32.SetWindowPos(self.window.handle, 0, *orig, 0x0004 | 0x0010)
        self._user_rect = self._placed_by_us = None
        print(f"    [Window] Restored Amuse to its original position ({orig[0]},{orig[1]}).")

    @staticmethod
    def escape_send_keys(text: str) -> str:
        """Escapes special pywinauto send_keys characters: + ^ % ~ ( ) { }"""
        return re.sub(r"([+^%~(){}])", r"{\1}", text)

    def bring_to_front(self):
        hwnd = self.window.handle
        if ctypes.windll.user32.IsIconic(hwnd):
            ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        self.ensure_on_screen()
        self._force_foreground()
        time.sleep(0.15)

    def ensure_on_screen(self) -> bool:
        """Moves (and if necessary shrinks) the Amuse window so it lies fully inside the work area of
        the monitor it mostly occupies. Mouse clicks, pixel sampling and the dropdown popups all
        break when part of the window is off the desktop. Returns True if it had to be moved."""
        user32 = ctypes.windll.user32
        hwnd = self.window.handle

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]

        user32.MonitorFromWindow.restype = ctypes.c_void_p
        user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFO)]

        r = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return False
        hmon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not hmon or not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return False
        wa = mi.rcWork

        w, h = r.right - r.left, r.bottom - r.top
        new_w, new_h = min(w, wa.right - wa.left), min(h, wa.bottom - wa.top)
        new_x = max(wa.left, min(r.left, wa.right - new_w))
        new_y = max(wa.top, min(r.top, wa.bottom - new_h))
        if (new_x, new_y, new_w, new_h) == (r.left, r.top, w, h):
            return False

        print(f"    [Window] Amuse was partly off-screen at ({r.left},{r.top},{w}x{h}); moving to ({new_x},{new_y},{new_w}x{new_h}).")
        if getattr(self, "_placed_by_us", None) is None:   # remember the user's own placement only once
            self._user_rect = (r.left, r.top, w, h)
        self._placed_by_us = (new_x, new_y, new_w, new_h)
        # SWP_NOZORDER | SWP_NOACTIVATE
        user32.SetWindowPos(hwnd, 0, new_x, new_y, new_w, new_h, 0x0004 | 0x0010)
        time.sleep(0.5)
        self._btn_cache.clear()
        return True

    def _refresh_button_cache(self):
        self._btn_cache.clear()
        try:
            for b in self.window.descendants(control_type="Button"):
                aid = (b.automation_id() or "").strip()
                name = (b.element_info.name or b.window_text() or "").strip()
                if aid in ("LoadButton", "UnloadButton"):
                    self._btn_cache[aid] = b
                elif name in ("Generate", "Cancel", "Load", "Unload"):
                    mapped = "LoadButton" if name == "Load" else ("UnloadButton" if name == "Unload" else name)
                    self._btn_cache.setdefault(mapped, b)
        except Exception:
            pass

    def _snapshot_buttons(self, force_refresh: bool = False) -> dict:
        required = ("LoadButton", "UnloadButton", "Generate", "Cancel")
        if force_refresh or not all(k in self._btn_cache for k in required):
            self._refresh_button_cache()

        states = {}
        try:
            for key, b in list(self._btn_cache.items()):
                states[key] = (b, b.is_enabled() and b.is_visible(), (b.window_text() or b.element_info.name or "").strip())
        except Exception:
            self._refresh_button_cache()
            for key, b in list(self._btn_cache.items()):
                try:
                    states[key] = (b, b.is_enabled() and b.is_visible(), (b.window_text() or b.element_info.name or "").strip())
                except Exception:
                    pass
        return states

    def _get_comboboxes_by_label(self, label_text: str, tolerance: int = 12) -> list:
        """Finds ComboBox controls horizontally aligned with an Edit, Text, or CheckBox control."""
        target = label_text.strip().lower()
        label_top = None

        for ctrl_type in ("Edit", "Text", "CheckBox"):
            for ctrl in self.window.descendants(control_type=ctrl_type):
                txt = (ctrl.window_text() or ctrl.element_info.name or "").strip().lower()
                if txt == target:
                    label_top = ctrl.rectangle().top
                    break
            if label_top is not None:
                break

        if label_top is None:
            return []

        combos = self.window.descendants(control_type="ComboBox")
        matched = [c for c in combos if abs(c.rectangle().top - label_top) <= tolerance]
        matched.sort(key=lambda c: c.rectangle().left)
        return matched

    @staticmethod
    def _visible_texts(ctrl) -> list[str]:
        """Returns non-glyph Text descendants of a control (skips FontAwesome icon characters)."""
        out = []
        try:
            for t in ctrl.descendants(control_type="Text"):
                txt = (t.window_text() or "").strip()
                if txt and ord(txt[0]) < 0xF000:
                    out.append(txt)
        except Exception:
            pass
        return out

    def _find_button_by_text(self, text: str, max_top: int | None = None, max_left: int | None = None):
        """Finds a Button whose Text children include `text` (optionally limited to a window-relative region)."""
        win_rect = self.window.rectangle()
        for b in self.window.descendants(control_type="Button"):
            try:
                r = b.rectangle()
                if max_top is not None and r.top - win_rect.top > max_top:
                    continue
                if max_left is not None and r.left - win_rect.left > max_left:
                    continue
                if text in self._visible_texts(b):
                    return b
            except Exception:
                continue
        return None

    def _invoke_or_click(self, ctrl):
        try:
            ctrl.invoke()
        except Exception:
            self._click_el(ctrl)

    @staticmethod
    def _count_bright_pixels(left: int, top: int, right: int, bottom: int,
                             threshold: int = 110, step: int = 2) -> int | None:
        """Samples screen pixels in a rectangle and counts those brighter than `threshold` (0-255 luma).
        Used to detect UI state that is not exposed via UIA. Returns None if the screen can't be read."""
        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        gdi32.GetPixel.restype = ctypes.c_uint32
        hdc = user32.GetDC(0)
        if not hdc:
            return None
        try:
            bright, valid = 0, 0
            for x in range(left, right, step):
                for y in range(top, bottom, step):
                    c = gdi32.GetPixel(hdc, x, y)
                    if c == 0xFFFFFFFF:  # CLR_INVALID
                        continue
                    valid += 1
                    if ((c & 0xFF) + ((c >> 8) & 0xFF) + ((c >> 16) & 0xFF)) / 3 > threshold:
                        bright += 1
            return bright if valid else None
        finally:
            user32.ReleaseDC(0, hdc)

    def _get_checkbox_by_name(self, target_name: str):
        target = target_name.strip().lower()
        for cb in self.window.descendants(control_type="CheckBox"):
            name = (cb.element_info.name or cb.window_text() or "").strip().lower()
            if name == target:
                return cb
        raise RuntimeError(f"Unable to locate CheckBox '{target_name}' in Amuse UI.")

    def _close_combo(self, combo):
        try:
            if combo.iface_expand_collapse.CurrentExpandCollapseState == 1:
                self._keys("{ESC}")
                time.sleep(0.3)
        except Exception:
            self._keys("{ESC}")
            time.sleep(0.3)

    def _select_combo_item_by_text(self, combo, target_text: str, label_for_log: str) -> bool:
        """Opens a generic WPF ComboBox, matches a ListItem containing target_text, and selects it."""
        norm_target = re.sub(r"[^a-z0-9]+", "", target_text.lower())

        current_texts = [
            t.window_text().strip() for t in combo.descendants(control_type="Text")
            if t.window_text().strip() and ord(t.window_text().strip()[0]) < 0xF000
        ]
        if current_texts:
            cur_clean = re.sub(r"\([^)]*\)", "", " ".join(current_texts))
            primary_cur = re.sub(r"[^a-z0-9]+", "", cur_clean.lower())
            if norm_target == primary_cur or (
                label_for_log != "MemoryMode"
                and any(norm_target in re.sub(r"[^a-z0-9]+", "", ct.lower()) for ct in current_texts)
            ):
                print(f"    [{label_for_log}] Already set to '{' '.join(current_texts)}'.")
                return False
                
        try:
            if combo.iface_expand_collapse.CurrentExpandCollapseState == 0:
                self._click_el(combo)
        except Exception:
            self._click_el(combo)
        time.sleep(0.5)

        matched_li = None
        matched_label = ""
        discovered = []

        for li in self.window.descendants(control_type="ListItem"):
            r = li.rectangle()
            if r.width() <= 0 or r.height() <= 0:
                continue
            texts = [
                t.window_text().strip() for t in li.descendants(control_type="Text")
                if t.window_text().strip() and ord(t.window_text().strip()[0]) < 0xF000
            ]
            if not texts:
                wtxt = (li.window_text() or "").strip()
                if wtxt and not wtxt.startswith(("Amuse.", "System.")):
                    texts = [wtxt]
            if not texts:
                continue

            combined = " ".join(texts)
            discovered.append(combined)
            norm_item = re.sub(r"[^a-z0-9]+", "", combined.lower())
            clean_item = re.sub(r"\([^)]*\)", "", combined)
            primary_item = re.sub(r"[^a-z0-9]+", "", clean_item.lower())

            is_match = (
                (norm_target == primary_item)
                if label_for_log == "MemoryMode"
                else (norm_target in norm_item or any(norm_target == re.sub(r"[^a-z0-9]+", "", t.lower()) for t in texts))
            )
            if is_match:
                matched_li = li
                matched_label = combined
                break

        if matched_li is None:
            self._close_combo(combo)
            raise ComboOptionNotFoundError(
                f"[{label_for_log}] Option '{target_text}' not found. Discovered items: {discovered}",
                options=discovered,
            )

        for action in (
            lambda: matched_li.iface_scroll_item.ScrollIntoView(),
            lambda: matched_li.select(),
        ):
            try:
                action()
                time.sleep(0.2)
            except Exception:
                pass

        try:
            if combo.iface_expand_collapse.CurrentExpandCollapseState == 1:
                if matched_li.is_visible():
                    self._click_el(matched_li)
                else:
                    self._keys("{ENTER}")
                time.sleep(0.3)
        except Exception:
            if matched_li.is_visible():
                self._click_el(matched_li)
                time.sleep(0.3)

        print(f"    [{label_for_log}] Selected '{matched_label}'.")
        return True

    @staticmethod
    def _safe_copy(text: str, retries: int = 15, delay: float = 0.1):
        for attempt in range(retries):
            try:
                pyperclip.copy(text)
                return
            except pyperclip.PyperclipWindowsException:
                if attempt == retries - 1:
                    raise
                time.sleep(delay)

    @staticmethod
    def _safe_paste_backup() -> str | None:
        try:
            return pyperclip.paste()
        except Exception:
            return None

    def _type_direct(self, click_x: int, click_y: int, text: str):
        self._click((click_x, click_y))
        time.sleep(0.15)
        self._keys("^a{BACKSPACE}")
        time.sleep(0.1)
        self._keys(self.escape_send_keys(text) + "{ENTER}{TAB}", with_spaces=True)
        time.sleep(0.2)

    def _inject_clipboard_field(self, click_x: int, click_y: int, text: str):
        prev_clip = self._safe_paste_backup()
        try:
            self._click((click_x, click_y))
            time.sleep(0.15)
            self._safe_copy(text)
            time.sleep(0.1)
            self._keys("^a{BACKSPACE}")
            time.sleep(0.1)
            self._keys("^v")
            time.sleep(0.2)
        finally:
            if prev_clip is not None:
                try:
                    self._safe_copy(prev_clip, retries=3, delay=0.05)
                except Exception:
                    pass