import json
import re
import time
from pathlib import Path

# Windows invalid filename characters (same set as [IO.Path]::GetInvalidFileNameChars()).
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_NAME_RE = re.compile(r"^(_{0,3})GenerateImage_")
_RENAME_RE = re.compile(r"^(_{0,5})GenerateImage")


def _fmt_guidance(g) -> str:
    text = ("%.2f" % float(g)).rstrip("0")
    return text + "0" if text.endswith(".") else text


def settings_tag(data: dict) -> str:
    """'s8_g2.0' from a history JSON (steps / guidance scale); parts missing from the JSON are skipped."""
    opts = data.get("Options", {}) or {}
    parts = []
    if opts.get("Steps") is not None:
        parts.append(f"s{int(opts['Steps'])}")
    if opts.get("GuidanceScale") is not None:
        parts.append(f"g{_fmt_guidance(opts['GuidanceScale'])}")
    return "_".join(parts)


class HistoryManager:
    """Port of RenameAfterModelUsed.ps1: renames Amuse history files
    'GenerateImage_<id>.json/.png/.jpg' to '<Model>_s<steps>_g<guidance>_<id>.*' (leading underscores
    preserved), using the 'Model' property from each JSON sidecar. Optionally moves each file set into a
    subfolder chosen per image (e.g. 'Prompt_03'). Scans only the top level: Amuse writes a flat folder.

    process() returns the metadata of each file set it renamed so callers can verify the
    seed / steps / guidance / resolution Amuse actually used."""

    IMAGE_EXTS = (".png", ".jpg")
    MIN_AGE_SECONDS = 3.0   # a JSON without its image yet is probably still being written

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def available(self) -> bool:
        return self.folder.is_dir()

    def process(self, final: bool = False, folder_for=None) -> list[dict]:
        """Renames every pending GenerateImage_* file set. With final=True, in-progress detection
        is skipped (end of run). Returns [{'path': <new json path>, 'data': <parsed json>}, ...]
        sorted oldest to newest.
        folder_for(data) -> subfolder name or None decides where each renamed set is moved to."""
        done: list[dict] = []
        if not self.available():
            return done

        for jf in sorted(self.folder.glob("*GenerateImage_*.json"), key=lambda p: p.stat().st_mtime):
            if not _NAME_RE.match(jf.name):
                continue
            try:
                data = json.loads(jf.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue  # still being written or locked; retried on the next sweep

            model = str(data.get("Model") or "").strip()
            if not model:
                print(f"    [History] Skipping '{jf.name}': 'Model' property is empty or missing.")
                continue
            safe_model = _INVALID_CHARS.sub("", model)
            if not safe_model:
                continue

            images = [jf.with_suffix(ext) for ext in self.IMAGE_EXTS if jf.with_suffix(ext).exists()]
            age = time.time() - jf.stat().st_mtime
            if not images and not final and age < self.MIN_AGE_SECONDS:
                continue
            if not images:
                print(f"    [History] No matching .png/.jpg found for '{jf.name}'.")

            tag = settings_tag(data)
            replacement = safe_model + (f"_{tag}" if tag else "")

            def new_name(old: str) -> str:
                return _RENAME_RE.sub(lambda m: m.group(1) + replacement, old, count=1)

            target_dir = jf.parent
            if folder_for is not None:
                sub = folder_for(data)
                if sub:
                    target_dir = self.folder / sub
            renames = [(f, target_dir / new_name(f.name)) for f in [jf] + images]
            new_json = renames[0][1]
            if any(dst.exists() for _, dst in renames):
                print(f"    [History] Target name already exists for '{jf.name}'. Skipped.")
                continue
            if target_dir != jf.parent:
                try:
                    target_dir.mkdir(exist_ok=True)
                except OSError as e:
                    print(f"    [History] Could not create '{target_dir.name}' ({e}). Will retry.")
                    continue

            applied: list[tuple[Path, Path]] = []
            try:
                for src, dst in renames:
                    src.rename(dst)
                    applied.append((src, dst))
            except OSError as e:
                for src, dst in reversed(applied):   # roll back so the set stays consistent
                    try:
                        dst.rename(src)
                    except OSError:
                        pass
                print(f"    [History] Could not rename '{jf.name}' yet ({e}). Will retry.")
                continue

            done.append({"path": new_json, "data": data})
        return done

    @staticmethod
    def verify(record: dict, expected: dict) -> list[str]:
        """Compares what Amuse recorded against what the harness requested.
        `expected` keys: Seed, Steps, GuidanceScale, Width, Height (None values are skipped).
        Returns human-readable mismatch descriptions (empty list = all good)."""
        opts = record["data"].get("Options", {}) or {}
        problems = []
        for key, want in expected.items():
            if want is None:
                continue
            got = opts.get(key)
            try:
                same = abs(float(got) - float(want)) < 1e-6
            except (TypeError, ValueError):
                same = False
            if not same:
                problems.append(f"{key}: requested {want}, Amuse used {got}")
        return problems
