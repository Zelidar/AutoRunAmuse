import configparser
from dataclasses import dataclass
from pathlib import Path
import sys
import zlib

# BASE_DIR is the project root (one level above core/)
BASE_DIR = Path(__file__).resolve().parent.parent


SEED_MAX = 2**31 - 1


@dataclass
class PromptEntry:
    text: str
    width: str | None = None
    height: str | None = None
    seed: int | None = None


@dataclass
class ModelEntry:
    """One line of TestModels.txt: 'Name | Backend | steps=8; guidance=2.0; memory=High; upscaler=none; negative_prompt=none'."""
    name: str
    backend: str | None = None
    steps: int | None = None          # 1..100
    guidance: float | None = None     # 1.0..20.0 (0.1 steps)
    memory: str | None = None         # overrides [Settings] MemoryMode
    upscaler: str | None = None       # None = inherit global; "" = Upscale off; else name
    negative_prompt: str | None = None  # None = inherit; "" = do not inject; else override text

    @property
    def select_key(self) -> str:
        return f"{self.name} | {self.backend}" if self.backend else self.name

    @property
    def label(self) -> str:
        extras = [f"{k}={v}" for k, v in (("steps", self.steps), ("guidance", self.guidance),
                                           ("memory", self.memory),
                                           ("upscaler", "none" if self.upscaler == "" else self.upscaler),
                                           ("negative_prompt", None if self.negative_prompt is None else
                                            "custom" if self.negative_prompt else "none"))
                  if v is not None]
        return self.select_key + (f"  [{'; '.join(extras)}]" if extras else "")


class ConfigManager:
    CONFIG_FILE = BASE_DIR / "config.ini"
    PROMPTS_FILE = BASE_DIR / "TestPrompts.txt"
    MODELS_FILE = BASE_DIR / "TestModels.txt"
    ALL_MODELS_FILE = BASE_DIR / "AllLoadedModels.txt"

    VALID_MEMORY_MODES = ("auto", "balanced", "low", "medium", "high")

    def __init__(self):
        self.overall_loop = 1
        self.res_width: str | None = None
        self.res_height: str | None = None
        self.memory_mode: str | None = None
        self.upscaler: str | None = None
        self.negative_prompt = ""
        self.toggle_res_every_model = False
        self.use_fixed_coordinates = False
        self.seed_mode = "random"          # random | fixed | auto
        self.seed_value: int | None = None
        self.history_dir: Path | None = None
        self.rename_history = True
        self.prompt_subfolders = True
        self.model_load_timeout: int | None = None
        self.generation_timeout: int | None = None

        self.res_toggle_offset = (727, 842)
        self.width_offset = (534, 845)
        self.height_offset = (654, 842)
        self.pos_offset = (418, 429)
        self.neg_offset = (422, 631)

        self._load_config()
        self.models = [self.parse_model_line(l) for l in self._load_list(self.MODELS_FILE)]
        self.prompts = self.load_prompts()
        self.is_infinite = (self.overall_loop == 0)

    @staticmethod
    def _parse_tuple(val: str, default: tuple[int, int]) -> tuple[int, int]:
        try:
            parts = [int(x.strip()) for x in val.split(",")]
            if len(parts) == 2:
                return (parts[0], parts[1])
        except Exception:
            pass
        return default

    @staticmethod
    def _strip_quotes(val: str) -> str:
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            return val[1:-1].strip()
        return val

    def _load_config(self):
        config = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=None)
        if not self.CONFIG_FILE.exists():
            print(f"Warning: '{self.CONFIG_FILE}' not found. Using defaults.")
            return

        config.read(self.CONFIG_FILE, encoding="utf-8")
        try:
            self.overall_loop = max(0, config.getint("Settings", "OverallLoop", fallback=1))
        except (configparser.NoSectionError, ValueError):
            self.overall_loop = 1

        try:
            self.toggle_res_every_model = config.getboolean(
                "Settings", "ToggleResEveryModel", fallback=False
            )
        except (configparser.NoSectionError, ValueError):
            self.toggle_res_every_model = False

        try:
            self.use_fixed_coordinates = config.getboolean(
                "Settings", "UseFixedCoordinates", fallback=False
            )
        except (configparser.NoSectionError, ValueError):
            self.use_fixed_coordinates = False

        seed_raw = self._strip_quotes(config.get("Settings", "Seed", fallback="random")).lower()
        if seed_raw in ("", "random", "0"):
            self.seed_mode = "random"
        elif seed_raw in ("auto", "per-prompt", "perprompt"):
            self.seed_mode = "auto"
        elif seed_raw.isdigit():
            self.seed_mode, self.seed_value = "fixed", min(int(seed_raw), SEED_MAX)
        else:
            print(f"Warning: Invalid Seed '{seed_raw}' in config.ini (use random, auto, or a number). Using random.")

        hist_raw = self._strip_quotes(config.get("Settings", "HistoryDir", fallback=""))
        self.history_dir = Path(hist_raw) if hist_raw else None
        try:
            self.rename_history = config.getboolean("Settings", "RenameHistoryFiles", fallback=True)
        except ValueError:
            self.rename_history = True
        try:
            self.prompt_subfolders = config.getboolean("Settings", "PromptSubfolders", fallback=True)
        except ValueError:
            self.prompt_subfolders = True

        for key, attr in (("ModelLoadTimeout", "model_load_timeout"), ("GenerationTimeout", "generation_timeout")):
            try:
                val = config.getint("Settings", key, fallback=0)
                setattr(self, attr, val if val > 0 else None)
            except (configparser.NoSectionError, ValueError):
                print(f"Warning: Invalid {key} in config.ini (expected seconds). Using default.")

        res_str = self._strip_quotes(config.get("Settings", "Resolution", fallback="")).lower()
        if "x" in res_str:
            parts = [p.strip() for p in res_str.split("x", 1)]
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                self.res_width = parts[0]
                self.res_height = parts[1]
            else:
                print(f"Warning: Invalid Resolution format '{res_str}' in config.ini. Expected 'W x H'.")

        mem_raw = self._strip_quotes(config.get("Settings", "MemoryMode", fallback=""))
        if mem_raw:
            if mem_raw.lower() in self.VALID_MEMORY_MODES:
                self.memory_mode = mem_raw.capitalize()
            else:
                print(
                    f"Warning: Invalid MemoryMode '{mem_raw}' in config.ini. "
                    f"Expected Auto, Balanced, Low, Medium, or High. Ignoring."
                )

        upscaler_raw = self._strip_quotes(config.get("Settings", "Upscaler", fallback=""))
        if upscaler_raw.lower() in ("", "none", "false", "off", "0"):
            self.upscaler = None
        else:
            self.upscaler = upscaler_raw.replace("ESGAN", "ESRGAN").replace("esgan", "ESRGAN")

        self.negative_prompt = self._strip_quotes(config.get("Settings", "NegativePrompt", fallback=""))

        if config.has_section("Coordinates"):
            self.res_toggle_offset = self._parse_tuple(
                config.get("Coordinates", "ResToggleOffset", fallback=""), self.res_toggle_offset
            )
            self.width_offset = self._parse_tuple(
                config.get("Coordinates", "WidthOffset", fallback=""), self.width_offset
            )
            self.height_offset = self._parse_tuple(
                config.get("Coordinates", "HeightOffset", fallback=""), self.height_offset
            )
            self.pos_offset = self._parse_tuple(
                config.get("Coordinates", "PosPromptOffset", fallback=""), self.pos_offset
            )
            self.neg_offset = self._parse_tuple(
                config.get("Coordinates", "NegPromptOffset", fallback=""), self.neg_offset
            )

    @staticmethod
    def parse_model_line(line: str) -> ModelEntry:
        """Parses 'Name | Backend | key=value; key=value'. A segment containing '=' is a settings block,
        any other extra segment is the backend."""
        parts = [p.strip() for p in line.split("|")]
        entry = ModelEntry(name=parts[0])
        for seg in parts[1:]:
            if not seg:
                continue
            if "=" not in seg:
                entry.backend = seg
                continue
            for token in seg.split(";"):
                if "=" not in token:
                    continue
                key, val = [x.strip() for x in token.split("=", 1)]
                k = key.lower()
                try:
                    if k == "steps":
                        entry.steps = max(1, min(100, int(val)))
                    elif k in ("guidance", "cfg", "guidancescale"):
                        entry.guidance = round(max(1.0, min(20.0, float(val))), 1)
                    elif k in ("memory", "memorymode"):
                        entry.memory = val.capitalize()
                    elif k == "upscaler":
                        entry.upscaler = "" if val.lower() in ("", "none", "false", "off", "0") else val
                    elif k in ("negative_prompt", "negativeprompt"):
                        prompt = ConfigManager._strip_quotes(val)
                        if prompt.casefold() == "inherit":
                            entry.negative_prompt = None
                        else:
                            entry.negative_prompt = "" if prompt.casefold() in ("", "none", "off") else prompt
                    else:
                        print(f"Warning: Unknown model setting '{key}' for '{entry.name}'. Ignored.")
                except ValueError:
                    print(f"Warning: Invalid value '{val}' for '{key}' on model '{entry.name}'. Ignored.")
        return entry

    def seed_for(self, entry: PromptEntry, cycle: int) -> int | None:
        """Seed to use for a prompt (None = leave Amuse on Random). A 'seed=' prefix on the prompt wins.
        'auto' derives a stable seed from the prompt text (same for every model) plus the cycle offset."""
        if entry.seed is not None:
            return entry.seed
        if self.seed_mode == "fixed":
            return self.seed_value
        if self.seed_mode == "auto":
            return (zlib.crc32(entry.text.encode("utf-8")) + cycle - 1) % SEED_MAX or 1
        return None

    @staticmethod
    def _load_list(file_path: Path) -> list[str]:
        if not file_path.exists():
            print(f"Error: File '{file_path}' not found.")
            sys.exit(1)
        with open(file_path, "r", encoding="utf-8") as f:
            items = [
                line.strip() for line in f
                if line.strip() and not line.lstrip().startswith(("#", ";"))
            ]
        if not items:
            print(f"Error: '{file_path}' has no active entries.")
            sys.exit(1)
        return items

    def load_prompts(self) -> list[PromptEntry]:
        raw_lines = self._load_list(self.PROMPTS_FILE)
        entries: list[PromptEntry] = []

        for line in raw_lines:
            if "|" not in line:
                entries.append(PromptEntry(text=line))
                continue

            left, right = line.split("|", 1)
            if "=" not in left:
                entries.append(PromptEntry(text=line))
                continue

            params_part = left.strip()
            prompt_part = right.strip()
            width, height, seed = None, None, None

            for token in params_part.split(";"):
                token = token.strip()
                if "=" not in token:
                    continue
                key, val = [p.strip() for p in token.split("=", 1)]
                if key.lower() == "seed":
                    if val.isdigit() and 0 < int(val) <= SEED_MAX:
                        seed = int(val)
                    else:
                        print(f"Warning: Invalid inline seed '{val}' for prompt '{prompt_part[:40]}...'. Using default.")
                elif key.lower() in ("res", "resolution") and "x" in val.lower():
                    parts = [p.strip() for p in val.lower().split("x", 1)]
                    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                        width, height = parts[0], parts[1]
                    else:
                        print(f"Warning: Invalid inline resolution '{val}' for prompt '{prompt_part[:40]}...'. Using default.")

            entries.append(PromptEntry(text=prompt_part, width=width, height=height, seed=seed))

        return entries