# AutoRunAmuse

AutoRunAmuse runs the same prompts across local text-to-image models in Amuse on Windows. I built it to compare how models interpret a prompt without manually selecting a model, entering settings, and waiting for each image.

The Python runner operates the Amuse desktop interface. Amuse loads the model, generates the image, and saves it. AutoRunAmuse can optionally group the resulting images and metadata by prompt.

## Quick start

Tested with **Amuse 4.2.0** on Windows. You need Python 3.12 or newer, [uv](https://docs.astral.sh/uv/), and at least one working text-to-image model in Amuse.

1. From the project folder, run `uv sync --locked`.
2. On a fresh checkout, copy `config.example.ini` to `config.ini`, `TestModels.example.txt` to `TestModels.txt`, and `TestPrompts.example.txt` to `TestPrompts.txt`. Keep existing local settings if you already have these files.
3. In `TestModels.txt`, use the exact name of a model available in your copy of Amuse. The example starts with one model and one prompt.
4. Open Amuse in an unlocked Windows desktop session, then run:

   ```powershell
   uv run AutoRun.py
   ```

   Avoid using the mouse or keyboard in Amuse while the batch runs. Check the console log for model selection, skips, and settings the runner could not apply.

## Configure a comparison

The templates [config.example.ini](config.example.ini), [TestModels.example.txt](TestModels.example.txt), and [TestPrompts.example.txt](TestPrompts.example.txt) show the supported syntax. Keep your working copies local; the repository ignores them.

| File | What to set |
| --- | --- |
| `config.ini` | Defaults for resolution, seed, repetitions, memory mode, upscaling, and the global negative prompt. `OverallLoop = 1` runs the matrix once; `0` repeats until stopped. |
| `TestModels.txt` | One model per line. Add a backend if names are ambiguous, and optional overrides such as `steps`, `guidance`, `memory`, `upscaler`, or `negative_prompt`. |
| `TestPrompts.txt` | One prompt per line. An optional prefix, such as `res=1024x768; seed=42 \|`, overrides the resolution and seed for that prompt. |

For a first comparison, keep resolution and seed fixed, leave upscaling off, and note any settings that differ between models. If an optional upscaler is missing, the runner logs a warning and verifies that upscaling is off before continuing. If `Auto` is not offered as a memory mode, it looks for the available preset with the lowest stated memory requirement. If it cannot select one, it leaves Amuse's current setting in place and logs that choice.

A queue entry such as `Z-Image Turbo | memory=12GB Q4_0; negative_prompt=none` requests that particular preset and skips entering negative text. Use a preset actually offered by Amuse for the chosen model. The `none` setting does not clear text already present in the interface.

## How it fits together

- `AutoRun.py` coordinates cycles, models, and prompts.
- `core/config_manager.py` reads the batch configuration and resolves overrides.
- `core/amuse_automator/` selects models, applies settings, and waits for generation.
- `core/uia_driver.py` operates the Windows controls.
- `core/history_manager.py` optionally labels image and JSON pairs and checks recorded settings.

The app must remain accessible on the desktop. Changes to the Amuse interface, backend, or installed models can affect which settings work. Start with one model and one prompt after upgrading Amuse. The example configuration leaves history processing off, so images remain in Amuse's normal output location.
