import re
import time
from pywinauto import mouse

from core.uia_driver import ComboOptionNotFoundError


class SettingsHandlerMixin:
    # ------------------------------------------------------------------
    # Amuse v4 layout constants (in pixels at 100% scaling), measured relative to the
    # live 'Generate' button and the 'Options' TabItem. The left panel is a vertical
    # stack whose bottom block (Presets/Resolution, Seed/Sampler, Steps, Guidance,
    # Cancel/Generate) has a fixed height, while the Prompt / Negative Prompt boxes
    # stretch to fill the space between the tab strip and that block. The Generate
    # button moves when the history strip appears under the left panel after the
    # first generation, and the tab strip moves when the 'Upscaler' row is shown,
    # so all points are recomputed live before each use.
    # ------------------------------------------------------------------
    _GEN_REF_HEIGHT = 30          # Generate button height at 100% scaling
    _RES_ROW_DY = -139            # Presets/Resolution row center relative to Generate.top
    _RES_TOGGLE_DX = -13          # Manual-resolution toggle relative to Generate.right
    _WIDTH_DX = -147              # Manual 'Width' field relative to Generate.right
    _HEIGHT_DX = -67              # Manual 'Height' field relative to Generate.right
    _PROMPT_AREA_BOTTOM_DY = -165 # Bottom of the stretching prompt area relative to Generate.top
    _POS_PROMPT_FRAC = 0.27       # Positive prompt box center (fraction of prompt area)
    _NEG_PROMPT_FRAC = 0.75       # Negative prompt box center (fraction of prompt area)
    # 'Height' label above the manual Height field; it is blank in preset mode.
    _HEIGHT_LABEL_BOX = (-37, -24, 1, -12)  # (dx0, dy0, dx1, dy1) relative to the Height field point
    _HEIGHT_LABEL_MIN_BRIGHT = 6

    TEXT_TO_IMAGE_VIEW_CLASS = "TextToImageView"

    # ------------------------------------------------------------------
    # Navigation (Amuse v4 starts on a Home screen)
    # ------------------------------------------------------------------
    def _t2i_view_exists(self) -> bool:
        try:
            return self.window.child_window(
                class_name=self.TEXT_TO_IMAGE_VIEW_CLASS, control_type="Custom"
            ).exists(timeout=0)
        except Exception:
            return False

    def ensure_text_to_image_view(self, timeout: float = 10.0):
        """Navigates Amuse v4 to Image > 'Text ➔ Image' if another page (e.g. Home) is showing."""
        if self._t2i_view_exists():
            return
        print("    [Nav] Switching Amuse to 'Image > Text -> Image' view...")
        self.bring_to_front()

        image_tab = self._find_button_by_text("Image", max_top=40)
        if image_tab is not None:
            self._invoke_or_click(image_tab)
            time.sleep(1.0)

        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._t2i_view_exists():
                break
            t2i_btn = self._find_button_by_text("Text ➔ Image")
            if t2i_btn is not None:
                self._invoke_or_click(t2i_btn)
            time.sleep(1.0)

        if not self._t2i_view_exists():
            raise RuntimeError("Unable to navigate Amuse to the 'Text -> Image' view.")
        self._btn_cache.clear()
        time.sleep(0.5)

    def _get_options_tab(self):
        """Locates the 'Options' TabItem dynamically via UIA."""
        for t in self.window.descendants(control_type="TabItem"):
            texts = [txt.window_text().strip() for txt in t.descendants(control_type="Text") if txt.window_text().strip()]
            if "option" in " ".join(texts).lower():
                return t
        return None

    def ensure_options_tab(self):
        """Makes sure the Text ➔ Image view is active and its 'Options' tab is selected."""
        self.ensure_text_to_image_view()
        t = self._get_options_tab()
        if t is not None and not t.is_selected():
            try:
                t.select()
            except Exception:
                self._click_el(t)
            time.sleep(0.25)

    def _get_model_combo(self):
        matched = self._get_comboboxes_by_label("Model")
        if matched:
            return matched[0]
        combos = self.window.descendants(control_type="ComboBox")
        if len(combos) >= 2:
            return combos[1]
        raise RuntimeError("Unable to locate Model ComboBox in Amuse UI.")

    def configure_memory_mode(self, memory_mode: str | None) -> bool:
        """Sets the Memory dropdown (v4: Auto / Balanced / Low / Medium / High)."""
        if not memory_mode:
            return False
        self.bring_to_front()
        self.ensure_options_tab()
        mem_combos = self._get_comboboxes_by_label("Memory")
        if not mem_combos:
            print("    [Warning] No ComboBox found next to 'Memory' label. Skipping MemoryMode.")
            return False
        target_combo = mem_combos[1] if len(mem_combos) >= 2 else mem_combos[0]
        try:
            return self._select_combo_item_by_text(target_combo, memory_mode, "MemoryMode")
        except ComboOptionNotFoundError as exc:
            if memory_mode.strip().casefold() != "auto":
                raise  # Do not silently override an explicit memory preference.
            # Some models offer only memory-size/quantization presets. Match complete
            # labels so unrelated list items (such as generation history) are ignored.
            choices = []
            for label in exc.options:
                size = re.fullmatch(
                    r"(\d+(?:[.,]\d+)?)\s*GB(?:\s+Q[0-9][A-Z0-9_]*)?(?:\s*\([^)]*\))?",
                    label.strip(),
                    flags=re.IGNORECASE,
                )
                if size:
                    choices.append((float(size.group(1).replace(",", ".")), label))
            if choices:
                _, fallback = min(choices, key=lambda choice: choice[0])
                try:
                    changed = self._select_combo_item_by_text(target_combo, fallback, "MemoryMode")
                except ComboOptionNotFoundError:
                    print(f"    [Warning] [MemoryMode] 'Auto' and '{fallback}' unavailable; keeping Amuse's current setting.")
                    return False
                print(f"    [Warning] [MemoryMode] 'Auto' unavailable; using '{fallback}'.")
                return changed
            print("    [Warning] [MemoryMode] 'Auto' unavailable; keeping Amuse's current setting.")
            return False

    def configure_upscaler(self, upscaler_name: str | None) -> bool:
        """Checks/unchecks the 'Upscale' CheckBox and selects the requested Upscaler model.
        In v4 the 'Upscaler' row only exists while 'Upscale' is checked."""
        self.bring_to_front()
        self.ensure_options_tab()
        upscale_cb = self._get_checkbox_by_name("Upscale")
        try:
            is_checked = (upscale_cb.get_toggle_state() == 1)
        except Exception:
            is_checked = False

        changed = False
        if not upscaler_name:
            if is_checked:
                self._click_el(upscale_cb)
                time.sleep(0.3)
                print("    [Upscale] Unchecked 'Upscale' checkbox.")
                changed = True
            return changed

        if not is_checked:
            self._click_el(upscale_cb)
            time.sleep(0.5)
            print("    [Upscale] Checked 'Upscale' checkbox.")
            changed = True

        upscaler_combos = []
        for _ in range(6):  # the row is inserted asynchronously after checking 'Upscale'
            upscaler_combos = self._get_comboboxes_by_label("Upscaler")
            if upscaler_combos:
                break
            time.sleep(0.25)

        if not upscaler_combos:
            raise RuntimeError("Checked 'Upscale', but 'Upscaler' ComboBox did not appear in UIA tree.")

        try:
            if self._select_combo_item_by_text(upscaler_combos[-1], upscaler_name, "Upscaler"):
                changed = True
        except ComboOptionNotFoundError:
            # Do not leave Amuse using its currently selected upscaler.
            upscale_cb = self._get_checkbox_by_name("Upscale")
            if upscale_cb.get_toggle_state() != 0:
                self._click_el(upscale_cb)
                for _ in range(6):
                    time.sleep(0.15)
                    if self._get_checkbox_by_name("Upscale").get_toggle_state() == 0:
                        break
                else:
                    raise RuntimeError(
                        f"[Upscaler] Option '{upscaler_name}' not found and Upscale could not be disabled."
                    ) from None
                changed = True
            print(f"    [Warning] [Upscaler] Option '{upscaler_name}' not found. Continuing without upscaling.")
        return changed

    # ------------------------------------------------------------------
    # Layout anchoring
    # ------------------------------------------------------------------
    def _abs_coords(self, offset: tuple[int, int]) -> tuple[int, int]:
        """Converts window-relative (x, y) offset from config.ini to absolute screen coordinates."""
        win_rect = self.window.rectangle()
        return win_rect.left + offset[0], win_rect.top + offset[1]

    def _anchored_points(self) -> dict | None:
        """Computes absolute click targets from the live Generate button and Options tab.
        Returns None if the anchors can't be found or the geometry looks implausible."""
        try:
            gen = self._snapshot_buttons(force_refresh=True).get("Generate", (None,))[0]
            tab = self._get_options_tab()
            if gen is None or tab is None:
                return None
            g = gen.rectangle()
            t = tab.rectangle()
        except Exception:
            return None

        if g.height() <= 0 or g.width() <= 0:
            return None
        s = g.height() / self._GEN_REF_HEIGHT

        area_top = t.bottom
        area_bottom = g.top + int(self._PROMPT_AREA_BOTTOM_DY * s)
        area_h = area_bottom - area_top
        if area_h < int(120 * s):
            return None

        prompt_x = (t.left + g.right) // 2
        res_y = g.top + int(self._RES_ROW_DY * s)
        return {
            "scale": s,
            "res_toggle": (g.right + int(self._RES_TOGGLE_DX * s), res_y),
            "width": (g.right + int(self._WIDTH_DX * s), res_y),
            "height": (g.right + int(self._HEIGHT_DX * s), res_y),
            "pos_prompt": (prompt_x, area_top + int(area_h * self._POS_PROMPT_FRAC)),
            "neg_prompt": (prompt_x, area_top + int(area_h * self._NEG_PROMPT_FRAC)),
        }

    def _resolve_point(self, key: str, fallback_offset: tuple[int, int]) -> tuple[int, int, float]:
        """Returns (x, y, scale) for a UI target: anchored if possible, else the config.ini offset."""
        if not getattr(self, "use_fixed_coordinates", False):
            pts = self._anchored_points()
            if pts is not None:
                x, y = pts[key]
                return x, y, pts["scale"]
            print(f"    [Layout] Anchors unavailable; using config.ini fallback for '{key}'.")
        x, y = self._abs_coords(fallback_offset)
        return x, y, 1.0

    def _is_manual_res_mode(self, height_x: int, height_y: int, scale: float) -> bool | None:
        """Detects whether the manual Width/Height fields are shown by checking for the 'Height'
        label text above the Height field (blank in preset mode). None = can't tell."""
        dx0, dy0, dx1, dy1 = (int(v * scale) for v in self._HEIGHT_LABEL_BOX)
        bright = self._count_bright_pixels(height_x + dx0, height_y + dy0, height_x + dx1, height_y + dy1)
        if bright is None:
            return None
        return bright >= self._HEIGHT_LABEL_MIN_BRIGHT

    def set_resolution(self, cfg, width: str | None = None, height: str | None = None):
        target_w = width or cfg.res_width
        target_h = height or cfg.res_height
        if not (target_w and target_h):
            return

        print(f"    [Config] Setting Resolution to {target_w} x {target_h}...")
        self.bring_to_front()
        self.ensure_options_tab()

        toggle_x, toggle_y, s = self._resolve_point("res_toggle", cfg.res_toggle_offset)
        width_x, width_y, _ = self._resolve_point("width", cfg.width_offset)
        height_x, height_y, _ = self._resolve_point("height", cfg.height_offset)

        # Move the cursor away so it doesn't cover the label region being sampled.
        mouse.move(coords=(toggle_x, toggle_y + int(60 * s)))
        time.sleep(0.1)
        manual = self._is_manual_res_mode(height_x, height_y, s)
        if manual is None:
            manual = self.manual_res_toggled

        if not manual:
            self._click((toggle_x, toggle_y))
            time.sleep(0.45)
            mouse.move(coords=(toggle_x, toggle_y + int(60 * s)))
            time.sleep(0.1)
            if self._is_manual_res_mode(height_x, height_y, s) is False:
                raise RuntimeError("Manual resolution toggle did not reveal Width/Height fields.")
            print("    [Resolution] Switched to manual Width/Height mode.")
        self.manual_res_toggled = True

        self._type_direct(width_x, width_y, str(target_w))
        self._type_direct(height_x, height_y, str(target_h))
        print("    [Resolution] Manual dimensions typed.")

    # ------------------------------------------------------------------
    # Steps / Guidance / Seed (bottom block of the Options tab, all anchored to Generate)
    # Sliders respond to the keyboard: Home = minimum, Right = +1 step.
    #   Steps    1..100,   +1 per press
    #   Guidance 1.0..20.0, +0.1 per press
    # Seed is a text box: typing a number + Tab fixes the seed; the shuffle button next to it
    # returns to 'Random'.
    # ------------------------------------------------------------------
    _STEPS_SLIDER_DY = -60
    _GUIDANCE_SLIDER_DY = -23
    _SEED_ROW_DY = -97
    _SEED_FIELD_DX = -299     # relative to Generate.right
    _SEED_SHUFFLE_DX = -196   # relative to Generate.right

    def _bottom_block_point(self, kind: str) -> tuple[int, int] | None:
        try:
            gen = self._snapshot_buttons(force_refresh=True).get("Generate", (None,))[0]
            g = gen.rectangle() if gen is not None else None
        except Exception:
            g = None
        if g is None or g.height() <= 0:
            return None
        s = g.height() / self._GEN_REF_HEIGHT
        if kind == "steps":
            return (g.left + g.right) // 2, g.top + int(self._STEPS_SLIDER_DY * s)
        if kind == "guidance":
            return (g.left + g.right) // 2, g.top + int(self._GUIDANCE_SLIDER_DY * s)
        if kind == "seed":
            return g.right + int(self._SEED_FIELD_DX * s), g.top + int(self._SEED_ROW_DY * s)
        if kind == "seed_shuffle":
            return g.right + int(self._SEED_SHUFFLE_DX * s), g.top + int(self._SEED_ROW_DY * s)
        return None

    def _set_slider(self, kind: str, presses: int, label: str, shown: str) -> bool:
        self.bring_to_front()
        self.ensure_options_tab()
        pt = self._bottom_block_point(kind)
        if pt is None:
            print(f"    [Warning] Can't locate the {label} slider; leaving it unchanged.")
            return False
        self._click(pt)           # focuses the slider (may nudge it; Home resets)
        time.sleep(0.2)
        self._keys("{HOME}", pause=0.05)
        if presses > 0:
            self._keys("{RIGHT %d}" % presses, pause=0.01)
        time.sleep(0.2)
        print(f"    [Config] {label} set to {shown}.")
        return True

    def set_steps(self, steps: int) -> bool:
        steps = max(1, min(100, int(steps)))
        return self._set_slider("steps", steps - 1, "Steps", str(steps))

    def set_guidance(self, guidance: float) -> bool:
        guidance = round(max(1.0, min(20.0, float(guidance))), 1)
        return self._set_slider("guidance", int(round((guidance - 1.0) * 10)), "Guidance", f"{guidance:.1f}")

    def set_seed(self, seed: int | None) -> bool:
        """seed=None selects 'Random' (via the shuffle button); an int fixes the seed."""
        self.bring_to_front()
        self.ensure_options_tab()
        if seed is None:
            pt = self._bottom_block_point("seed_shuffle")
            if pt is None:
                print("    [Warning] Can't locate the Seed controls; leaving seed unchanged.")
                return False
            self._click(pt)
            time.sleep(0.3)
            print("    [Config] Seed set to Random.")
            return True
        pt = self._bottom_block_point("seed")
        if pt is None:
            print("    [Warning] Can't locate the Seed controls; leaving seed unchanged.")
            return False
        self._click(pt)
        time.sleep(0.2)
        self._keys("^a{BACKSPACE}", pause=0.05)
        self._keys(str(int(seed)) + "{TAB}", pause=0.02)
        time.sleep(0.3)
        print(f"    [Config] Seed fixed to {seed}.")
        return True

    def apply_model_settings(self, steps: int | None = None, guidance: float | None = None):
        """Per-model overrides. Amuse resets Steps/Guidance to the model's own defaults when a model
        is selected, so models without overrides keep their defaults."""
        if steps is not None:
            self.set_steps(steps)
        if guidance is not None:
            self.set_guidance(guidance)

    def inject_negative_prompt(self, negative_prompt: str, neg_offset: tuple):
        if not negative_prompt:
            return
        self.bring_to_front()
        self.ensure_options_tab()
        tx, ty, _ = self._resolve_point("neg_prompt", neg_offset)
        self._inject_clipboard_field(tx, ty, negative_prompt)
        print(f"    [Config] Negative prompt injected at ({tx},{ty}).")

    def inject_positive_prompt(self, prompt: str, pos_offset: tuple):
        self.bring_to_front()
        self.ensure_options_tab()
        tx, ty, _ = self._resolve_point("pos_prompt", pos_offset)
        self._inject_clipboard_field(tx, ty, prompt)
