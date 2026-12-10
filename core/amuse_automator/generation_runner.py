import time

class GenerationRunnerMixin:
    def _get_generation_state(self):
        cur = self._snapshot_buttons()
        gen_btn, gen_enabled, _ = cur.get("Generate", (None, False, ""))
        _, can_enabled, _ = cur.get("Cancel", (None, False, ""))
        return gen_btn, gen_enabled, can_enabled

    def trigger_and_wait_generation(self):
        gen_btn, gen_enabled, _ = self._get_generation_state()
        if not gen_enabled or gen_btn is None:
            gen_btn = self._wait_for_idle(timeout=30)

        if gen_btn is None:
            raise RuntimeError("Generate button did not become available within 30s.")

        self._click_el(gen_btn)
        start_time = time.time()

        started = False
        while time.time() - start_time < self.GENERATION_START_TIMEOUT:
            _, gen_enabled, can_enabled = self._get_generation_state()
            if not gen_enabled or can_enabled:
                started = True
                break
            time.sleep(0.15)

        if not started:
            print("    [Warning] Generate button never disabled (generation may have failed to start or completed instantaneously).")

        while time.time() - start_time < self.GENERATION_TIMEOUT:
            _, gen_enabled, can_enabled = self._get_generation_state()
            if gen_enabled and not can_enabled:
                elapsed = round(time.time() - start_time, 2)
                print(f"    [Done] Generation completed in {elapsed}s.")
                time.sleep(1.0)
                return
            time.sleep(self.POLL_INTERVAL)

        raise TimeoutError(f"Inference timed out after {self.GENERATION_TIMEOUT}s.")

    def _wait_for_idle(self, timeout: int):
        start = time.time()
        while time.time() - start < timeout:
            gen_btn, gen_enabled, can_enabled = self._get_generation_state()
            if gen_btn is not None and gen_enabled and not can_enabled:
                return gen_btn
            time.sleep(self.POLL_INTERVAL)
        return None