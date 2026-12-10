from core.uia_driver import UIADriver
from .model_loader import ModelLoaderMixin
from .settings_handler import SettingsHandlerMixin
from .generation_runner import GenerationRunnerMixin


class AmuseAutomator(UIADriver, ModelLoaderMixin, SettingsHandlerMixin, GenerationRunnerMixin):
    MODEL_LOAD_TIMEOUT = 300
    GENERATION_START_TIMEOUT = 15
    GENERATION_TIMEOUT = 1200
    POLL_INTERVAL = 0.5

    def __init__(self, model_load_timeout: int | None = None, generation_timeout: int | None = None,
                 use_fixed_coordinates: bool = False):
        super().__init__(exe_path="Amuse.exe", title_regex=".*Amuse.*")
        self.manual_res_toggled = False
        self.use_fixed_coordinates = use_fixed_coordinates
        if model_load_timeout:
            self.MODEL_LOAD_TIMEOUT = model_load_timeout
        if generation_timeout:
            self.GENERATION_TIMEOUT = generation_timeout
        # Amuse v4 opens on a Home page; make sure the Text ➔ Image page is showing.
        self.ensure_text_to_image_view()