import ctypes
import difflib
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR))

from core.config_manager import ConfigManager, ModelEntry
from core.history_manager import HistoryManager
from core.uia_driver import FocusError
from core.amuse_automator import AmuseAutomator
from core.calibrator import calibrate_coordinates

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


class AbortRun(Exception):
    """Raised to stop the whole run when it can't continue safely."""


class MatrixRunner:
    MAX_CONSECUTIVE_FOCUS_FAILURES = 3

    def __init__(self, config: ConfigManager, automator: AmuseAutomator):
        self.cfg = config
        self.amuse = automator
        self.current_cycle = 0
        self.focus_failures = 0
        self.history: HistoryManager | None = None
        if config.rename_history and config.history_dir:
            hm = HistoryManager(config.history_dir)
            if hm.available():
                self.history = hm
            else:
                print(f"Warning: HistoryDir '{config.history_dir}' not found. History renaming disabled.")

    def validate_and_filter_models(self):
        available_tuples = self.amuse.sync_available_models(self.cfg.ALL_MODELS_FILE)
        valid_models = []
        skipped_models = []

        all_names_lower = {name.lower(): name for name, _, _ in available_tuples}

        for req in self.cfg.models:
            t_name = req.name.lower()
            t_backend = req.backend.lower() if req.backend else None

            matched = any(
                name.lower() == t_name and (not t_backend or backend.lower() == t_backend)
                for name, _, backend in available_tuples
            )

            if matched:
                valid_models.append(req)
            else:
                skipped_models.append(req)
                req = req.select_key
                suggestions = difflib.get_close_matches(t_name, list(all_names_lower.keys()), n=1, cutoff=0.6)
                hint = f" (Closest match: '{all_names_lower[suggestions[0]]}')" if suggestions else ""
                print(f"  [Skip] Model '{req}' is not available in Amuse UI{hint}.")

        if skipped_models:
            print(f"Filtered out {len(skipped_models)} missing model(s). {len(valid_models)} valid model(s) remaining.")

        if not valid_models:
            print("Error: None of the models in 'TestModels.txt' are available in Amuse. Halting.")
            sys.exit(1)

        self.cfg.models = valid_models

    def print_startup_summary(self):
        print(f"\nLoaded {len(self.cfg.prompts)} prompts from '{Path(self.cfg.PROMPTS_FILE).name}'.")
        print(f"Active models queued: {len(self.cfg.models)} (from '{Path(self.cfg.MODELS_FILE).name}').")
        loop_label = "Infinite (0)" if self.cfg.is_infinite else str(self.cfg.overall_loop)
        print(f"OverallLoop setting: {loop_label}")
        if self.cfg.res_width and self.cfg.res_height:
            print(f"Default Resolution: {self.cfg.res_width} x {self.cfg.res_height}")
        if self.cfg.memory_mode:
            print(f"Memory Mode: {self.cfg.memory_mode}")
        if self.cfg.upscaler:
            print(f"Upscaler: {self.cfg.upscaler}")
        seed_desc = {"random": "Random", "auto": "Auto (stable per-prompt seed, same for all models)",
                     "fixed": f"Fixed ({self.cfg.seed_value})"}[self.cfg.seed_mode]
        print(f"Seed: {seed_desc} (a 'seed=' prompt prefix overrides)")
        if self.history:
            sub = "into Prompt_NN subfolders" if self.cfg.prompt_subfolders else "no subfolders"
            print(f"History renaming: ON ({self.cfg.history_dir}; {sub})")
        overrides = [m for m in self.cfg.models if m.label != m.select_key]
        for m in overrides:
            print(f"  Model overrides: {m.label}")
        if self.cfg.negative_prompt:
            print(f"Global Negative Prompt: '{self.cfg.negative_prompt[:60]}...'")

    def _prompt_folder(self, data: dict) -> str | None:
        """'Prompt_NN' for the TestPrompts.txt line whose text matches the image's recorded prompt.
        Matching on text (not a counter) keeps late-written files in the right folder."""
        text = str((data.get("Options", {}) or {}).get("Prompt") or "").strip()
        prompts = self.cfg.prompts
        width = max(2, len(str(len(prompts))))
        for i, entry in enumerate(prompts, start=1):
            if entry.text.strip() == text:
                return f"Prompt_{i:0{width}d}"
        return None

    def _sweep_history(self, expected: dict | None = None, final: bool = False, group: bool = True):
        """Renames new Amuse history files to '<Model>_<id>.*' and checks them against what was requested."""
        if not self.history:
            return
        folder_for = self._prompt_folder if (group and self.cfg.prompt_subfolders) else None
        records = self.history.process(final=final, folder_for=folder_for)
        for rec in records:
            rel = rec['path'].relative_to(self.history.folder)
            print(f"    [History] Renamed -> {rel}")
        if expected and records:
            problems = HistoryManager.verify(records[-1], expected)
            if problems:
                print("    [Warning] Amuse's record differs from the request: " + "; ".join(problems))

    def _track_focus(self, err: Exception):
        """Counts consecutive 'could not focus Amuse' failures and aborts the run after a few."""
        if isinstance(err, FocusError):
            self.focus_failures += 1
            if self.focus_failures >= self.MAX_CONSECUTIVE_FOCUS_FAILURES:
                raise AbortRun(
                    f"Amuse could not be brought to the foreground {self.focus_failures} times in a row "
                    f"(another window is holding focus?). Stopping so nothing is typed into the wrong app."
                )
        else:
            self.focus_failures = 0

    @staticmethod
    def _as_int(v):
        return int(v) if v is not None else None

    def run(self):
        self.validate_and_filter_models()
        self.print_startup_summary()
        self._sweep_history(group=False)   # tidy files left over from earlier runs (renamed only, not sorted)

        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
        )

        try:
            while True:
                self.current_cycle += 1
                if not self.cfg.is_infinite and self.current_cycle > self.cfg.overall_loop:
                    break

                cycle_label = f"Cycle {self.current_cycle}" + (" (Infinite)" if self.cfg.is_infinite else f"/{self.cfg.overall_loop}")
                print(f"\n=================== STARTING {cycle_label.upper()} ===================")

                for model_index, model in enumerate(self.cfg.models, start=1):
                    model_name = model.select_key
                    print(f"\n[{cycle_label}] Loading Model [{model_index}/{len(self.cfg.models)}]: '{model.label}'")
                    if model.upscaler is None:
                        upscaler = self.cfg.upscaler
                    else:
                        upscaler = model.upscaler or None   # "" = Upscale off
                    try:
                        self.amuse.select_and_load_model(
                            model_name=model_name,
                            toggle_res_every_model=self.cfg.toggle_res_every_model,
                            memory_mode=model.memory or self.cfg.memory_mode,
                            upscaler=upscaler,
                        )
                        self.amuse.apply_model_settings(steps=model.steps, guidance=model.guidance)
                        negative_prompt = (
                            self.cfg.negative_prompt if model.negative_prompt is None else model.negative_prompt
                        )
                        if negative_prompt:
                            self.amuse.inject_negative_prompt(negative_prompt, self.cfg.neg_offset)
                        elif model.negative_prompt == "":
                            print("    [Config] Negative prompt disabled for this model; no text injected.")
                    except (ValueError, TimeoutError, RuntimeError) as e:
                        print(f"    [Error] Skipping model '{model_name}': {e}")
                        self._track_focus(e)
                        continue

                    # Reload TestPrompts.txt dynamically before iterating through prompts
                    self.cfg.prompts = self.cfg.load_prompts()
                    current_res: tuple[str, str] | None = None
                    seed_unset = object()   # Amuse may reset the seed on model change: always re-apply once
                    current_seed = seed_unset

                    for prompt_index, entry in enumerate(self.cfg.prompts, start=1):
                        target_w = entry.width or self.cfg.res_width
                        target_h = entry.height or self.cfg.res_height
                        target_res = (target_w, target_h) if (target_w and target_h) else None

                        res_tag = f" [{target_w}x{target_h}]" if target_res else ""
                        print(f"  -> Prompt [{prompt_index}/{len(self.cfg.prompts)}]{res_tag}: '{entry.text[:50]}...'")
                        try:
                            if target_res and target_res != current_res:
                                self.amuse.set_resolution(self.cfg, target_w, target_h)
                                current_res = target_res

                            seed = self.cfg.seed_for(entry, self.current_cycle)
                            if seed != current_seed:
                                if self.amuse.set_seed(seed):
                                    current_seed = seed

                            self.amuse.inject_positive_prompt(entry.text, self.cfg.pos_offset)
                            self.amuse.trigger_and_wait_generation()
                            self.focus_failures = 0
                            self._sweep_history(expected={
                                "Seed": seed,
                                "Steps": model.steps,
                                "GuidanceScale": model.guidance,
                                "Width": self._as_int(target_w),
                                "Height": self._as_int(target_h),
                            })
                        except (TimeoutError, RuntimeError) as e:
                            print(f"    [Error] Generation failed on prompt {prompt_index}: {e}. Moving to next prompt.")
                            self._track_focus(e)
                            continue

            print("\nAll scheduled execution cycles completed.")
        except AbortRun as e:
            print(f"{chr(10)}[Abort] {e}")
        except KeyboardInterrupt:
            print(f"\nExecution halted by user during cycle {self.current_cycle}.")
        finally:
            try:
                self._sweep_history(final=True)
            except Exception as e:
                print(f"    [History] Final rename sweep failed: {e}")
            try:
                self.amuse.restore_window_position()
            except Exception as e:
                print(f"    [Window] Could not restore window position: {e}")
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)


if __name__ == "__main__":
    if "--calibrate" in sys.argv:
        calibrate_coordinates()
    else:
        config = ConfigManager()
        automator = AmuseAutomator(
            model_load_timeout=config.model_load_timeout,
            generation_timeout=config.generation_timeout,
            use_fixed_coordinates=config.use_fixed_coordinates,
        )
        runner = MatrixRunner(config, automator)
        runner.run()