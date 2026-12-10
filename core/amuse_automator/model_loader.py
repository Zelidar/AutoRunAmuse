import time


class ModelLoaderMixin:
    @staticmethod
    def _expand_combo(combo):
        """Opens a ComboBox via UIA (independent of mouse position); falls back to a click."""
        try:
            if combo.iface_expand_collapse.CurrentExpandCollapseState == 0:
                combo.iface_expand_collapse.Expand()
        except Exception:
            self._click_el(combo)

    def _open_and_scrape_models(self, retries: int = 3):
        self.bring_to_front()
        self.ensure_options_tab()
        model_combo = self._get_model_combo()

        for attempt in range(1, retries + 1):
            self._expand_combo(model_combo)
            time.sleep(0.8)

            entries = []
            seen = set()
            for li in self.window.descendants(control_type="ListItem"):
                if li.window_text() != "Amuse.App.Common.DiffusionModel":
                    continue
                texts = [t.window_text().strip() for t in li.descendants(control_type="Text") if t.window_text().strip()]
                clean_texts = [t for t in texts if ord(t[0]) < 0xF000]
                if not clean_texts:
                    continue

                item_name = clean_texts[0]
                item_arch = clean_texts[1] if len(clean_texts) > 1 else ""
                item_backend = clean_texts[2] if len(clean_texts) > 2 else ""

                key = (item_name.lower(), item_backend.lower())
                if key in seen:
                    continue
                seen.add(key)
                entries.append((li, item_name, item_arch, item_backend))

            if entries:
                return model_combo, entries

            r = self.window.rectangle()
            print(f"    [Warning] Model dropdown returned 0 items (attempt {attempt}/{retries}). "
                  f"Window at ({r.left},{r.top},{r.width()}x{r.height()}). Retrying...")
            self._close_combo(model_combo)
            self.bring_to_front()          # re-checks that the window is fully on screen
            model_combo = self._get_model_combo()
            time.sleep(0.5)

        return model_combo, []

    def sync_available_models(self, output_file: str) -> list[tuple[str, str, str]]:
        model_combo, entries = self._open_and_scrape_models()
        self._close_combo(model_combo)

        raw_models = [(name, arch, backend) for _, name, arch, backend in entries]
        name_counts = {}
        for name, _, _ in raw_models:
            name_counts[name.lower()] = name_counts.get(name.lower(), 0) + 1

        formatted_lines = [
            f"{name} | {backend}" if name_counts[name.lower()] > 1 and backend else name
            for name, _, backend in raw_models
        ]
        formatted_lines.sort(key=lambda s: s.lower())

        with open(output_file, "w", encoding="utf-8") as f:
            f.write("\n".join(formatted_lines) + "\n")

        print(f"Updated '{output_file}' with {len(formatted_lines)} available models from Amuse UI.")
        return raw_models

    def select_and_load_model(
        self,
        model_name: str,
        toggle_res_every_model: bool = False,
        memory_mode: str | None = None,
        upscaler: str | None = None,
    ):
        if "|" in model_name:
            target_name, target_backend = [p.strip().lower() for p in model_name.split("|", 1)]
        else:
            target_name, target_backend = model_name.strip().lower(), None

        model_combo, entries = self._open_and_scrape_models()

        matched_item = None
        matched_meta = None
        matched_index = -1

        for idx, (item, item_name, item_arch, item_backend) in enumerate(entries):
            if item_name.lower() == target_name:
                if target_backend and item_backend.lower() != target_backend:
                    continue
                matched_item = item
                matched_index = idx
                matched_meta = (item_name, item_arch, item_backend, item.is_visible())
                if target_backend or item_backend.lower() == "stablediffusioncpp":
                    break

        if not matched_item:
            self._close_combo(model_combo)
            available = [f"{name} ({backend})" if backend else name for _, name, _, backend in entries]
            raise ValueError(
                f"Model '{model_name}' not found in dropdown. Available models: {', '.join(available)}"
            )

        name_str, arch_str, backend_str, was_vis = matched_meta
        print(
            f"    [Model] Found '{name_str}' at index {matched_index}/{len(entries) - 1} "
            f"[Arch: {arch_str} | Backend: {backend_str} | InitiallyVisible: {was_vis}]"
        )
        print(
            f"    [Debug] ComboRect={model_combo.rectangle()} | "
            f"ItemRect={matched_item.rectangle()}"
        )

        try:
            if model_combo.iface_expand_collapse.CurrentExpandCollapseState == 0:
                self._click_el(model_combo)
                time.sleep(0.4)
        except Exception:
            pass

        if was_vis and matched_item.is_visible():
            self._click_el(matched_item)
            time.sleep(0.4)
        else:
            nav_keys = "{HOME}" + ("{DOWN}" * matched_index) + "{ENTER}"
            print(f"    [Model] Navigating to index {matched_index} via keyboard...")
            self._keys(nav_keys, pause=0.04)
            time.sleep(0.5)

        self.configure_upscaler(upscaler)
        self.configure_memory_mode(memory_mode)
        self._click_load_button()

        if toggle_res_every_model:
            self.manual_res_toggled = False

    def _click_load_button(self):
        pre = self._snapshot_buttons(force_refresh=True)
        if "LoadButton" not in pre:
            print("    [Model] LoadButton not found in UIA tree. Applying 10s fallback delay...")
            time.sleep(10)
            return

        load_btn, is_load_enabled, _ = pre["LoadButton"]
        u_en = pre.get("UnloadButton", (None, False, ""))[1]
        g_en = pre.get("Generate", (None, False, ""))[1]
        c_en = pre.get("Cancel", (None, True, ""))[1]

        if not is_load_enabled and u_en and g_en and not c_en:
            print("    [Model] Model already loaded and ready.")
            return

        if is_load_enabled:
            self._click_el(load_btn)
            print("    [Model] 'LoadButton' clicked. Waiting for model to finish loading...")
        else:
            print("    [Model] 'LoadButton' currently disabled. Waiting for ready state...")

        # Amuse v4 states (the LoadButton's UIA name stays 'Loading' even once the UI shows 'Ready'):
        #   loading: Load disabled, Unload disabled, Cancel enabled, Generate disabled
        #   ready:   Load disabled, Unload enabled,  Cancel disabled, Generate enabled
        #   failed:  Load enabled again after a busy phase
        start_load = time.time()
        last_force_refresh = start_load
        saw_busy = False
        ready_streak = 0

        while time.time() - start_load < self.MODEL_LOAD_TIMEOUT:
            elapsed = round(time.time() - start_load, 2)
            force = (time.time() - last_force_refresh) >= 2.0
            if force:
                last_force_refresh = time.time()
            cur = self._snapshot_buttons(force_refresh=force)

            u_en = cur.get("UnloadButton", (None, False, ""))[1]
            l_en = cur.get("LoadButton", (None, True, ""))[1]
            g_en = cur.get("Generate", (None, False, ""))[1]
            c_en = cur.get("Cancel", (None, True, ""))[1]

            if c_en or (not l_en and not u_en):
                saw_busy = True
                ready_streak = 0
            elif u_en and not l_en and g_en and not c_en:
                ready_streak += 1
                # Require two consecutive ready polls, and either an observed busy phase or
                # enough elapsed time that the UI has certainly reacted to the click.
                if ready_streak >= 2 and (saw_busy or elapsed >= 3.0):
                    print(f"    [Model] Ready in {elapsed}s.")
                    return
            elif l_en and saw_busy and elapsed > 1.0:
                raise RuntimeError("Model load aborted (Load button re-enabled without reaching ready state).")
            else:
                ready_streak = 0

            time.sleep(0.25)

        raise TimeoutError(f"Model failed to load within {self.MODEL_LOAD_TIMEOUT}s.")