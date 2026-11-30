"""Assemble a raw pet sprite sheet from per-state strips, optionally keeping rows from an earlier sheet.

A strip is one generated image of N square frames side by side (one state). Rows kept from an earlier sheet are
rescaled so the cat keeps the same size relative to the idle row it was drawn with. The output is a raw sheet
(7 rows in PetState order); run prepare_pet_sheet.py on it afterwards.

  compose_pet_sheet.py out.png --strip idle=idle.png ... --keep running=old_sheet.png --keep-cols 4

Requires Pillow (art tooling only; not a runtime dependency of the app).
"""
import argparse
from pathlib import Path
import statistics

from PIL import Image

STATES = ["idle", "play", "sleep", "running", "attention", "complete", "drag"]


def frames(image, cell, count):
    return [image.crop((index * cell, 0, (index + 1) * cell, cell)) for index in range(count)]


def content_height(cells):
    heights = []
    for cell in cells:
        box = cell.getchannel("A").point(lambda value: 255 if value > 24 else 0).getbbox()
        if box:
            heights.append(box[3] - box[1])
    return statistics.median(heights)


def row(sheet, index, cols):
    cell = sheet.width // cols
    return sheet.crop((0, index * cell, sheet.width, (index + 1) * cell)), cell


def compose(output: Path, strips: dict, keeps: dict, keep_cols: int, cols: int = 4):
    loaded = {state: Image.open(path).convert("RGBA") for state, path in strips.items()}
    cell = max(image.height for image in loaded.values())
    sheet = Image.new("RGBA", (cell * cols, cell * len(STATES)), (0, 0, 0, 0))
    for state, image in loaded.items():
        for index, frame in enumerate(frames(image, image.height, min(cols, image.width // image.height))):
            sheet.alpha_composite(frame.resize((cell, cell), Image.LANCZOS), (index * cell, STATES.index(state) * cell))
    if keeps:
        if "idle" not in loaded:
            raise ValueError("Keeping old rows needs a new idle strip to match sizes against")
        new_idle = content_height(frames(loaded["idle"], loaded["idle"].height, cols)) * cell / loaded["idle"].height
    for state, path in keeps.items():
        old = Image.open(path).convert("RGBA")
        old_idle, old_cell = row(old, 0, keep_cols)
        scale = new_idle / content_height(frames(old_idle, old_cell, keep_cols))
        kept, _ = row(old, STATES.index(state), keep_cols)
        for index, frame in enumerate(frames(kept, old_cell, keep_cols)):
            size = round(old_cell * scale)
            frame = frame.resize((size, size), Image.LANCZOS)
            if size > cell:  # crop around the bottom centre: the cat stands on the ground line
                left = (size - cell) // 2
                frame = frame.crop((left, size - cell, left + cell, size))
            x = index * cell + (cell - frame.width) // 2
            y = STATES.index(state) * cell + cell - frame.height
            sheet.alpha_composite(frame, (x, y))
    missing = [state for state in STATES if state not in loaded and state not in keeps]
    if missing:
        raise ValueError(f"No frames for: {', '.join(missing)}")
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output)


def pairs(values):
    result = {}
    for value in values or []:
        state, _, path = value.partition("=")
        if state not in STATES or not path:
            raise SystemExit(f"Expected <state>=<path> with state in {STATES}: {value}")
        result[state] = Path(path)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("output", type=Path)
    parser.add_argument("--strip", action="append", help="state=path of a generated strip")
    parser.add_argument("--keep", action="append", help="state=path of an earlier raw sheet to take that row from")
    parser.add_argument("--keep-cols", type=int, default=4)
    args = parser.parse_args()
    compose(args.output, pairs(args.strip), pairs(args.keep), args.keep_cols)
    print(args.output)


if __name__ == "__main__":
    main()
